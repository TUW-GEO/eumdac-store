# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 TU Wien
# SPDX-FileContributor: For a full list of authors, see the AUTHORS file.

from __future__ import annotations

import datetime
import json
import logging
import os
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import List, Optional

import eumdac
import requests
import urllib3.exceptions
from dotenv import load_dotenv
from eumdac.product import ProductError


#: our own EUMDAC_* variables, which are not eumdac's settings
_OWN_ENV = ("EUMDAC_KEY", "EUMDAC_SECRET")
_OWN_ENV_PREFIX = "EUMDAC_STORE_"


def _eumdac_config_without_ours() -> None:
    """Build eumdac's config without our own ``EUMDAC_*`` variables.

    eumdac 4 treats every ``EUMDAC_*`` variable as a setting and warns about the ones it
    doesn't know.
    """
    try:
        from eumdac import config as eumdac_config
    except ImportError:  # pragma: no cover - an eumdac without the shared config
        return
    if not hasattr(eumdac_config, "_config_instance"):  # pragma: no cover
        return
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in _OWN_ENV and not name.startswith(_OWN_ENV_PREFIX)
    }
    eumdac_config._config_instance = eumdac_config.Config(env=env)


def _xdg_config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def _load_credentials() -> tuple[str, str]:
    consumer_key = os.environ.get("EUMDAC_KEY")
    consumer_secret = os.environ.get("EUMDAC_SECRET")
    if consumer_key and consumer_secret:
        return consumer_key, consumer_secret
    cred_file = _xdg_config_dir() / "eumdac-store" / "credentials.json"
    if cred_file.is_file():
        data = json.loads(cred_file.read_text())
        return data["consumer_key"], data["consumer_secret"]
    raise ValueError(
        "set EUMDAC_KEY/EUMDAC_SECRET (env or .env) or put EUMETSAT-style "
        f"credentials.json at {cred_file}"
    )

from .config import EUMDAC_PARALLEL_CONNECTION_CEILING, StoreConfig
from .storage import is_remote, publish
from .integrity import (
    CorruptDownloadError,
    CorruptKind,
    clear_quarantine,
    write_quarantine,
    zip_is_valid,
)


def _transient_status(status) -> bool:
    """An HTTP status worth retrying: rate limited, timed out or a server error."""
    return isinstance(status, int) and (status in (408, 429) or status >= 500)


class EumdacFetcher:
    def __init__(self, config: StoreConfig, *, authenticate: bool = True):
        self.config = config
        self.logger = logging.getLogger("eumdac_store.fetcher")

        load_dotenv(".env")
        self.token = None
        self.datastore = None
        self.collection = None

        if authenticate:
            self.credentials = _load_credentials()
            self._authenticate()

    def _authenticate(self) -> None:
        _eumdac_config_without_ours()
        try:
            self.token = eumdac.AccessToken(self.credentials)
            self.datastore = eumdac.DataStore(self.token)
            self.collection = self.datastore.get_collection(self.config.collection_id)
            self.logger.info(
                "Authenticated with EUMETSAT, collection: %s", self.config.collection_id
            )
        except Exception as e:
            self.logger.error("Authentication failed: %s", e)
            raise

    def _resolve_window(
        self,
        *,
        days: Optional[int] = None,
        specific_dates: Optional[List[datetime.datetime]] = None,
        start: Optional[datetime.datetime] = None,
        end: Optional[datetime.datetime] = None,
    ) -> tuple[Optional[datetime.datetime], Optional[datetime.datetime]]:
        if start is not None or end is not None:
            if end is None:
                end = datetime.datetime.now(datetime.UTC)
            return start, end
        if specific_dates:
            min_date = min(d.date() for d in specific_dates)
            max_date = max(d.date() for d in specific_dates)
            dt_start = datetime.datetime.combine(min_date, datetime.time.min)
            dt_end = datetime.datetime.combine(max_date, datetime.time.max) + datetime.timedelta(
                microseconds=999999
            )
            return dt_start, dt_end
        if days is not None:
            dt_end = datetime.datetime.now(datetime.UTC)
            dt_start = dt_end - datetime.timedelta(days=days)
            return dt_start, dt_end
        raise ValueError("one of `days`, `specific_dates`, `start`, or `end` must be provided")

    def search(
        self,
        *,
        days: Optional[int] = None,
        specific_dates: Optional[List[datetime.datetime]] = None,
        start: Optional[datetime.datetime] = None,
        end: Optional[datetime.datetime] = None,
    ) -> list:
        dt_start, dt_end = self._resolve_window(
            days=days, specific_dates=specific_dates, start=start, end=end
        )
        try:
            query: dict = {}
            if dt_start is not None:
                query["dtstart"] = dt_start
            if dt_end is not None:
                query["dtend"] = dt_end
            products = list(self.collection.search(**query))
        except Exception as e:
            self.logger.error("search failed: %s", e)
            raise

        if specific_dates:
            wanted_dates = {d.date() for d in specific_dates}
            products = [
                p
                for p in products
                if p.sensing_start.date() in wanted_dates
                or getattr(p, "sensing_end", p.sensing_start).date() in wanted_dates
            ]
        self.logger.info("search: %d product(s) in window", len(products))
        return products

    @staticmethod
    def product_filename(product) -> str:
        name = str(product)
        return name if name.endswith(".zip") else name + ".zip"

    @staticmethod
    def product_size_kb(product) -> int | None:
        size = getattr(product, "size", None)
        return int(size) if size is not None else None

    def download_products(
        self,
        products: List,
        *,
        max_workers: Optional[int] = None,
        max_retries: Optional[int] = None,
    ) -> List:
        retries = self.config.max_retries if max_retries is None else max_retries
        if max_workers is None:
            effective_workers = EUMDAC_PARALLEL_CONNECTION_CEILING
        elif max_workers > EUMDAC_PARALLEL_CONNECTION_CEILING:
            self.logger.warning(
                "Requested max_workers=%d exceeds EUMDAC's %d-connection ceiling; clamping.",
                max_workers,
                EUMDAC_PARALLEL_CONNECTION_CEILING,
            )
            effective_workers = EUMDAC_PARALLEL_CONNECTION_CEILING
        else:
            effective_workers = max_workers

        self.logger.info(
            "Fetching %d product(s) with %d parallel worker(s)", len(products), effective_workers
        )

        downloaded: List = []
        with ThreadPoolExecutor(max_workers=effective_workers) as executor:
            future_to_product = {
                executor.submit(
                    self._fetch_single_product_with_retry, product, str(product), retries
                ): str(product)
                for product in products
            }
            for future in as_completed(future_to_product):
                product_id = future_to_product[future]
                try:
                    result = future.result()
                    if result:
                        downloaded.append(result)
                        self.logger.info(
                            "Download complete (%d/%d): %s",
                            len(downloaded),
                            len(products),
                            product_id,
                        )
                except Exception as e:
                    self.logger.error("Failed to download %s: %s", product_id, e)
        return downloaded

    def _fetch_single_product_with_retry(
        self,
        product,
        product_id: str,
        max_retries: int,
    ):
        last_corrupt_kind: Optional[CorruptKind] = None
        last_corrupt_reason: Optional[str] = None
        for attempt in range(max_retries):
            try:
                return self._fetch_single_product(product, product_id)
            except (
                requests.exceptions.RequestException,
                urllib3.exceptions.HTTPError,
                OSError,
            ) as e:
                last_corrupt_kind = None
                last_corrupt_reason = None
                if attempt < max_retries - 1:
                    wait_time = 2**attempt
                    self.logger.warning(
                        "Network error for %s (%s: %s), attempt %d/%d. Retrying in %ds...",
                        product_id,
                        type(e).__name__,
                        e,
                        attempt + 1,
                        max_retries,
                        wait_time,
                    )
                    time.sleep(wait_time)
                else:
                    self.logger.error(
                        "Failed to download %s after %d attempts: %s",
                        product_id,
                        max_retries,
                        e,
                    )
                    return None
            except CorruptDownloadError as e:
                last_corrupt_kind = e.kind
                last_corrupt_reason = e.reason
                if attempt < max_retries - 1:
                    wait_time = 2**attempt
                    self.logger.warning(
                        "Corrupt download for %s (%s: %s), attempt %d/%d. Retrying in %ds...",
                        product_id,
                        e.kind.value,
                        e.reason,
                        attempt + 1,
                        max_retries,
                        wait_time,
                    )
                    time.sleep(wait_time)
                else:
                    self.logger.error(
                        "Persistent corruption for %s after %d attempts (%s: %s). Quarantining.",
                        product_id,
                        max_retries,
                        e.kind.value,
                        e.reason,
                    )
            except ProductError as e:
                # eumdac wraps HTTP errors; rate limits and server errors pass
                status = (e.extra_info or {}).get("status")
                if _transient_status(status) and attempt < max_retries - 1:
                    wait_time = 2**attempt
                    self.logger.warning(
                        "HTTP %s for %s, attempt %d/%d. Retrying in %ds...",
                        status,
                        product_id,
                        attempt + 1,
                        max_retries,
                        wait_time,
                    )
                    time.sleep(wait_time)
                    continue
                self.logger.error("Product error for %s: %s", product_id, e)
                return None

        if last_corrupt_reason is not None:
            local_name = product_id if product_id.endswith(".zip") else product_id + ".zip"
            local_path = self.config.product_dir / local_name
            write_quarantine(
                local_path,
                last_corrupt_reason,
                attempts=max_retries,
                cooloff_hours=self.config.quarantine_cooloff_hours,
                kind=last_corrupt_kind,
            )
        return None

    def _fetch_single_product(self, product, product_id: str):
        if not product_id.endswith(".zip"):
            product_id = product_id + ".zip"
        local_path = self.config.product_dir / product_id
        if is_remote(local_path):
            # Download and validate on local disk, then publish with one upload.
            staging = Path(tempfile.mkdtemp(prefix="eumdac-store-"))
            partial_path = staging / (product_id + ".partial")
        else:
            staging = None
            partial_path = local_path.with_suffix(local_path.suffix + ".partial")
            local_path.parent.mkdir(parents=True, exist_ok=True)

        published = False
        try:
            try:
                with product.open() as fsrc:
                    with open(partial_path, mode="wb") as fdst:
                        shutil.copyfileobj(fsrc, fdst, length=1024 * 1024)
            except ProductError as e:
                self.logger.error("Error opening product: %s", e)
                raise

            ok, kind, reason = zip_is_valid(
                partial_path, expected_size_kb=self.product_size_kb(product)
            )
            if not ok:
                assert kind is not None
                assert reason is not None
                raise CorruptDownloadError(kind, reason)

            publish(partial_path, local_path)
            published = True
            clear_quarantine(local_path)
            self.logger.info("Downloaded: %s -> %s", product_id, local_path)
            return local_path
        finally:
            if not published:
                partial_path.unlink(missing_ok=True)
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)
