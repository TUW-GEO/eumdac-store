"""``EumdacStore`` — high-level download orchestration.

Ties together the three concerns:

- :mod:`eumdac_store.fetcher` — search EUMDAC + robust parallel download.
- :mod:`eumdac_store.catalog` — ducat as source of truth for what's on disk.
- :mod:`eumdac_store.integrity` — size/zip validation + quarantine sidecars.

Flow of :meth:`EumdacStore.download`:

1. Search EUMDAC for the window.
2. Sync the ducat catalog and read back what we already have.
3. Skip products already present **and** passing size+zip validation; skip
   actively-quarantined products; rename corrupt-but-present files aside and
   re-fetch them along with the genuinely missing ones.
4. Download the remainder (atomic, validated, retried, connection-clamped).
5. Re-sync the ducat catalog so it reflects the new files.
"""

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from . import catalog
from .config import StoreConfig
from .fetcher import EumdacFetcher
from .integrity import is_actively_quarantined, zip_is_valid


@dataclass
class DownloadResult:
    """Outcome of one :meth:`EumdacStore.download` call."""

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
    """Public entry point. Construct with a :class:`StoreConfig`, call
    :meth:`download` or :meth:`list_products`."""

    def __init__(self, config: StoreConfig, *, fetcher: Optional[EumdacFetcher] = None):
        self.config = config
        self.logger = logging.getLogger("eumdac_store.service")
        self.fetcher = fetcher if fetcher is not None else EumdacFetcher(config)

    # --------------------------------------------------------------- list

    def list_products(
        self,
        *,
        days: Optional[int] = None,
        specific_dates: Optional[List[datetime.datetime]] = None,
        start: Optional[datetime.datetime] = None,
        end: Optional[datetime.datetime] = None,
    ) -> list:
        """Search EUMDAC and return the product objects (no download)."""
        return self.fetcher.search(
            days=days, specific_dates=specific_dates, start=start, end=end
        )

    # ----------------------------------------------------------- download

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
        """Download the window, skipping what the ducat catalog says we have."""
        result = DownloadResult()

        products = self.fetcher.search(
            days=days, specific_dates=specific_dates, start=start, end=end
        )
        if not products:
            self.logger.info("download: empty listing for window")
            result.catalog_rows = catalog.sync(self.config)
            return result

        present = catalog.present_filenames(self.config)  # syncs from disk first

        to_fetch = []
        for product in products:
            name = self.fetcher.product_filename(product)
            local_path = self.config.download_dir / name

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
                expected_size_kb_raw = getattr(product, "size", None)
                expected_size_kb = (
                    int(expected_size_kb_raw) if expected_size_kb_raw is not None else None
                )
                ok, _kind, reason = zip_is_valid(local_path, expected_size_kb=expected_size_kb)
                if ok:
                    result.skipped_present.append(name)
                    continue
                # Present but corrupt: preserve the bytes for forensics under
                # a .corrupt.<ts> name and re-fetch.
                self._quarantine_corrupt_existing(local_path, reason)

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

        # Re-sync so the catalog reflects everything now on disk.
        result.catalog_rows = catalog.sync(self.config)
        return result

    def _quarantine_corrupt_existing(self, path: Path, reason: Optional[str]) -> None:
        ts = datetime.datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
        corrupt_path = path.with_suffix(path.suffix + f".corrupt.{ts}")
        self.logger.warning(
            "Existing file %s failed validation (%s); renaming to %s and re-fetching.",
            path.name,
            reason,
            corrupt_path.name,
        )
        try:
            path.rename(corrupt_path)
        except OSError as e:
            self.logger.error("Could not rename corrupt file %s: %s", path.name, e)
