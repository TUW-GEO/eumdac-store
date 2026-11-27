# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 TU Wien
# SPDX-FileContributor: For a full list of authors, see the AUTHORS file.

from __future__ import annotations

import datetime
import io
import uuid
import zipfile
from pathlib import Path

import fsspec
import pytest
import yaml

from eumdac_store.config import StoreConfig
from eumdac_store.fetcher import EumdacFetcher

ASCAT_SZF = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "examples" / "ascat_szf.yaml").read_text()
)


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

    def search(self, dtstart=None, dtend=None):
        if dtstart is None and dtend is None:
            return list(self._products)
        if dtstart is None:
            return [p for p in self._products if p.sensing_start < dtend]
        if dtend is None:
            return [p for p in self._products if dtstart <= p.sensing_end]
        return [
            p
            for p in self._products
            if dtstart <= p.sensing_start < dtend or dtstart <= p.sensing_end < dtend
        ]


def make_zip_bytes(kib: int = 4) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("inner.bin", date_time=(1980, 1, 1, 0, 0, 0))
        zf.writestr(info, b"x" * (kib * 1024))
    raw = buf.getvalue()
    pad = (1024 - len(raw) % 1024) % 1024
    return raw + b"\0" * pad


def name_for(dt: datetime.datetime, sat: str = "M01") -> str:
    stamp = dt.strftime("%Y%m%d%H%M%S")
    return f"ASCA_SZF_1B_{sat}_{stamp}Z_{stamp}Z_N_O_{stamp}Z"


@pytest.fixture(autouse=True)
def _cache_in_tmp(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))


@pytest.fixture(params=["local", "remote"])
def config(request, tmp_path, monkeypatch) -> StoreConfig:
    """Every test that takes ``config`` runs on a local root and on an fsspec URL root.

    The remote root is fsspec's in-memory filesystem, standing in for s3:// — the
    same UPath/fsspec code paths, no network.
    """
    if request.param == "local":
        yield StoreConfig(download_root_dir=tmp_path, **ASCAT_SZF)
        return
    root = f"memory://bucket/{uuid.uuid4().hex}"
    yield StoreConfig(download_root_dir=root, **ASCAT_SZF)
    fsspec.filesystem("memory").rm(root.removeprefix("memory://"), recursive=True)


@pytest.fixture
def fetcher(config) -> EumdacFetcher:
    f = EumdacFetcher(config, authenticate=False)
    f.collection = StubCollection([])
    config.product_dir.mkdir(parents=True, exist_ok=True)
    return f
