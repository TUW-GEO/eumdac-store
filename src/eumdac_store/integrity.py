"""Download integrity validation + quarantine sidecar helpers.

Lifted from ``app/fetchers/eumdac_fetcher.py`` in ascat-zarr-nrt (which is
now the *listing-only* half of the split). The validation and quarantine
logic is behaviour-identical — only reshaped from private methods into free
functions so both the fetcher and the service can call them.

Two integrity checks that actually mean something on a freshly downloaded
zip: byte size against EUMDAC's authoritative ``product.size`` (reported in
floored kilobytes), and ZIP magic / central-directory structure. MD5 is
deliberately *not* checked — EUMDAC has been observed publishing wrong MD5
metadata, and re-zipping products with new timestamps changes the whole-file
digest without altering the science data.
"""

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
    """Why a zip failed validation.

    Every kind indicates real on-disk damage (size mismatch or broken ZIP
    structure).
    """

    MISSING = "missing"
    SIZE = "size"
    ZIP = "zip"


class CorruptDownloadError(Exception):
    """Raised when a freshly downloaded file fails integrity validation."""

    def __init__(self, kind: CorruptKind, reason: str):
        super().__init__(reason)
        self.kind = kind
        self.reason = reason


def zip_is_valid(
    path: Path,
    expected_size_kb: Optional[int] = None,
) -> tuple[bool, Optional[CorruptKind], Optional[str]]:
    """Validate a zip on disk. Returns ``(ok, kind, reason)``.

    Order: existence → size (cheap reject) → zip magic bytes.

    ``expected_size_kb`` matches EUMDAC's ``product.size``, which is the
    file's byte length **floored to whole kilobytes** — so the on-disk byte
    count and ``expected_size_kb * 1024`` differ by 0..1023 bytes even for a
    perfectly-downloaded file. We compare via floor division, tolerating that
    sub-KB residue.

    Used for both fresh downloads and pre-existing-file reconcile; the two
    call sites want the same size + ZIP checks (MD5 is never used).
    """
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
    if not zipfile.is_zipfile(path):
        return (
            False,
            CorruptKind.ZIP,
            "not a valid zip file (magic bytes / central directory check failed)",
        )
    return True, None, None


# --------------------------------------------------------------- quarantine


def quarantine_path(path: Path) -> Path:
    return path.with_suffix(path.suffix + ".quarantine")


def is_actively_quarantined(path: Path, cooloff_hours: float) -> bool:
    """True while ``<name>.quarantine`` is younger than ``cooloff_hours``.

    A young sidecar means the EUMDAC source itself was serving a corrupt
    file recently; skip refetch. Older sidecars are stale — the product is
    retried on its own, giving EUMETSAT a chance to republish without
    operator intervention.
    """
    qp = quarantine_path(path)
    if not qp.exists():
        return False
    age_hours = (time.time() - qp.stat().st_mtime) / 3600
    return age_hours < cooloff_hours


def write_quarantine(path: Path, reason: str, attempts: int, cooloff_hours: float) -> None:
    qp = quarantine_path(path)
    payload = {
        "filename": path.name,
        "reason": reason,
        "attempts": attempts,
        "quarantined_at": datetime.datetime.utcnow().isoformat() + "Z",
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
