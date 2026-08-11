"""Shared fixtures — a fake eumdac product/collection so tests need no network.

Mirrors the stub surface used by ascat-zarr-nrt's fetcher tests: ``str()``
returns the product id; ``size`` is derived from the payload (KB, as eumdac
reports); ``open()`` yields the raw bytes.
"""

from __future__ import annotations

import datetime
import io
import zipfile

import pytest

from eumdac_store.config import StoreConfig
from eumdac_store.fetcher import EumdacFetcher

ASCAT_SZF = {
    "collection_id": "EO:EUM:DAT:METOP:ASCSZF1B",
    "product_name": "raw",
    "filename_glob": "*.zip",
    "filename_pattern": r"ASCA_SZF_1B_(M\d{2})_(\d{14})Z_(\d{14})Z_.+\.zip$",
    "sat_group": 1,
    "start_group": 2,
    "end_group": 3,
}


class StubProduct:
    def __init__(
        self,
        name: str,
        sensing_start: datetime.datetime,
        *,
        sensing_end: datetime.datetime | None = None,
        payload: bytes | None = None,
    ):
        self._name = name
        self.sensing_start = sensing_start
        self.sensing_end = sensing_end if sensing_end is not None else sensing_start
        self._payload = payload or b""

    def __str__(self) -> str:
        return self._name

    @property
    def size(self) -> int:
        return len(self._payload) // 1024

    def open(self):
        return io.BytesIO(self._payload)


class StubCollection:
    def __init__(self, products):
        self._products = list(products)

    def search(self, dtstart: datetime.datetime, dtend: datetime.datetime):
        return [
            p
            for p in self._products
            if dtstart <= p.sensing_start < dtend or dtstart <= p.sensing_end < dtend
        ]


def make_zip_bytes(kib: int = 4) -> bytes:
    """A valid zip padded up to a whole-KB boundary (deterministic size)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("inner.bin", b"x" * (kib * 1024))
    raw = buf.getvalue()
    pad = (1024 - len(raw) % 1024) % 1024
    return raw + b"\0" * pad


def name_for(dt: datetime.datetime, sat: str = "M01") -> str:
    stamp = dt.strftime("%Y%m%d%H%M%S")
    return f"ASCA_SZF_1B_{sat}_{stamp}Z_{stamp}Z_N_O_{stamp}Z"


@pytest.fixture
def config(tmp_path) -> StoreConfig:
    return StoreConfig(
        download_dir=tmp_path / "swaths",
        catalog_path=tmp_path / "catalog.duckdb",
        **ASCAT_SZF,
    )


@pytest.fixture
def fetcher(config) -> EumdacFetcher:
    """A fetcher with authentication skipped; tests set ``.collection``."""
    f = EumdacFetcher(config, authenticate=False)
    f.collection = StubCollection([])
    config.download_dir.mkdir(parents=True, exist_ok=True)
    return f
