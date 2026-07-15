"""ducat glue — the on-disk catalog is the source of truth for *what we have*.

ducat's model is **sync-from-disk**: :func:`ducat.catalog.sync_product`
re-globs ``download_dir`` and rebuilds the product table to match. So:

- "skip files we already have" = sync, then read the filenames back out
  (:func:`present_filenames`);
- "update the db with newly-downloaded files" = sync again after the
  download.

ducat records presence + temporal coverage; it does **not** validate
integrity (size / zip magic) — that stays in :mod:`eumdac_store.integrity`.

The raw product built here has identical columns to
``ducat.examples.ascat.RAW`` (glob ``*.zip``, group column ``sat``), so a
catalog synced by either tool is interchangeable.
"""

from __future__ import annotations

from pathlib import Path

from ducat.catalog import open_catalog, sync_product
from ducat.extract import RegexExtractor
from ducat.registry import ProductConfig

from .config import StoreConfig


def raw_product(config: StoreConfig) -> ProductConfig:
    """Build the ducat ``ProductConfig`` for this store's download dir."""
    return ProductConfig(
        name=config.product_name,
        base_dir=str(config.download_dir),
        glob=config.filename_glob,
        extractor=RegexExtractor(
            pattern=config.filename_pattern,
            group_cols={"sat": config.sat_group},
            start_group=config.start_group,
            end_group=config.end_group,
        ),
        group_cols=["sat"],
    )


def sync(config: StoreConfig) -> int:
    """Re-glob ``download_dir`` into the catalog table. Returns the row count.

    The DuckDB file at ``config.catalog_path`` is created if needed; its
    parent directory is created too.
    """
    config.catalog_path.parent.mkdir(parents=True, exist_ok=True)
    con = open_catalog(str(config.catalog_path))
    try:
        return sync_product(con, raw_product(config))
    finally:
        con.close()


def present_filenames(config: StoreConfig, *, resync: bool = True) -> set[str]:
    """Return the set of raw-zip basenames currently on disk per the catalog.

    With ``resync=True`` (default) the catalog is synced from disk first, so
    the answer reflects reality — this is the authoritative "what we already
    have" set the downloader skips against. ducat stores the full path in the
    ``file`` column; we return basenames to compare against product names.
    """
    con = open_catalog(str(config.catalog_path))
    try:
        product = raw_product(config)
        if resync:
            config.catalog_path.parent.mkdir(parents=True, exist_ok=True)
            sync_product(con, product)
        rows = con.execute(f"SELECT file FROM {product.name}").fetchall()
    finally:
        con.close()
    return {Path(r[0]).name for r in rows}
