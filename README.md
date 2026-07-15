# eumdac-store

Robust EUMDAC downloader, split out of the ASCAT SWI NRT pipeline so the
download stage can run on its own hourly schedule, decoupled from resampling
and swath-stacking. Usable as a **Python API** and a **CLI**, and shipped as a
Docker image in the geo GitLab registry.

What it wraps around plain `eumdac download`:

- **Rate-limit awareness** — clamps parallel downloads to EUMDAC's
  10-concurrent-connection ceiling (overrides above it are clamped + warned).
- **Retries with backoff** — one shared budget covers transient network
  errors (`IncompleteRead` / `ProtocolError` mid-stream) and post-download
  integrity failures.
- **Integrity validation** — every fresh download is checked against EUMDAC's
  authoritative byte size (floored-KB) and ZIP magic / central directory
  before it's published. MD5 is deliberately *not* checked (EUMDAC has been
  observed publishing wrong MD5 metadata).
- **Atomic publish** — stream to `<name>.zip.partial`, validate, then
  `rename()` into place; partials are unlinked on any failure, so a reader
  never sees half-files.
- **Persistent-corruption quarantine** — after the retry budget is spent on a
  genuinely corrupt product, a `<name>.zip.quarantine` sidecar is written and
  the product is skipped until a cooloff elapses (or an operator deletes it).
- **Skip what we already have** — presence is decided by a
  [ducat](https://git.geo.tuwien.ac.at/rs/developments/ducat) catalog synced
  from disk; the catalog is re-synced after each run so it always reflects
  reality.

## Install

```bash
uv sync            # local dev: resolves ducat from ../ducat (sibling checkout)
```

ducat is a private package on the **geo GitLab PyPI registry**, not PyPI.

- **Local dev** uses the sibling `../ducat` checkout (`[tool.uv.sources]`), so
  `uv sync` works offline — same pattern as ascat-zarr-nrt.
- **CI + the Docker image** pull ducat from the registry instead. Configure the
  index once with `ci/add-pypi-indices.sh <token>` (writes
  `~/.config/uv/uv.toml` + `~/.netrc`), then `uv sync --no-sources` resolves
  ducat by name. Set `PYPI_GROUP_ID` (the GitLab group id hosting ducat) and,
  if the CI job token can't read it cross-project, a `PYPI_TOKEN` group access
  token. See `.gitlab-ci.yml` and `Dockerfile`.

To install from the registry outside CI:

```bash
export PYPI_GROUP_ID=<group-id>
ci/add-pypi-indices.sh <your-gitlab-token>
uv pip install --no-sources .        # ducat comes from the registry
```

## CLI

```bash
# Download the last day, skipping anything the catalog already has:
eumdac-store download --days 1 \
  --download-dir /data/swaths \
  --catalog-path /data/catalog/ascat_raw.duckdb

# Explicit window:
eumdac-store download --start 2026-01-01T00:00 --end 2026-01-02T00:00 ...

# List products without downloading:
eumdac-store list --days 1 ...

# Re-sync the catalog from disk (no EUMDAC calls):
eumdac-store sync ...

# Sync status + quarantine sidecar count:
eumdac-store status ...
```

Credentials come from `EUMDAC_KEY` / `EUMDAC_SECRET` in the environment or a
`.env` file. Config can also be supplied via a YAML file (`--config` or
`$EUMDAC_STORE_CONFIG`) and `EUMDAC_STORE_*` env vars; per-flag options win.

## Python API

```python
from eumdac_store import EumdacStore, StoreConfig

store = EumdacStore(StoreConfig(
    download_dir="/data/swaths",
    catalog_path="/data/catalog/ascat_raw.duckdb",
))
result = store.download(days=1)          # or start=, end=, specific_dates=
print(result)   # downloaded=… skipped_present=… skipped_quarantined=… failed=…
```

## Configuration

| Field | Default | Meaning |
|-------|---------|---------|
| `collection_id` | `EO:EUM:DAT:METOP:ASCSZF1B` | EUMDAC collection to search |
| `download_dir` | `data/swaths` | Where zips land |
| `catalog_path` | `data/catalog.duckdb` | ducat DuckDB catalog file |
| `filename_glob` / `filename_pattern` | ASCAT SZF | ducat product wiring; retarget for other collections |
| `max_workers` | 10 | Parallel downloads (hard-clamped to 10) |
| `max_retries` | 3 | Retry budget per file |
| `quarantine_cooloff_hours` | 2.0 | How long a quarantine sidecar suppresses refetch |

## Tests

```bash
uv run pytest      # no network — a fake EUMDAC DataStore backs every test
```
