from __future__ import annotations

from pathlib import Path

from ducat.catalog import open_catalog, sync_product
from ducat.extract import RegexExtractor
from ducat.registry import ProductConfig

from .config import StoreConfig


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
    config.catalog_path.parent.mkdir(parents=True, exist_ok=True)
    con = open_catalog(str(config.catalog_path))
    try:
        return sync_product(con, raw_product(config))
    finally:
        con.close()


def present_filenames(config: StoreConfig, *, resync: bool = True) -> set[str]:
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
