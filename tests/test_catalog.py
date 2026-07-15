"""ducat glue: sync a tmp dir of raw zips and read presence back out."""

from __future__ import annotations

import datetime

from eumdac_store import catalog

from conftest import make_zip_bytes, name_for

JAN_1 = datetime.datetime(2026, 1, 1, 2, 57, 0)
JAN_2 = datetime.datetime(2026, 1, 2, 3, 15, 0)


def _write_zip(config, dt, sat="M01"):
    config.download_dir.mkdir(parents=True, exist_ok=True)
    name = name_for(dt, sat) + ".zip"
    (config.download_dir / name).write_bytes(make_zip_bytes(kib=2))
    return name


def test_sync_counts_rows(config):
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
    (config.download_dir / (n1 + ".partial")).write_bytes(b"x")
    (config.download_dir / (n1 + ".quarantine")).write_text("{}")
    (config.download_dir / (n1 + ".corrupt.20260101T000000Z")).write_bytes(b"x")
    present = catalog.present_filenames(config)
    assert present == {n1}


def test_present_filenames_empty_dir(config):
    config.download_dir.mkdir(parents=True, exist_ok=True)
    assert catalog.present_filenames(config) == set()
