from __future__ import annotations

import datetime

from eumdac_store import catalog

from conftest import make_zip_bytes, name_for

JAN_1 = datetime.datetime(2026, 1, 1, 2, 57, 0)
JAN_2 = datetime.datetime(2026, 1, 2, 3, 15, 0)


def _write_zip(config, dt, sat="M01"):
    config.product_dir.mkdir(parents=True, exist_ok=True)
    name = name_for(dt, sat) + ".zip"
    (config.product_dir / name).write_bytes(make_zip_bytes(kib=2))
    return name


def test_sync_rebuilds_table_to_disk_row_count(config):
    _write_zip(config, JAN_1)
    _write_zip(config, JAN_2)
    assert catalog.sync(config) == 2


def test_present_filenames_returns_basenames(config):
    n1 = _write_zip(config, JAN_1)
    n2 = _write_zip(config, JAN_2, sat="M03")
    present = catalog.present_filenames(config)
    assert present == {n1, n2}


def test_present_filenames_ignores_sidecars(config):
    n1 = _write_zip(config, JAN_1)
    # Sidecar suffixes must not be globbed by the *.zip product.
    (config.product_dir / (n1 + ".partial")).write_bytes(b"x")
    (config.product_dir / (n1 + ".quarantine")).write_text("{}")
    (config.product_dir / (n1 + ".corrupt.20260101T000000Z")).write_bytes(b"x")
    present = catalog.present_filenames(config)
    assert present == {n1}


def test_present_filenames_empty_dir(config):
    config.product_dir.mkdir(parents=True, exist_ok=True)
    assert catalog.present_filenames(config) == set()


def test_sync_removes_stale_root_catalog(tmp_path):
    from eumdac_store.config import StoreConfig
    from conftest import ASCAT_SZF

    cfg = StoreConfig(download_root_dir=tmp_path / "root", **ASCAT_SZF)
    cfg.product_dir.mkdir(parents=True)
    old = tmp_path / "root" / "catalog.duckdb"
    old.write_bytes(b"stale")
    (tmp_path / "root" / "catalog.duckdb.wal").write_bytes(b"stale")

    catalog.sync(cfg)

    assert not old.exists() and not (tmp_path / "root" / "catalog.duckdb.wal").exists()
    assert cfg.catalog_path.exists()


def test_sync_keeps_root_catalog_when_it_is_the_configured_one(tmp_path):
    from eumdac_store.config import StoreConfig
    from conftest import ASCAT_SZF

    root = tmp_path / "root"
    cfg = StoreConfig(download_root_dir=root, catalog_file=root / "catalog.duckdb", **ASCAT_SZF)
    cfg.product_dir.mkdir(parents=True)
    catalog.sync(cfg)
    assert (root / "catalog.duckdb").exists()
