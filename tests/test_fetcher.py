"""Search + download path: atomic publish, retry budget, quarantine, clamp."""

from __future__ import annotations

import datetime
import io
import json

import pytest
import urllib3.exceptions

from eumdac_store import fetcher as fetcher_mod
from eumdac_store.config import MAX_PARALLEL_CONNECTIONS
from eumdac_store.fetcher import CorruptDownloadError
from eumdac_store.integrity import quarantine_path

from conftest import StubCollection, StubProduct, make_zip_bytes, name_for

JAN_1 = datetime.datetime(2026, 1, 1, 2, 57, 0)
JAN_2 = datetime.datetime(2026, 1, 2, 3, 15, 0)
JAN_3 = datetime.datetime(2026, 1, 3, 1, 30, 0)


class _NoSleepTime:
    @staticmethod
    def sleep(_seconds: float) -> None:
        return None

    @staticmethod
    def time() -> float:
        import time

        return time.time()


# --------------------------------------------------------------- search


def test_search_filters_to_requested_dates(fetcher):
    fetcher.collection = StubCollection(
        [
            StubProduct(name_for(JAN_1), JAN_1),
            StubProduct(name_for(JAN_2), JAN_2),
            StubProduct(name_for(JAN_3), JAN_3),
        ]
    )
    products = fetcher.search(specific_dates=[JAN_1, JAN_3])
    stamps = [str(p) for p in products]
    assert any(JAN_1.strftime("%Y%m%d") in s for s in stamps)
    assert any(JAN_3.strftime("%Y%m%d") in s for s in stamps)
    assert not any(JAN_2.strftime("%Y%m%d") in s for s in stamps)


def test_search_days_path(fetcher):
    now = datetime.datetime.utcnow()
    recent = now - datetime.timedelta(hours=6)
    ancient = now - datetime.timedelta(days=10)
    fetcher.collection = StubCollection(
        [StubProduct(name_for(recent), recent), StubProduct(name_for(ancient), ancient)]
    )
    products = fetcher.search(days=1)
    assert len(products) == 1
    assert recent.strftime("%Y%m%d") in str(products[0])


def test_search_requires_a_window(fetcher):
    with pytest.raises(ValueError, match="one of"):
        fetcher.search()


def test_search_start_end(fetcher):
    fetcher.collection = StubCollection(
        [StubProduct(name_for(JAN_1), JAN_1), StubProduct(name_for(JAN_3), JAN_3)]
    )
    products = fetcher.search(start=JAN_1 - datetime.timedelta(hours=1), end=JAN_2)
    assert len(products) == 1
    assert JAN_1.strftime("%Y%m%d") in str(products[0])


def test_product_filename_appends_zip(fetcher):
    assert fetcher.product_filename(StubProduct("foo", JAN_1)) == "foo.zip"
    assert fetcher.product_filename(StubProduct("foo.zip", JAN_1)) == "foo.zip"


# --------------------------------------------------------------- download


def test_fetch_single_product_atomic_success(fetcher):
    payload = make_zip_bytes(kib=4)
    pid = name_for(JAN_1)
    product = StubProduct(pid, JAN_1, payload=payload)
    result = fetcher._fetch_single_product(product, pid)
    assert result is not None and result.exists()
    assert result.read_bytes() == payload
    assert not result.with_suffix(result.suffix + ".partial").exists()


def test_fetch_single_product_size_failure_deletes_partial(fetcher):
    class _BadStub(StubProduct):
        @property
        def size(self) -> int:
            return 999999

    product = _BadStub(name_for(JAN_1), JAN_1, payload=make_zip_bytes(kib=4))
    with pytest.raises(CorruptDownloadError, match="size"):
        fetcher._fetch_single_product(product, str(product))
    final = fetcher.config.download_dir / (str(product) + ".zip")
    assert not final.exists()
    assert not final.with_suffix(final.suffix + ".partial").exists()


def test_fetch_single_product_clears_quarantine_on_success(fetcher):
    pid = name_for(JAN_1)
    product = StubProduct(pid, JAN_1, payload=make_zip_bytes(kib=4))
    final = fetcher.config.download_dir / (pid + ".zip")
    quarantine_path(final).write_text("{}")
    fetcher._fetch_single_product(product, pid)
    assert not quarantine_path(final).exists()


def test_retry_quarantines_after_persistent_corruption(fetcher, monkeypatch):
    class _AlwaysCorrupt(StubProduct):
        @property
        def size(self) -> int:
            return 999999

    product = _AlwaysCorrupt(name_for(JAN_1), JAN_1, payload=make_zip_bytes(kib=4))
    monkeypatch.setattr(fetcher_mod, "time", _NoSleepTime, raising=False)
    # fetcher imports time lazily inside the retry method; patch builtins too.
    import time as _t

    monkeypatch.setattr(_t, "sleep", lambda *_: None)

    result = fetcher._fetch_single_product_with_retry(product, str(product), max_retries=3)
    assert result is None
    sidecar = quarantine_path(fetcher.config.download_dir / (str(product) + ".zip"))
    assert sidecar.exists()
    payload_json = json.loads(sidecar.read_text())
    assert payload_json["attempts"] == 3
    assert "size" in payload_json["reason"]


def test_retry_recovers_from_protocol_error(fetcher, monkeypatch):
    payload = make_zip_bytes(kib=4)
    attempts: list[int] = []

    class _Flaky(StubProduct):
        def open(self):
            attempts.append(1)
            if len(attempts) == 1:
                raise urllib3.exceptions.ProtocolError("Connection broken: IncompleteRead")
            return io.BytesIO(self._payload)

    product = _Flaky(name_for(JAN_1), JAN_1, payload=payload)
    import time as _t

    monkeypatch.setattr(_t, "sleep", lambda *_: None)

    result = fetcher._fetch_single_product_with_retry(product, str(product), max_retries=3)
    assert result is not None and result.exists()
    assert len(attempts) == 2


def test_partial_cleaned_up_on_protocol_error(fetcher):
    class _BlowupStream:
        def __init__(self, payload: bytes):
            self._buf = io.BytesIO(payload)
            self._read_some = False

        def read(self, n=-1):
            if not self._read_some:
                self._read_some = True
                return self._buf.read(min(64, n if n >= 0 else 64))
            raise urllib3.exceptions.ProtocolError("Connection broken: IncompleteRead")

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class _Blowup(StubProduct):
        def open(self):
            return _BlowupStream(self._payload)

    product = _Blowup(name_for(JAN_1), JAN_1, payload=make_zip_bytes(kib=4))
    with pytest.raises(urllib3.exceptions.ProtocolError):
        fetcher._fetch_single_product(product, str(product))
    final = fetcher.config.download_dir / (str(product) + ".zip")
    assert not final.exists()
    assert not final.with_suffix(final.suffix + ".partial").exists()


# --------------------------------------------------- parallel-connection clamp


def _spy_executor(captured):
    from concurrent.futures import ThreadPoolExecutor

    real_init = ThreadPoolExecutor.__init__

    def _spy_init(self, max_workers=None, *args, **kwargs):
        captured.append(max_workers)
        real_init(self, max_workers=1, *args, **kwargs)

    return _spy_init


def test_fetch_parallel_default_uses_ceiling(fetcher, monkeypatch):
    captured: list = []
    monkeypatch.setattr("concurrent.futures.ThreadPoolExecutor.__init__", _spy_executor(captured))
    fetcher._fetch_products_parallel([], [], max_retries=1, max_workers=None)
    assert captured == [MAX_PARALLEL_CONNECTIONS]


def test_fetch_parallel_clamps_above_ceiling(fetcher, monkeypatch, caplog):
    captured: list = []
    monkeypatch.setattr("concurrent.futures.ThreadPoolExecutor.__init__", _spy_executor(captured))
    with caplog.at_level("WARNING", logger="eumdac_store.fetcher"):
        fetcher._fetch_products_parallel([], [], max_retries=1, max_workers=32)
    assert captured == [MAX_PARALLEL_CONNECTIONS]
    assert any("exceeds EUMDAC" in rec.message for rec in caplog.records)


def test_fetch_parallel_honours_lower_request(fetcher, monkeypatch):
    captured: list = []
    monkeypatch.setattr("concurrent.futures.ThreadPoolExecutor.__init__", _spy_executor(captured))
    fetcher._fetch_products_parallel([], [], max_retries=1, max_workers=3)
    assert captured == [3]
