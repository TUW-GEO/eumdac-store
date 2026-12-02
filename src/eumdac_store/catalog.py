# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 TU Wien
# SPDX-FileContributor: For a full list of authors, see the AUTHORS file.

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from ducats.catalog import open_catalog, sync_product
from ducats.queries import find_contiguity_gaps, find_coverage_gaps
from ducats.extract import RegexExtractor
from ducats.registry import ProductConfig

from .config import StoreConfig
from .storage import is_remote

logger = logging.getLogger("eumdac_store.catalog")


def _open(config: StoreConfig):
    config.catalog_path.parent.mkdir(parents=True, exist_ok=True)
    con = open_catalog(str(config.catalog_path))
    product_dir = config.product_dir
    if is_remote(product_dir):
        # ducats lists files with DuckDB's glob(); a registered fsspec filesystem
        # serves it with the same credentials the fetcher uses.
        con.register_filesystem(product_dir.fs)
    return con


def raw_product(config: StoreConfig) -> ProductConfig:
    return ProductConfig(
        name=config.product_name,
        base_dir=str(config.product_dir).rstrip("/") or "/",
        glob=config.filename_glob,
        extractor=RegexExtractor(
            pattern=config.filename_pattern,
            ts_format=config.filename_ts_format,
        ),
    )


def sync(config: StoreConfig) -> int:
    con = _open(config)
    try:
        rows = sync_product(con, raw_product(config))
    finally:
        con.close()
    _remove_root_catalog(config)
    return rows


def _remove_root_catalog(config: StoreConfig) -> None:
    """Drop a stale <root>/catalog.duckdb once the cache catalog has synced.

    Older versions kept the catalog in the root, where it would be copied with the
    zips and read as current.
    """
    old = config.root_catalog_path
    if old is None or not old.exists():
        return
    if old.resolve() == config.catalog_path.resolve():
        return
    for p in (old, old.with_name(old.name + ".wal")):
        try:
            p.unlink(missing_ok=True)
        except OSError as e:
            logger.warning("Could not remove stale catalog %s: %s", p, e)
            return
    logger.info("Removed stale root catalog %s (now %s)", old, config.catalog_path)


def present_filenames(config: StoreConfig, *, resync: bool = True) -> set[str]:
    con = _open(config)
    try:
        product = raw_product(config)
        if resync:
            sync_product(con, product)
        rows = con.execute(f"SELECT file FROM {product.name}").fetchall()
    finally:
        con.close()
    return {Path(r[0]).name for r in rows}


def gap_group_cols(config: StoreConfig) -> list[str]:
    if config.gap_group_cols is not None:
        return list(config.gap_group_cols)
    names = re.compile(config.filename_pattern).groupindex
    return [n for n in names if n not in ("start", "end")]


@dataclass(frozen=True)
class Gap:
    """A stretch the stored files don't cover, for one group (e.g. one satellite).

    ``kind`` is ``gap`` or ``overlap`` between two consecutive files (``start`` is the
    first one's end, ``end`` the next one's start), or ``missing`` or ``partial`` for
    buckets (``start`` of the first bucket to ``end`` of the last).
    """

    group: tuple
    kind: str
    start: datetime
    end: datetime


def gaps(
    config: StoreConfig,
    *,
    start: Optional[datetime] = None,
    end: Optional[datetime] = None,
    resync: bool = True,
) -> list[Gap]:
    """Gaps in the stored files within ``[start, end)``: breaks that begin in it, or the
    part of missing and partial buckets inside it.

    Without ``gap_bucket_seconds``, consecutive files of a group must chain (the next
    starts ``gap_min_seconds`` to ``gap_max_seconds`` after the last one ends). With
    it, every bucket between a group's first and last file must be covered, with
    ``gap_max_seconds`` of tolerance; a file without an end time covers its bucket.

    Syncs the catalog first. Times are naive UTC, as ducats stores them.
    """
    con = _open(config)
    try:
        product = raw_product(config)
        if resync:
            sync_product(con, product)
        groups = gap_group_cols(config)
        if config.gap_bucket_seconds:
            bucket = timedelta(seconds=config.gap_bucket_seconds)
            reports = find_coverage_gaps(
                con, product.name, groups, bucket=bucket,
                tolerance=timedelta(seconds=config.gap_max_seconds),
            )
            found = [
                Gap(r.group, kind, lo, hi + bucket)
                for r in reports
                for kind, ranges in (("missing", r.missing_ranges), ("partial", r.partial_ranges))
                for lo, hi in ranges
            ]
        else:
            reports = find_contiguity_gaps(
                con,
                product.name,
                groups,
                min_gap=timedelta(seconds=config.gap_min_seconds),
                max_gap=timedelta(seconds=config.gap_max_seconds),
            )
            found = [Gap(b.group, b.kind, b.end_ts, b.next_start_ts) for r in reports for b in r.breaks]
    finally:
        con.close()
    if resync:
        _remove_root_catalog(config)
    start, end = _naive_utc(start), _naive_utc(end)
    if config.gap_bucket_seconds:
        # buckets: the part of each range inside the window
        found = [
            Gap(g.group, g.kind, max(g.start, start or g.start), min(g.end, end or g.end))
            for g in found
            if (start is None or g.end > start) and (end is None or g.start < end)
        ]
    else:
        # breaks: those that begin in the window
        found = [
            g for g in found if (start is None or g.start >= start) and (end is None or g.start < end)
        ]
    return sorted(found, key=lambda g: (g.group, g.start))


def _naive_utc(t: Optional[datetime]) -> Optional[datetime]:
    if t is None or t.tzinfo is None:
        return t
    return t.astimezone(timezone.utc).replace(tzinfo=None)
