# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 TU Wien
# SPDX-FileContributor: For a full list of authors, see the AUTHORS file.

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


def _touch(config, *names):
    config.product_dir.mkdir(parents=True, exist_ok=True)
    for n in names:
        (config.product_dir / n).write_bytes(b"x")


def _szf(sat, start, end):
    return f"ASCA_SZF_1B_{sat}_{start}Z_{end}Z_N_O_{end}Z.zip"


def test_gaps_reports_breaks_per_satellite_in_window(config):
    import datetime as dt

    _touch(
        config,
        _szf("M01", "20261126000000", "20261126014159"),
        _szf("M01", "20261126014200", "20261126032359"),  # chains (1 s)
        _szf("M01", "20261126050000", "20261126064159"),  # gap after 03:23:59
        _szf("M03", "20261126000000", "20261126014159"),
        _szf("M03", "20261126014159", "20261126032359"),  # chains (0 s)
    )
    breaks = catalog.gaps(config)
    assert [(b.kind, b.group, b.start) for b in breaks] == [
        ("gap", ("M01",), dt.datetime(2026, 11, 26, 3, 23, 59))
    ]
    assert catalog.gaps(config, start=dt.datetime(2026, 11, 26, 4, tzinfo=dt.UTC)) == []
    assert catalog.gap_group_cols(config) == ["sat"]


def test_gaps_cli_exits_4_on_a_gap(config, monkeypatch):
    import pytest
    from eumdac_store import cli

    _touch(
        config,
        _szf("M01", "20261126000000", "20261126014159"),
        _szf("M01", "20261126050000", "20261126064159"),
    )
    monkeypatch.setattr(cli, "_load_config", lambda args: config)
    with pytest.raises(SystemExit) as e:
        cli.main(["gaps"])
    assert e.value.code == 4
    _touch(config)  # no-op; a chained archive exits 0
    monkeypatch.setattr(cli, "_load_config", lambda args: config.model_copy(update={"gap_max_seconds": 99999}))
    cli.main(["gaps"])


def test_gaps_by_bucket_for_start_only_filenames(config):
    import datetime as dt

    config = config.model_copy(update={
        "filename_pattern": r"X_(?P<sat>M\d{2})_(?P<start>\d{14})\.zip$",
        "gap_bucket_seconds": 3600,
    })
    _touch(config, "X_M01_20261126000500.zip", "X_M01_20261126010500.zip", "X_M01_20261126040500.zip")
    found = catalog.gaps(config)
    assert [(g.kind, g.group, g.start, g.end) for g in found] == [
        ("missing", ("M01",), dt.datetime(2026, 11, 26, 2), dt.datetime(2026, 11, 26, 4))
    ]
    assert catalog.gaps(config, start=dt.datetime(2026, 11, 26, 4, tzinfo=dt.UTC)) == []
    # contiguity mode can't see these gaps: no end times to chain
    assert catalog.gaps(config.model_copy(update={"gap_bucket_seconds": None})) == []


def test_gaps_by_bucket_with_start_and_end(config):
    import datetime as dt

    _touch(
        config,
        _szf("M01", "20261126000000", "20261126014159"),
        _szf("M01", "20261126014200", "20261126032359"),
        _szf("M01", "20261126050000", "20261126064159"),
    )
    found = catalog.gaps(config.model_copy(update={"gap_bucket_seconds": 3600}))
    assert [(g.kind, g.start, g.end) for g in found] == [
        ("partial", dt.datetime(2026, 11, 26, 3), dt.datetime(2026, 11, 26, 4)),
        ("missing", dt.datetime(2026, 11, 26, 4), dt.datetime(2026, 11, 26, 5)),
        ("partial", dt.datetime(2026, 11, 26, 6), dt.datetime(2026, 11, 26, 7)),  # ends 06:41:59
    ]
