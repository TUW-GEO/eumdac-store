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

ducat is a private package on the **geo GitLab PyPI registry** (group 117), not
public PyPI. `pyproject.toml` declares that registry as an `explicit` index and
pins ducat to it, so uv resolves ducat from there — the same way in local dev,
CI, and the Docker build. You only need to supply auth once:

```bash
ci/add-pypi-indices.sh <your-gitlab-token>   # writes ~/.netrc for the index host
uv sync                                       # resolves ducat from the registry
```

`<your-gitlab-token>` is any token with `read_package_registry` on ducat (a
personal access token locally; `$CI_JOB_TOKEN` or a group access token in CI).

- **CI + the Docker image** use the same flow. CI runs `ci/add-pypi-indices.sh`
  then `uv sync`; the image build passes `~/.netrc` in as a BuildKit secret so
  no token lands in a layer. See `.gitlab-ci.yml` and `Dockerfile`.
- Install with the uv **project** interface (`uv sync` / `uv run`), never
  `uv pip install .` — `uv pip` ignores the source pin and would grab the wrong
  public `ducat`.

## CLI

```bash
# Download the last day, skipping anything the catalog already has.
# Product wiring (collection, filename pattern, ...) is required and comes
# from a config file — the ASCAT SZF values ship in examples/ascat_szf.yaml:
eumdac-store download --config examples/ascat_szf.yaml --days 1 \
  --download-dir /data/swaths \
  --catalog-path /data/catalog/ascat_raw.duckdb

# Explicit window:
eumdac-store download --config examples/ascat_szf.yaml \
  --start 2026-01-01T00:00 --end 2026-01-02T00:00 ...

# List products without downloading:
eumdac-store list --config examples/ascat_szf.yaml --days 1 ...

# Re-sync the catalog from disk (no EUMDAC calls):
eumdac-store sync --config examples/ascat_szf.yaml ...

# Sync status + quarantine sidecar count:
eumdac-store status --config examples/ascat_szf.yaml ...
```

Credentials come from `EUMDAC_KEY` / `EUMDAC_SECRET` in the environment or a
`.env` file. Config can also be supplied via a YAML file (`--config` or
`$EUMDAC_STORE_CONFIG`) and `EUMDAC_STORE_*` env vars; per-flag options win.

## Python API

```python
from eumdac_store import EumdacStore, StoreConfig

store = EumdacStore(StoreConfig.from_yaml("examples/ascat_szf.yaml",
    download_dir="/data/swaths",
    catalog_path="/data/catalog/ascat_raw.duckdb",
))
result = store.download(days=1)          # or start=, end=, specific_dates=
print(result)   # downloaded=… skipped_present=… skipped_quarantined=… failed=…
```

Or pass the product fields directly — they are **required**, there are no
product defaults:

```python
store = EumdacStore(StoreConfig(
    collection_id="EO:EUM:DAT:METOP:ASCSZF1B",
    product_name="raw",
    filename_glob="*.zip",
    filename_pattern=r"ASCA_SZF_1B_(M\d{2})_(\d{14})Z_(\d{14})Z_.+\.zip$",
    sat_group=1, start_group=2, end_group=3,
    download_dir="/data/swaths",
    catalog_path="/data/catalog/ascat_raw.duckdb",
))
```

## Configuration

| Field | Required | Default | Meaning |
|-------|----------|---------|---------|
| `collection_id` | **yes** | — | EUMDAC collection to search |
| `product_name` | **yes** | — | ducat catalog table name for this product |
| `filename_glob` | **yes** | — | Which files in `download_dir` the catalog globs |
| `filename_pattern` | **yes** | — | Regex for ducat's `RegexExtractor` (sat/start/end groups) |
| `sat_group` / `start_group` / `end_group` | **yes** | — | 1-based regex group indices |
| `download_dir` | no | `data/swaths` | Where zips land |
| `catalog_path` | no | `data/catalog.duckdb` | ducat DuckDB catalog file |
| `max_workers` | no | 10 | Parallel downloads (hard-clamped to 10) |
| `max_retries` | no | 3 | Retry budget per file |
| `quarantine_cooloff_hours` | no | 2.0 | How long a quarantine sidecar suppresses refetch |

The ASCAT SZF values formerly baked in as defaults now live in
`examples/ascat_szf.yaml` — copy it for another product instead of inheriting
ASCAT's wiring. Any second product must supply its own config file (or
`EUMDAC_STORE_*` env vars); a missing field is a hard validation error.

## Tests

```bash
uv run pytest      # no network — a fake EUMDAC DataStore backs every test
```
