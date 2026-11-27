# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 TU Wien
# SPDX-FileContributor: For a full list of authors, see the AUTHORS file.

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from eumdac_store.config import StoreConfig

from conftest import ASCAT_SZF

REQUIRED_FIELDS = [
    "collection_id",
    "product_name",
    "filename_glob",
    "filename_pattern",
]


@pytest.mark.parametrize("field", REQUIRED_FIELDS)
def test_missing_required_field_raises(field: str) -> None:
    kwargs = dict(ASCAT_SZF)
    kwargs.pop(field)
    with pytest.raises(ValidationError) as excinfo:
        StoreConfig(**kwargs)
    assert field in str(excinfo.value)


def test_download_root_dir_is_required() -> None:
    with pytest.raises(ValidationError, match="download_root_dir"):
        StoreConfig(**ASCAT_SZF)


def test_all_required_fields_present_constructs(tmp_path: Path) -> None:
    StoreConfig(**ASCAT_SZF, download_root_dir=tmp_path)


def test_product_dir_and_catalog_derived_from_download_root_dir(tmp_path: Path) -> None:
    cfg = StoreConfig(**ASCAT_SZF, download_root_dir=tmp_path)
    assert cfg.product_dir == tmp_path / ASCAT_SZF["product_name"]
    assert cfg.catalog_path == (
        tmp_path / "cache" / "eumdac-store" / str(tmp_path.resolve()).lstrip("/") / "catalog.duckdb"
    )


def test_catalog_for_url_root_is_keyed_by_bucket_and_prefix(tmp_path: Path) -> None:
    cfg = StoreConfig(**ASCAT_SZF, download_root_dir="s3://bkt/some/prefix/")
    assert cfg.download_root_dir == "s3://bkt/some/prefix"
    assert cfg.catalog_path == tmp_path / "cache" / "eumdac-store" / "bkt/some/prefix" / "catalog.duckdb"
    assert cfg.root_catalog_path is None


def test_catalog_file_overrides_default(tmp_path: Path) -> None:
    cfg = StoreConfig(**ASCAT_SZF, download_root_dir=tmp_path, catalog_file=tmp_path / "c.duckdb")
    assert cfg.catalog_path == tmp_path / "c.duckdb"


@pytest.mark.parametrize("bad", ["ascat-raw", "ascat raw", "ascat.raw", "2raw", ""])
def test_product_name_must_be_identifier(bad: str, tmp_path: Path) -> None:
    kwargs = {**ASCAT_SZF, "product_name": bad, "download_root_dir": tmp_path}
    with pytest.raises(ValidationError, match="product_name"):
        StoreConfig(**kwargs)


def test_from_yaml_loads_example_config(tmp_path: Path) -> None:
    example = Path(__file__).resolve().parents[1] / "examples" / "ascat_szf.yaml"
    assert example.exists()
    cfg = StoreConfig.from_yaml(example, download_root_dir=tmp_path)
    for field, value in ASCAT_SZF.items():
        assert getattr(cfg, field) == value
    assert cfg.download_root_dir == tmp_path


def test_from_yaml_kwargs_override_file(tmp_path: Path) -> None:
    example = Path(__file__).resolve().parents[1] / "examples" / "ascat_szf.yaml"
    cfg = StoreConfig.from_yaml(example, collection_id="EO:OTHER:COLL", download_root_dir=tmp_path / "x")
    assert cfg.collection_id == "EO:OTHER:COLL"
    assert cfg.download_root_dir == tmp_path / "x"
    assert cfg.filename_pattern == ASCAT_SZF["filename_pattern"]
