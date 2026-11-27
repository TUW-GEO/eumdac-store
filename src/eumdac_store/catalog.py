from __future__ import annotations

import logging
from pathlib import Path

from ducat.catalog import open_catalog, sync_product
from ducat.extract import RegexExtractor
from ducat.registry import ProductConfig

from .config import StoreConfig
from .storage import is_remote

logger = logging.getLogger("eumdac_store.catalog")


def _open(config: StoreConfig):
    config.catalog_path.parent.mkdir(parents=True, exist_ok=True)
    con = open_catalog(str(config.catalog_path))
    product_dir = config.product_dir
    if is_remote(product_dir):
        # ducat lists files with DuckDB's glob(); a registered fsspec filesystem
        # serves it with the same credentials the fetcher uses.
        con.register_filesystem(product_dir.fs)
    return con


def raw_product(config: StoreConfig) -> ProductConfig:
    return ProductConfig(
        name=config.product_name,
        base_dir=str(config.product_dir),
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

    Catalogs used to sit in the download root. They are rebuilt from the listing on
    every sync, so the old file holds nothing the new one lacks; left in place it
    would be mirrored with the zips and read as current.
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
