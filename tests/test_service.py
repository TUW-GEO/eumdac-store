# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 TU Wien
# SPDX-FileContributor: For a full list of authors, see the AUTHORS file.

from __future__ import annotations

import datetime

from eumdac_store import catalog
from eumdac_store.integrity import quarantine_path, write_quarantine
from eumdac_store.service import EumdacStore

from conftest import StubCollection, StubProduct, make_zip_bytes, name_for

JAN_1 = datetime.datetime(2026, 1, 1, 2, 57, 0)
JAN_2 = datetime.datetime(2026, 1, 2, 3, 15, 0)


def _store(config, fetcher, products):
    fetcher.collection = StubCollection(products)
    return EumdacStore(config, fetcher=fetcher)


def test_download_fetches_and_syncs_catalog(config, fetcher):
    products = [
        StubProduct(name_for(JAN_1), JAN_1, payload=make_zip_bytes(kib=2)),
        StubProduct(name_for(JAN_2), JAN_2, payload=make_zip_bytes(kib=3)),
    ]
    store = _store(config, fetcher, products)

    result = store.download(specific_dates=[JAN_1, JAN_2])

    assert len(result.downloaded) == 2
    assert result.catalog_rows == 2
    # Files really on disk, catalog agrees.
    assert catalog.present_filenames(config, resync=False) == {
        name_for(JAN_1) + ".zip",
        name_for(JAN_2) + ".zip",
    }


def test_second_download_skips_present(config, fetcher):
    products = [StubProduct(name_for(JAN_1), JAN_1, payload=make_zip_bytes(kib=2))]
    store = _store(config, fetcher, products)

    first = store.download(specific_dates=[JAN_1])
    assert len(first.downloaded) == 1

    second = store.download(specific_dates=[JAN_1])
    assert second.downloaded == []
    assert second.skipped_present == [name_for(JAN_1) + ".zip"]


def test_download_skips_actively_quarantined(config, fetcher):
    products = [StubProduct(name_for(JAN_1), JAN_1, payload=make_zip_bytes(kib=2))]
    store = _store(config, fetcher, products)
    config.product_dir.mkdir(parents=True, exist_ok=True)
    local = config.product_dir / (name_for(JAN_1) + ".zip")
    write_quarantine(local, "size mismatch", attempts=3, cooloff_hours=2.0)

    result = store.download(specific_dates=[JAN_1])
    assert result.downloaded == []
    assert result.skipped_quarantined == [name_for(JAN_1) + ".zip"]
    assert quarantine_path(local).exists()


def test_download_refetches_corrupt_present(config, fetcher):
    name = name_for(JAN_1) + ".zip"
    products = [StubProduct(name_for(JAN_1), JAN_1, payload=make_zip_bytes(kib=2))]
    store = _store(config, fetcher, products)
    config.product_dir.mkdir(parents=True, exist_ok=True)
    # A file with the right name but garbage bytes: present in catalog, fails
    # validation → renamed aside and re-fetched.
    (config.product_dir / name).write_bytes(b"not a zip")

    result = store.download(specific_dates=[JAN_1])
    assert name in {p.name for p in result.downloaded}
    assert any(".corrupt." in p.name for p in config.product_dir.iterdir())
    # The re-fetched file is now a real zip.
    assert (config.product_dir / name).read_bytes() == make_zip_bytes(kib=2)


def test_download_empty_listing_syncs_catalog_and_returns_zero_rows(config, fetcher):
    store = _store(config, fetcher, [])
    result = store.download(specific_dates=[JAN_1])
    assert result.downloaded == []
    assert result.catalog_rows == 0

