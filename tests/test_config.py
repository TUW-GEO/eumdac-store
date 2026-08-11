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
    "sat_group",
    "start_group",
    "end_group",
]


@pytest.mark.parametrize("field", REQUIRED_FIELDS)
def test_missing_required_field_raises(field: str) -> None:
    kwargs = dict(ASCAT_SZF)
    kwargs.pop(field)
    with pytest.raises(ValidationError) as excinfo:
        StoreConfig(**kwargs)
    assert field in str(excinfo.value)


def test_all_required_fields_present_constructs() -> None:
    StoreConfig(**ASCAT_SZF)


def test_from_yaml_loads_example_config() -> None:
    example = Path(__file__).resolve().parents[1] / "examples" / "ascat_szf.yaml"
    assert example.exists()
    cfg = StoreConfig.from_yaml(example)
    for field, value in ASCAT_SZF.items():
        assert getattr(cfg, field) == value


def test_from_yaml_kwargs_override_file(tmp_path: Path) -> None:
    example = Path(__file__).resolve().parents[1] / "examples" / "ascat_szf.yaml"
    cfg = StoreConfig.from_yaml(example, collection_id="EO:OTHER:COLL", download_dir=tmp_path / "x")
    assert cfg.collection_id == "EO:OTHER:COLL"
    assert cfg.download_dir == tmp_path / "x"
    assert cfg.filename_pattern == ASCAT_SZF["filename_pattern"]
