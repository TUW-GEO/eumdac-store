# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 TU Wien
# SPDX-FileContributor: For a full list of authors, see the AUTHORS file.

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from . import catalog
from .config import StoreConfig
from .fetcher import EumdacFetcher
from .integrity import CorruptKind, is_actively_quarantined, zip_is_valid


@dataclass
class DownloadResult:
    downloaded: List[Path] = field(default_factory=list)
    skipped_present: List[str] = field(default_factory=list)
    skipped_quarantined: List[str] = field(default_factory=list)
    failed: List[str] = field(default_factory=list)
    catalog_rows: int = 0

    def __str__(self) -> str:
        return (
            f"downloaded={len(self.downloaded)} "
            f"skipped_present={len(self.skipped_present)} "
            f"skipped_quarantined={len(self.skipped_quarantined)} "
            f"failed={len(self.failed)} "
            f"catalog_rows={self.catalog_rows}"
        )


class EumdacStore:
    def __init__(self, config: StoreConfig, *, fetcher: Optional[EumdacFetcher] = None):
        self.config = config
        self.logger = logging.getLogger("eumdac_store.service")
        self.fetcher = fetcher if fetcher is not None else EumdacFetcher(config)

    def list_products(
        self,
        *,
        days: Optional[int] = None,
        specific_dates: Optional[List[datetime.datetime]] = None,
        start: Optional[datetime.datetime] = None,
        end: Optional[datetime.datetime] = None,
    ) -> list:
        return self.fetcher.search(
            days=days, specific_dates=specific_dates, start=start, end=end
        )

    def download(
        self,
        *,
        days: Optional[int] = None,
        specific_dates: Optional[List[datetime.datetime]] = None,
        start: Optional[datetime.datetime] = None,
        end: Optional[datetime.datetime] = None,
        max_workers: Optional[int] = None,
        max_retries: Optional[int] = None,
    ) -> DownloadResult:
        result = DownloadResult()

        products = self.fetcher.search(
            days=days, specific_dates=specific_dates, start=start, end=end
        )
        if not products:
            self.logger.info("download: empty listing for window")
            result.catalog_rows = catalog.sync(self.config)
            return result

        present = catalog.present_filenames(self.config)

        to_fetch = []
        for product in products:
            name = self.fetcher.product_filename(product)
            local_path = self.config.product_dir / name

            if is_actively_quarantined(local_path, self.config.quarantine_cooloff_hours):
                result.skipped_quarantined.append(name)
                self.logger.warning(
                    "Skipping %s: actively quarantined (< %.1fh since last failure). "
                    "Remove %s.quarantine to force retry.",
                    name,
                    self.config.quarantine_cooloff_hours,
                    name,
                )
                continue

            if name in present:
                ok, kind, reason = zip_is_valid(
                    local_path, expected_size_kb=self.fetcher.product_size_kb(product)
                )
                if ok:
                    result.skipped_present.append(name)
                    continue
                self._quarantine_corrupt_existing(local_path, kind, reason)

            to_fetch.append(product)

        if result.skipped_present:
            self.logger.info("Skipping %d file(s) already present", len(result.skipped_present))

        if to_fetch:
            expected = {self.fetcher.product_filename(p) for p in to_fetch}
            downloaded = self.fetcher.download_products(
                to_fetch, max_workers=max_workers, max_retries=max_retries
            )
            result.downloaded = downloaded
            got = {p.name for p in downloaded}
            result.failed = sorted(expected - got)
        else:
            self.logger.info("Nothing to download; catalog already covers the window")

        result.catalog_rows = catalog.sync(self.config)
        return result

    def _quarantine_corrupt_existing(
        self, path: Path, kind: Optional[CorruptKind], reason: Optional[str]
    ) -> None:
        ts = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
        corrupt_path = path.with_suffix(path.suffix + f".corrupt.{ts}")
        self.logger.warning(
            "Existing file %s failed validation (%s: %s); renaming to %s and re-fetching.",
            path.name,
            kind.value if kind else "?",
            reason,
            corrupt_path.name,
        )
        try:
            path.rename(corrupt_path)
        except OSError as e:
            self.logger.error("Could not rename corrupt file %s: %s", path.name, e)
