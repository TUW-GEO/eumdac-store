# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 TU Wien
# SPDX-FileContributor: For a full list of authors, see the AUTHORS file.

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
    # A local directory, or a URL such as s3://bucket/prefix.
    download_root_dir: Union[Path, str]
    # fsspec options for a URL root, e.g. {profile: ..., endpoint_url: ...}; s3fs
    # also reads AWS_PROFILE / AWS_ENDPOINT_URL / AWS_* keys from the environment.
    storage_options: dict[str, Any] = {}
    # A local cache of the root's listing, rebuilt on every sync. Default:
    # $XDG_CACHE_HOME/eumdac-store/<root without scheme or leading />/catalog.duckdb
    catalog_file: Optional[Path] = None
    product_name: str
    filename_glob: str
    filename_pattern: str
    filename_ts_format: str = "%Y%m%d%H%M%S"

    max_workers: int = EUMDAC_PARALLEL_CONNECTION_CEILING
    max_retries: int = 3
    quarantine_cooloff_hours: float = 2.0

    # `gaps`: consecutive files of a group chain when the next starts between
    # gap_min_seconds and gap_max_seconds after the last one's end (SZF: 0-1 s).
    # With gap_bucket_seconds, every bucket must be covered instead, with
    # gap_max_seconds of tolerance (for files with only a start time in the name).
    # Groups default to the pattern's named groups other than start/end.
    gap_group_cols: Optional[list[str]] = None
    gap_min_seconds: float = 0.0
    gap_max_seconds: float = 1.0
    gap_bucket_seconds: Optional[float] = None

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
        cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        if self.is_remote:
            _, _, key = str(self.download_root_dir).partition("://")
        else:
            key = str(Path(self.download_root_dir).resolve()).lstrip("/")
        return cache / "eumdac-store" / key / "catalog.duckdb"

    @property
    def root_catalog_path(self) -> Optional[Path]:
        """Where catalogs lived before they moved to the cache: <root>/catalog.duckdb."""
        if self.is_remote:
            return None
        return Path(self.download_root_dir) / "catalog.duckdb"

    @model_validator(mode="after")
    def _validate_product_name(self) -> "StoreConfig":
        if not self.product_name.isidentifier():
            raise ValueError(
                f"product_name {self.product_name!r} must be a valid identifier "
                "(it is the catalog table name)"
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
