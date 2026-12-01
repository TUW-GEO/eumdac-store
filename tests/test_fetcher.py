# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 TU Wien
# SPDX-FileContributor: For a full list of authors, see the AUTHORS file.

from __future__ import annotations

import datetime
import io
import json

import pytest
import urllib3.exceptions

from eumdac_store import fetcher as fetcher_mod
from eumdac.product import ProductError

from eumdac_store.fetcher import CorruptDownloadError
from eumdac_store.integrity import quarantine_path

from conftest import StubCollection, StubProduct, make_zip_bytes, name_for

JAN_1 = datetime.datetime(2026, 1, 1, 2, 57, 0)
JAN_2 = datetime.datetime(2026, 1, 2, 3, 15, 0)
JAN_3 = datetime.datetime(2026, 1, 3, 1, 30, 0)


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




def test_search_start_only_is_open_ended_up_to_now(fetcher):
    aware = lambda dt: dt.replace(tzinfo=datetime.UTC)
    fetcher.collection = StubCollection(
        [
            StubProduct(name_for(JAN_1), aware(JAN_1)),
            StubProduct(name_for(JAN_2), aware(JAN_2)),
            StubProduct(name_for(JAN_3), aware(JAN_3)),
        ]
    )
    products = fetcher.search(start=aware(JAN_2))
    stamps = [str(p) for p in products]
    assert any(d.strftime("%Y%m%d") in s for d in (JAN_2, JAN_3) for s in stamps)
    assert not any(JAN_1.strftime("%Y%m%d") in s for s in stamps)


def test_search_end_only_returns_everything_before_it(fetcher):
    aware = lambda dt: dt.replace(tzinfo=datetime.UTC)
    fetcher.collection = StubCollection(
        [
            StubProduct(name_for(JAN_1), aware(JAN_1)),
            StubProduct(name_for(JAN_2), aware(JAN_2)),
            StubProduct(name_for(JAN_3), aware(JAN_3)),
        ]
    )
    products = fetcher.search(end=aware(JAN_2))
    stamps = [str(p) for p in products]
    assert any(JAN_1.strftime("%Y%m%d") in s for s in stamps)
    assert not any(d.strftime("%Y%m%d") in s for d in (JAN_2, JAN_3) for s in stamps)



    now = datetime.datetime.now(datetime.UTC)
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


def test_search_uses_explicit_start_end_window(fetcher):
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


def test_fetch_single_product_publishes_validated_bytes_and_cleans_partial(fetcher):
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
    final = fetcher.config.product_dir / (str(product) + ".zip")
    assert not final.exists()
    assert not final.with_suffix(final.suffix + ".partial").exists()


def test_fetch_single_product_clears_quarantine_on_success(fetcher):
    pid = name_for(JAN_1)
    product = StubProduct(pid, JAN_1, payload=make_zip_bytes(kib=4))
    final = fetcher.config.product_dir / (pid + ".zip")
    quarantine_path(final).write_text("{}")
    fetcher._fetch_single_product(product, pid)
    assert not quarantine_path(final).exists()


def test_retry_quarantines_after_persistent_corruption(fetcher, monkeypatch):
    class _AlwaysCorrupt(StubProduct):
        @property
        def size(self) -> int:
            return 999999

    product = _AlwaysCorrupt(name_for(JAN_1), JAN_1, payload=make_zip_bytes(kib=4))
    monkeypatch.setattr(fetcher_mod.time, "sleep", lambda *_: None)

    result = fetcher._fetch_single_product_with_retry(product, str(product), max_retries=3)
    assert result is None
    sidecar = quarantine_path(fetcher.config.product_dir / (str(product) + ".zip"))
    assert sidecar.exists()
    payload_json = json.loads(sidecar.read_text())
    assert payload_json["attempts"] == 3
    assert payload_json["kind"] == "size"
    assert "size" in payload_json["reason"]


class _FailsFirst(StubProduct):
    """Raises ProductError with ``status`` on the first ``fails`` opens."""

    def __init__(self, *args, status, fails=1, **kwargs):
        super().__init__(*args, **kwargs)
        self.status, self.fails, self.opens = status, fails, 0

    def open(self):
        self.opens += 1
        if self.opens <= self.fails:
            raise ProductError("Could not download", {"status": self.status})
        return super().open()


def test_retry_recovers_from_rate_limit(fetcher, monkeypatch):
    product = _FailsFirst(name_for(JAN_1), JAN_1, payload=make_zip_bytes(kib=4), status=429)
    monkeypatch.setattr(fetcher_mod.time, "sleep", lambda *_: None)

    result = fetcher._fetch_single_product_with_retry(product, str(product), max_retries=3)
    assert result is not None
    assert product.opens == 2


def test_no_retry_on_client_error(fetcher, monkeypatch, caplog):
    product = _FailsFirst(name_for(JAN_1), JAN_1, payload=make_zip_bytes(kib=4), status=404)
    monkeypatch.setattr(fetcher_mod.time, "sleep", lambda *_: None)

    result = fetcher._fetch_single_product_with_retry(product, str(product), max_retries=3)
    assert result is None
    assert product.opens == 1
    assert "Could not download" in caplog.text


def test_retry_recovers_from_urllib3_protocol_error_mid_stream(fetcher, monkeypatch):
    payload = make_zip_bytes(kib=4)
    attempts: list[int] = []

    class _Flaky(StubProduct):
        def open(self):
            attempts.append(1)
            if len(attempts) == 1:
                raise urllib3.exceptions.ProtocolError("Connection broken: IncompleteRead")
            return io.BytesIO(self._payload)

    product = _Flaky(name_for(JAN_1), JAN_1, payload=payload)
    monkeypatch.setattr(fetcher_mod.time, "sleep", lambda *_: None)

    result = fetcher._fetch_single_product_with_retry(product, str(product), max_retries=3)
    assert result is not None and result.exists()
    assert len(attempts) == 2


def test_partial_deleted_on_urllib3_protocol_error_mid_stream(fetcher):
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
    final = fetcher.config.product_dir / (str(product) + ".zip")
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


def test_fetch_parallel_defaults_to_eumdac_ceiling_of_10(fetcher, monkeypatch):
    captured: list = []
    monkeypatch.setattr("concurrent.futures.ThreadPoolExecutor.__init__", _spy_executor(captured))
    fetcher.download_products([], max_retries=1, max_workers=None)
    assert captured == [10]


def test_fetch_parallel_clamps_32_down_to_eumdac_ceiling_of_10(fetcher, monkeypatch, caplog):
    captured: list = []
    monkeypatch.setattr("concurrent.futures.ThreadPoolExecutor.__init__", _spy_executor(captured))
    with caplog.at_level("WARNING", logger="eumdac_store.fetcher"):
        fetcher.download_products([], max_retries=1, max_workers=32)
    assert captured == [10]
    assert any("exceeds EUMDAC" in rec.message for rec in caplog.records)


def test_fetch_parallel_honours_request_below_ceiling(fetcher, monkeypatch):
    captured: list = []
    monkeypatch.setattr("concurrent.futures.ThreadPoolExecutor.__init__", _spy_executor(captured))
    fetcher.download_products([], max_retries=1, max_workers=3)
    assert captured == [3]


# ------------------------------------------------------------- credentials


def test_credentials_from_credentials_json_in_xdg_config_dir(monkeypatch, tmp_path):
    cred_file = tmp_path / "eumdac-store" / "credentials.json"
    cred_file.parent.mkdir(parents=True)
    cred_file.write_text(json.dumps({"consumer_key": "K", "consumer_secret": "S"}))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("EUMDAC_KEY", raising=False)
    monkeypatch.delenv("EUMDAC_SECRET", raising=False)
    assert fetcher_mod._load_credentials() == ("K", "S")


def test_env_vars_win_over_credentials_json(monkeypatch, tmp_path):
    cred_file = tmp_path / "eumdac-store" / "credentials.json"
    cred_file.parent.mkdir(parents=True)
    cred_file.write_text(json.dumps({"consumer_key": "FILE", "consumer_secret": "FILE"}))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("EUMDAC_KEY", "ENV")
    monkeypatch.setenv("EUMDAC_SECRET", "ENV")
    assert fetcher_mod._load_credentials() == ("ENV", "ENV")


def test_credentials_error_lists_credentials_json_location(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("EUMDAC_KEY", raising=False)
    monkeypatch.delenv("EUMDAC_SECRET", raising=False)
    with pytest.raises(ValueError, match="credentials.json"):
        fetcher_mod._load_credentials()


def test_eumdac_config_ignores_our_own_variables(monkeypatch, caplog):
    from eumdac import config as eumdac_config

    monkeypatch.setenv("EUMDAC_KEY", "k")
    monkeypatch.setenv("EUMDAC_SECRET", "s")
    monkeypatch.setenv("EUMDAC_STORE_PRODUCT_NAME", "szf")
    monkeypatch.setenv("EUMDAC_DOWNLOAD_APP_MAX_CHUNK_DOWNLOAD_ATTEMPTS", "7")
    monkeypatch.setattr(eumdac_config, "_config_instance", None)
    with caplog.at_level("WARNING"):
        fetcher_mod._eumdac_config_without_ours()
        value = eumdac_config.config["download_app_max_chunk_download_attempts"]
    assert "no matching config key" not in caplog.text
    assert value == "7"  # eumdac's own variables still apply
