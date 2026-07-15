"""EUMDAC search + robust parallel download.

Lifted from ``app/fetchers/eumdac_fetcher.py`` (ascat-zarr-nrt), keeping the
download semantics behaviour-identical:

- 10-connection clamp (``MAX_PARALLEL_CONNECTIONS``) honouring EUMDAC's
  per-account parallel-connection ceiling.
- Exponential-backoff retries sharing one budget with post-download
  integrity failures (size / zip-magic).
- Atomic publish: stream to ``<name>.zip.partial``, validate, then
  ``Path.replace()`` into place; the partial is unlinked on any non-success
  exit so a reconcile never sees half-files.
- Persistent-corruption quarantine sidecars with auto-cooloff.

The *skip-what-we-already-have* decision has moved up to
:mod:`eumdac_store.service` (it consults the ducat catalog); this module
just searches and downloads whatever it's handed.
"""

from __future__ import annotations

import datetime
import logging
import os
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import List, Optional

import eumdac
import requests
import urllib3.exceptions
from dotenv import load_dotenv
from eumdac.product import ProductError

from .config import MAX_PARALLEL_CONNECTIONS, StoreConfig
from .integrity import (
    CorruptDownloadError,
    CorruptKind,
    clear_quarantine,
    write_quarantine,
    zip_is_valid,
)


class EumdacFetcher:
    """Search + download products from the EUMETSAT Data Access Client."""

    def __init__(self, config: StoreConfig, *, authenticate: bool = True):
        self.config = config
        self.logger = logging.getLogger("eumdac_store.fetcher")

        load_dotenv(".env")
        self.token = None
        self.datastore = None
        self.collection = None

        if authenticate:
            consumer_key = os.environ.get("EUMDAC_KEY")
            consumer_secret = os.environ.get("EUMDAC_SECRET")
            if not consumer_key or not consumer_secret:
                raise ValueError("EUMDAC_KEY and EUMDAC_SECRET must be set in the environment / .env")
            self.credentials = (consumer_key, consumer_secret)
            self._authenticate()

    def _authenticate(self) -> None:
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

    # --------------------------------------------------------------- search

    def _resolve_window(
        self,
        *,
        days: Optional[int] = None,
        specific_dates: Optional[List[datetime.datetime]] = None,
        start: Optional[datetime.datetime] = None,
        end: Optional[datetime.datetime] = None,
    ) -> tuple[datetime.datetime, datetime.datetime]:
        """Normalise the window kwargs into ``(dtstart, dtend)``.

        Exactly one of ``(days)``, ``(specific_dates)``, ``(start, end)`` is
        expected. ``specific_dates`` uses midnight-to-midnight UTC boundaries
        so products spanning midnight are included.
        """
        if start is not None and end is not None:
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
            dt_end = datetime.datetime.utcnow()
            dt_start = dt_end - datetime.timedelta(days=days)
            return dt_start, dt_end
        raise ValueError("one of `days`, `specific_dates`, or `(start, end)` must be provided")

    def search(
        self,
        *,
        days: Optional[int] = None,
        specific_dates: Optional[List[datetime.datetime]] = None,
        start: Optional[datetime.datetime] = None,
        end: Optional[datetime.datetime] = None,
    ) -> list:
        """Return EUMDAC product objects whose sensing window intersects the request."""
        dt_start, dt_end = self._resolve_window(
            days=days, specific_dates=specific_dates, start=start, end=end
        )
        try:
            products = list(self.collection.search(dtstart=dt_start, dtend=dt_end))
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
        """Canonical ``<id>.zip`` name for a product."""
        name = str(product)
        return name if name.endswith(".zip") else name + ".zip"

    # ------------------------------------------------------------- download

    def download_products(
        self,
        products: List,
        *,
        max_workers: Optional[int] = None,
        max_retries: Optional[int] = None,
    ) -> List[Path]:
        """Download every product in ``products`` (already filtered by the
        caller). Returns the paths successfully published this call."""
        downloaded: List[Path] = []
        if not products:
            return downloaded
        retries = self.config.max_retries if max_retries is None else max_retries
        workers = self.config.max_workers if max_workers is None else max_workers
        self._fetch_products_parallel(products, downloaded, retries, workers)
        return downloaded

    def _fetch_products_parallel(
        self,
        products: List,
        downloaded_files: List[Path],
        max_retries: int,
        max_workers: Optional[int] = None,
    ) -> None:
        """Fetch multiple products in parallel with retry logic.

        ``max_workers=None`` uses ``MAX_PARALLEL_CONNECTIONS`` (10). Any value
        above the EUMDAC ceiling is silently clamped (with a warning log) —
        exceeding it risks 429s and temporary bans.
        """
        if max_workers is None:
            effective_workers = MAX_PARALLEL_CONNECTIONS
        elif max_workers > MAX_PARALLEL_CONNECTIONS:
            self.logger.warning(
                "Requested max_workers=%d exceeds EUMDAC's %d-connection ceiling; clamping.",
                max_workers,
                MAX_PARALLEL_CONNECTIONS,
            )
            effective_workers = MAX_PARALLEL_CONNECTIONS
        else:
            effective_workers = max_workers

        self.logger.info(
            "Fetching %d product(s) with %d parallel worker(s)", len(products), effective_workers
        )

        with ThreadPoolExecutor(max_workers=effective_workers) as executor:
            future_to_product = {
                executor.submit(
                    self._fetch_single_product_with_retry, product, str(product), max_retries
                ): str(product)
                for product in products
            }
            for future in as_completed(future_to_product):
                product_id = future_to_product[future]
                try:
                    result = future.result()
                    if result:
                        downloaded_files.append(result)
                        self.logger.info(
                            "Download complete (%d/%d): %s",
                            len(downloaded_files),
                            len(products),
                            product_id,
                        )
                except Exception as e:
                    self.logger.error("Failed to download %s: %s", product_id, e)

    def _fetch_single_product_with_retry(
        self,
        product,
        product_id: str,
        max_retries: int,
    ) -> Path | None:
        """Fetch + validate a single product, retrying transient and corrupt
        outcomes. The retry budget is shared between network errors and
        post-download integrity failures. After exhaustion on corruption the
        file is deleted and a quarantine sidecar is written.
        """
        import time

        last_corrupt_reason: Optional[str] = None
        for attempt in range(max_retries):
            try:
                return self._fetch_single_product(product, product_id)
            except (
                requests.exceptions.RequestException,
                urllib3.exceptions.HTTPError,
                OSError,
            ) as e:
                # urllib3.HTTPError covers ProtocolError / IncompleteRead that
                # eumdac's streaming download raises mid-transfer; OSError
                # covers broken-pipe / disk-write failures.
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
                last_corrupt_reason = e.reason
                if attempt < max_retries - 1:
                    wait_time = 2**attempt
                    self.logger.warning(
                        "Corrupt download for %s (%s), attempt %d/%d. Retrying in %ds...",
                        product_id,
                        e.reason,
                        attempt + 1,
                        max_retries,
                        wait_time,
                    )
                    time.sleep(wait_time)
                else:
                    self.logger.error(
                        "Persistent corruption for %s after %d attempts: %s. Quarantining.",
                        product_id,
                        max_retries,
                        e.reason,
                    )
            except ProductError as e:
                self.logger.error("Product error for %s: %s", product_id, e.msg)
                return None

        if last_corrupt_reason is not None:
            local_name = product_id if product_id.endswith(".zip") else product_id + ".zip"
            local_path = self.config.download_dir / local_name
            write_quarantine(
                local_path,
                last_corrupt_reason,
                attempts=max_retries,
                cooloff_hours=self.config.quarantine_cooloff_hours,
            )
        return None

    def _fetch_single_product(self, product, product_id: str) -> Path | None:
        """Download a product atomically and validate before publishing.

        Writes to ``<name>.zip.partial``, runs size + zip-magic checks against
        the product's authoritative metadata, and only renames into place when
        validation passes. The partial is deleted on any non-success exit.
        """
        if not product_id.endswith(".zip"):
            product_id = product_id + ".zip"
        local_path = self.config.download_dir / product_id
        partial_path = local_path.with_suffix(local_path.suffix + ".partial")
        local_path.parent.mkdir(parents=True, exist_ok=True)

        expected_size_kb_raw = getattr(product, "size", None)
        expected_size_kb = int(expected_size_kb_raw) if expected_size_kb_raw is not None else None

        published = False
        try:
            try:
                with product.open() as fsrc:
                    with open(partial_path, mode="wb") as fdst:
                        shutil.copyfileobj(fsrc, fdst, length=1024 * 1024)
            except ProductError as e:
                self.logger.error("Error opening product: %s", e.msg)
                raise

            ok, kind, reason = zip_is_valid(partial_path, expected_size_kb=expected_size_kb)
            if not ok:
                assert kind is not None
                assert reason is not None
                raise CorruptDownloadError(kind, reason)

            partial_path.replace(local_path)
            published = True
            clear_quarantine(local_path)
            self.logger.info("Downloaded: %s -> %s", product_id, local_path)
            return local_path
        finally:
            # Any exit other than a successful publish must leave nothing
            # partial behind. Truncated streams land here from
            # urllib3.exceptions.ProtocolError mid-copy.
            if not published:
                self._unlink_quietly(partial_path)

    @staticmethod
    def _unlink_quietly(path: Path) -> None:
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass


# Re-export so callers can `from eumdac_store.fetcher import CorruptKind` etc.
__all__ = ["EumdacFetcher", "CorruptKind", "CorruptDownloadError", "MAX_PARALLEL_CONNECTIONS"]
