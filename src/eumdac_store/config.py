from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional, Union

import yaml
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .storage import StorePath, is_url, open_root

EUMDAC_PARALLEL_CONNECTION_CEILING = 10


class StoreConfig(BaseSettings):

    model_config = SettingsConfigDict(env_prefix="EUMDAC_STORE_", extra="ignore")

    collection_id: str
    # A local directory, or a URL such as s3://bucket/prefix (needs eumdac-store[s3]).
    download_root_dir: Union[Path, str]
    # fsspec options for a URL root, e.g. {profile: ..., endpoint_url: ...}; s3fs
    # also reads AWS_PROFILE / AWS_ENDPOINT_URL / AWS_* keys from the environment.
    storage_options: dict[str, Any] = {}
    # The DuckDB catalog is always a local file. Default: <download_root_dir>/catalog.duckdb
    # for a local root, $XDG_CACHE_HOME/eumdac-store/<bucket>/<prefix>/catalog.duckdb for a URL.
    catalog_file: Optional[Path] = None
    product_name: str
    filename_glob: str
    filename_pattern: str
    filename_ts_format: str = "%Y%m%d%H%M%S"

    max_workers: int = EUMDAC_PARALLEL_CONNECTION_CEILING
    max_retries: int = 3
    quarantine_cooloff_hours: float = 2.0

    @field_validator("download_root_dir", mode="before")
    @classmethod
    def _root_path_or_url(cls, v: Any) -> Any:
        if isinstance(v, str) and not is_url(v):
            return Path(v)
        if isinstance(v, str):
            return v.rstrip("/")
        return v

    @property
    def is_remote(self) -> bool:
        return is_url(self.download_root_dir)

    @property
    def root(self) -> StorePath:
        return open_root(self.download_root_dir, self.storage_options)

    @property
    def product_dir(self) -> StorePath:
        return self.root / self.product_name

    @property
    def catalog_path(self) -> Path:
        if self.catalog_file is not None:
            return Path(self.catalog_file)
        if not self.is_remote:
            return Path(self.download_root_dir) / "catalog.duckdb"
        cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        _, _, rest = str(self.download_root_dir).partition("://")
        return cache / "eumdac-store" / rest / "catalog.duckdb"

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
