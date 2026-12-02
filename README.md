# eumdac-store

Keeps a directory or S3 bucket filled with an EUMDAC collection. `eumdac`
downloads what you ask for; eumdac-store is for running the same window again
and again (e.g. hourly):

- Skips what is already stored, using a [ducats](https://github.com/TUW-GEO/ducats) catalog of the store.
- Checks each file's size and zip structure (EUMDAC's MD5s are wrong) and retries bad ones.
- Quarantines a file that stays corrupt, so later runs don't keep fetching it.
- Never leaves partial files under their final name.
- Stays within EUMDAC's limit of 10 parallel connections.
- Reports gaps in the stored time series (`gaps`).

```bash
pip install eumdac-store
```

## Usage

```bash
eumdac-store download --config examples/ascat_szf.yaml --days 1 --download-root-dir /data/eumdac
eumdac-store download --config examples/ascat_szf.yaml --start 2026-01-01T00:00 --end 2026-01-02T00:00
eumdac-store list     --config examples/ascat_szf.yaml --days 1
eumdac-store sync     --config examples/ascat_szf.yaml
eumdac-store status   --config examples/ascat_szf.yaml
eumdac-store gaps     --config examples/ascat_szf.yaml --days 2   # exit 4 if any
```

```python
from eumdac_store import EumdacStore, StoreConfig

store = EumdacStore(StoreConfig.from_yaml("examples/ascat_szf.yaml", download_root_dir="/data/eumdac"))
store.download(days=1)
```

Credentials: `EUMDAC_KEY` and `EUMDAC_SECRET` (environment or `.env`), or
`~/.config/eumdac-store/credentials.json` with `consumer_key` and
`consumer_secret`.

## Configuration

See `examples/`. Every field can also be set as `EUMDAC_STORE_<FIELD>`.

| Field | Default | |
|---|---|---|
| `collection_id` | required | EUMDAC collection |
| `product_name` | required | subdirectory and catalog table |
| `filename_glob` | required | files the catalog lists |
| `filename_pattern` | required | regex with `(?P<start>…)`, optional `(?P<end>…)` and group columns |
| `filename_ts_format` | `%Y%m%d%H%M%S` | |
| `download_root_dir` | required | a directory or `s3://bucket/prefix` |
| `storage_options` | `{}` | fsspec options for a URL root, e.g. `endpoint_url` |
| `catalog_file` | `$XDG_CACHE_HOME/eumdac-store/<root>/catalog.duckdb` | |
| `max_workers` | 10 | at most 10 |
| `max_retries` | 3 | per file |
| `quarantine_cooloff_hours` | 2.0 | |
| `gap_group_cols` | the pattern's groups | for `gaps` |
| `gap_min_seconds`, `gap_max_seconds` | 0, 1 | allowed gap between consecutive files |
| `gap_bucket_seconds` | none | check that every bucket is covered instead (`gap_max_seconds` is the tolerance); for filenames with only a start time |

For S3, credentials come from the usual AWS environment variables or
`storage_options`. eumdac-store never deletes; use a bucket lifecycle rule
for retention.

## Development

```bash
uv sync
uv run pytest
```
