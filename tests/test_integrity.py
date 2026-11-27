# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 TU Wien
# SPDX-FileContributor: For a full list of authors, see the AUTHORS file.

from __future__ import annotations

import os
import time

from eumdac_store.integrity import (
    CorruptKind,
    is_actively_quarantined,
    quarantine_path,
    write_quarantine,
    zip_is_valid,
)

from conftest import make_zip_bytes


def test_zip_is_valid_accepts_well_formed_zip(tmp_path):
    p = tmp_path / "good.zip"
    p.write_bytes(make_zip_bytes())
    ok, kind, reason = zip_is_valid(p)
    assert ok and kind is None and reason is None


def test_zip_is_valid_rejects_bad_magic(tmp_path):
    p = tmp_path / "bad.zip"
    p.write_bytes(b"this is not a zip" * 100)
    ok, kind, reason = zip_is_valid(p)
    assert not ok
    assert kind is CorruptKind.ZIP
    assert "not a valid zip" in reason


def test_zip_is_valid_rejects_size_mismatch(tmp_path):
    payload = make_zip_bytes(kib=4)
    p = tmp_path / "good.zip"
    p.write_bytes(payload)
    ok, kind, reason = zip_is_valid(p, expected_size_kb=(len(payload) // 1024) + 1)
    assert not ok
    assert kind is CorruptKind.SIZE
    assert "size" in reason


def test_zip_is_valid_tolerates_subkb_size_residue(tmp_path):
    base = make_zip_bytes(kib=4)
    payload = base + b"\x00" * 500
    p = tmp_path / "good.zip"
    p.write_bytes(payload)
    expected_kb = len(payload) // 1024
    ok, kind, reason = zip_is_valid(p, expected_size_kb=expected_kb)
    assert ok, f"sub-KB residue should be tolerated; got {reason}"
    assert kind is None


def test_zip_is_valid_missing_file(tmp_path):
    ok, kind, _ = zip_is_valid(tmp_path / "nope.zip")
    assert not ok
    assert kind is CorruptKind.MISSING


def test_active_quarantine_blocks_then_expires(tmp_path):
    target = tmp_path / "x.zip"
    write_quarantine(target, "size mismatch", attempts=3, cooloff_hours=2.0)
    assert quarantine_path(target).exists()
    assert is_actively_quarantined(target, cooloff_hours=2.0) is True

    aged = time.time() - (3 * 3600)
    qp = quarantine_path(target)
    os.utime(qp, (aged, aged))
    assert is_actively_quarantined(target, cooloff_hours=2.0) is False


def test_quarantine_absent_is_not_active(tmp_path):
    assert is_actively_quarantined(tmp_path / "x.zip", cooloff_hours=2.0) is False
