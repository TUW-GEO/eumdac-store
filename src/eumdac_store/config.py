"""``StoreConfig`` — configuration for the EUMDAC downloader + ducat catalog.

Loaded from a small YAML file and/or the environment (prefix
``EUMDAC_STORE_``); CLI flags override individual fields. Secrets
(``EUMDAC_KEY`` / ``EUMDAC_SECRET``) are read from the environment / ``.env``
directly by the fetcher — never through this model — matching how
ascat-zarr-nrt handles them.

``filename_pattern`` is the regex ducat's ``RegexExtractor`` uses to pull
(sat, start, end) out of a raw filename. The product-defining fields
(``collection_id``, ``product_name``, ``filename_glob``, ``filename_pattern``
and the regex group indices) are **required**, with no defaults — the ASCAT
SZF values ship as ``examples/ascat_szf.yaml``. Point these fields at another
collection to reuse the whole tool without code changes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import yaml
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# EUMDAC Data Store parallel-connection ceiling. Per EUMETSAT's published
# rate limits, a single account is permitted at most 10 concurrent
# connections to the data store. Going above this risks 429s or temporary
# bans, so the parallel fetch path clamps to this regardless of caller intent.
MAX_PARALLEL_CONNECTIONS = 10


class StoreConfig(BaseSettings):
    """Downloader configuration.

    ``download_dir`` is where zips land; ``catalog_path`` is the ducat
    DuckDB file that records what's on disk. Both are required in practice
    (the CLI supplies sensible container defaults).
    """

    model_config = SettingsConfigDict(env_prefix="EUMDAC_STORE_", extra="ignore")

    collection_id: str
    download_dir: Path = Field(default_factory=lambda: Path("data/swaths"))
    catalog_path: Path = Field(default_factory=lambda: Path("data/catalog.duckdb"))

    product_name: str
    filename_glob: str
    filename_pattern: str
    sat_group: int
    start_group: int
    end_group: int

    # Download behaviour.
    max_workers: int = MAX_PARALLEL_CONNECTIONS
    max_retries: int = 3
    quarantine_cooloff_hours: float = 2.0

    @classmethod
    def from_yaml(cls, yaml_path: Optional[Path] = None, **overrides) -> "StoreConfig":
        """Load from YAML, letting env vars and explicit kwargs win over it."""
        config_dict: dict = {}
        if yaml_path and Path(yaml_path).exists():
            with open(yaml_path, "r") as f:
                loaded = yaml.safe_load(f)
                if loaded:
                    config_dict.update(loaded)
        config_dict.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**config_dict)
