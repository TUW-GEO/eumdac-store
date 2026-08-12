from __future__ import annotations

from pathlib import Path
from typing import Optional

import yaml
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

EUMDAC_PARALLEL_CONNECTION_CEILING = 10


class StoreConfig(BaseSettings):

    model_config = SettingsConfigDict(env_prefix="EUMDAC_STORE_", extra="ignore")

    collection_id: str
    download_root_dir: Path
    product_name: str
    filename_glob: str
    filename_pattern: str
    sat_group: int
    start_group: int
    end_group: int

    max_workers: int = EUMDAC_PARALLEL_CONNECTION_CEILING
    max_retries: int = 3
    quarantine_cooloff_hours: float = 2.0

    @property
    def product_dir(self) -> Path:
        return self.download_root_dir / self.product_name

    @property
    def catalog_path(self) -> Path:
        return self.download_root_dir / "catalog.duckdb"

    @model_validator(mode="after")
    def _validate_product_name(self) -> "StoreConfig":
        if not self.product_name.isidentifier():
            raise ValueError(
                f"product_name {self.product_name!r} must be a valid identifier "
                "— ducat uses it raw as a SQL table name"
            )
        return self

    @classmethod
    def from_yaml(cls, yaml_path: Optional[Path] = None, **overrides) -> "StoreConfig":
        config_dict: dict = {}
        if yaml_path and Path(yaml_path).exists():
            with open(yaml_path, "r") as f:
                loaded = yaml.safe_load(f)
                if loaded:
                    config_dict.update(loaded)
        config_dict.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**config_dict)
