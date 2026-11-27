# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 TU Wien
# SPDX-FileContributor: For a full list of authors, see the AUTHORS file.

from __future__ import annotations

import datetime
import json
import logging
import time
import zipfile
from enum import Enum
from pathlib import Path
from typing import Optional

logger = logging.getLogger("eumdac_store.integrity")


class CorruptKind(str, Enum):
    MISSING = "missing"
    SIZE = "size"
    ZIP = "zip"


class CorruptDownloadError(Exception):
    def __init__(self, kind: CorruptKind, reason: str):
        super().__init__(reason)
        self.kind = kind
        self.reason = reason


def zip_is_valid(
    path: Path,
    expected_size_kb: Optional[int] = None,
) -> tuple[bool, Optional[CorruptKind], Optional[str]]:
    if not path.exists():
        return False, CorruptKind.MISSING, "missing"
    actual_size = path.stat().st_size
    if expected_size_kb is not None:
        actual_kb_floor = actual_size // 1024
        if actual_kb_floor != expected_size_kb:
            return (
                False,
                CorruptKind.SIZE,
                f"size {actual_size} bytes (floor {actual_kb_floor} KB) "
                f"!= expected {expected_size_kb} KB",
            )
    with path.open("rb") as fh:
        is_zip = zipfile.is_zipfile(fh)
    if not is_zip:
        return (
            False,
            CorruptKind.ZIP,
            "not a valid zip file (magic bytes / central directory check failed)",
        )
    return True, None, None


def quarantine_path(path: Path) -> Path:
    return path.with_suffix(path.suffix + ".quarantine")


def is_actively_quarantined(path: Path, cooloff_hours: float) -> bool:
    qp = quarantine_path(path)
    if not qp.exists():
        return False
    mtime = qp.stat().st_mtime or _recorded_quarantine_time(qp)
    age_hours = (time.time() - mtime) / 3600
    return age_hours < cooloff_hours


def _recorded_quarantine_time(qp) -> float:
    """The sidecar's own ``quarantined_at``, for stores that report no mtime."""
    try:
        stamp = json.loads(qp.read_text())["quarantined_at"]
        # Written as isoformat() + "Z" on an aware datetime ("...+00:00Z").
        stamp = stamp.removesuffix("Z")
        dt = datetime.datetime.fromisoformat(stamp)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.UTC)
        return dt.timestamp()
    except (OSError, ValueError, KeyError, TypeError):
        return 0.0


def write_quarantine(
    path: Path,
    reason: str,
    attempts: int,
    cooloff_hours: float,
    *,
    kind: Optional[CorruptKind] = None,
) -> None:
    qp = quarantine_path(path)
    payload = {
        "filename": path.name,
        "kind": kind.value if kind else None,
        "reason": reason,
        "attempts": attempts,
        "quarantined_at": datetime.datetime.now(datetime.UTC).isoformat() + "Z",
        "cooloff_hours": cooloff_hours,
        "note": (
            "EUMDAC source repeatedly returned a corrupt file. "
            "Sidecar will be ignored after cooloff; remove manually to retry sooner."
        ),
    }
    try:
        qp.write_text(json.dumps(payload, indent=2))
    except OSError as e:
        logger.error("Could not write quarantine sidecar %s: %s", qp.name, e)


def clear_quarantine(path: Path) -> None:
    qp = quarantine_path(path)
    if qp.exists():
        try:
            qp.unlink()
            logger.info("Cleared stale quarantine sidecar: %s", qp.name)
        except OSError as e:
            logger.warning("Could not clear quarantine sidecar %s: %s", qp.name, e)
