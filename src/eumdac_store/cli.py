"""``eumdac-store`` command-line entry point.

Subcommands:

- ``download`` — search a window, skip what the ducat catalog already has,
  download the rest (atomic + validated + retried), re-sync the catalog.
- ``list``     — search a window and print product names; no download.
- ``sync``     — re-sync the ducat catalog from disk (no EUMDAC calls).
- ``status``   — ducat sync status + a count of quarantine sidecars.

Config is resolved from (lowest → highest precedence): a YAML file
(``--config`` or ``$EUMDAC_STORE_CONFIG``), ``EUMDAC_STORE_*`` env vars, then
the per-flag overrides below. Credentials come from ``EUMDAC_KEY`` /
``EUMDAC_SECRET`` in the environment / ``.env``.
"""

from __future__ import annotations

import argparse
import datetime
import logging
import os
from pathlib import Path
from typing import Optional

from pydantic import ValidationError

from .config import StoreConfig


def _validation_error_message(e: ValidationError) -> str:
    missing = sorted({str(err["loc"][0]) for err in e.errors() if err["type"] == "missing"})
    if missing:
        hint = (
            "supply them via --config <file> (e.g. examples/ascat_szf.yaml), "
            "$EUMDAC_STORE_CONFIG, or EUMDAC_STORE_* env vars"
        )
        return f"missing required product field(s): {', '.join(missing)}; {hint}"
    return f"invalid configuration: {e}"


def _load_config(args: argparse.Namespace) -> StoreConfig:
    yaml_path = args.config or os.environ.get("EUMDAC_STORE_CONFIG")
    overrides = {
        "download_dir": Path(args.download_dir) if args.download_dir else None,
        "catalog_path": Path(args.catalog_path) if args.catalog_path else None,
    }
    try:
        return StoreConfig.from_yaml(Path(yaml_path) if yaml_path else None, **overrides)
    except ValidationError as e:
        raise SystemExit(f"config error: {_validation_error_message(e)}")


def _parse_iso(s: Optional[str]) -> Optional[datetime.datetime]:
    return datetime.datetime.fromisoformat(s) if s else None


def _window_kwargs(args: argparse.Namespace) -> dict:
    """Turn --days / --start / --end into search/download kwargs."""
    if args.start or args.end:
        if not (args.start and args.end):
            raise SystemExit("--start and --end must be given together")
        return {"start": _parse_iso(args.start), "end": _parse_iso(args.end)}
    return {"days": args.days}


def _cmd_download(args: argparse.Namespace) -> None:
    from .service import EumdacStore

    config = _load_config(args)
    store = EumdacStore(config)
    result = store.download(
        max_workers=args.workers,
        max_retries=args.max_retries,
        **_window_kwargs(args),
    )
    print(f"download: {result}")
    for p in result.downloaded:
        print(f"  + {p.name}")
    if result.failed:
        for name in result.failed:
            print(f"  ! FAILED {name}")
        raise SystemExit(3)


def _cmd_list(args: argparse.Namespace) -> None:
    from .service import EumdacStore

    config = _load_config(args)
    store = EumdacStore(config)
    products = store.list_products(**_window_kwargs(args))
    for product in products:
        print(store.fetcher.product_filename(product))
    print(f"# {len(products)} product(s)")


def _cmd_sync(args: argparse.Namespace) -> None:
    from . import catalog

    config = _load_config(args)
    rows = catalog.sync(config)
    print(f"synced {config.product_name}: {rows} rows -> {config.catalog_path}")


def _cmd_status(args: argparse.Namespace) -> None:
    from ducat.catalog import open_catalog, sync_status

    config = _load_config(args)
    con = open_catalog(str(config.catalog_path))
    try:
        rows = sync_status(con)
    finally:
        con.close()
    if not rows:
        print("no products have been synced against this catalog")
    else:
        for product, synced_at, row_count in rows:
            print(f"{product}: {row_count} rows, last synced {synced_at}")

    # Quarantine sidecar count is a useful operator signal.
    n_quarantine = len(list(config.download_dir.glob("*.quarantine")))
    if n_quarantine:
        print(f"quarantine sidecars: {n_quarantine} in {config.download_dir}")


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--config", help="Path to a YAML config file (or $EUMDAC_STORE_CONFIG)")
    p.add_argument("--download-dir", help="Where zips live (overrides config)")
    p.add_argument("--catalog-path", help="ducat DuckDB file (overrides config)")


def _add_window(p: argparse.ArgumentParser) -> None:
    p.add_argument("--days", type=int, default=1, help="Window size in days ending now (default 1)")
    p.add_argument("--start", help="ISO datetime window start (use with --end)")
    p.add_argument("--end", help="ISO datetime window end (use with --start)")


def main(argv: Optional[list[str]] = None) -> None:
    logging.basicConfig(
        level=os.environ.get("EUMDAC_STORE_LOGLEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    parser = argparse.ArgumentParser(
        prog="eumdac-store",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_dl = sub.add_parser("download", help="Download a window, skipping what we already have")
    _add_common(p_dl)
    _add_window(p_dl)
    p_dl.add_argument("--workers", type=int, default=None, help="Parallel downloads (clamped to 10)")
    p_dl.add_argument("--max-retries", type=int, default=None, help="Retry budget per file")
    p_dl.set_defaults(func=_cmd_download)

    p_ls = sub.add_parser("list", help="List product names for a window (no download)")
    _add_common(p_ls)
    _add_window(p_ls)
    p_ls.set_defaults(func=_cmd_list)

    p_sync = sub.add_parser("sync", help="Re-sync the ducat catalog from disk")
    _add_common(p_sync)
    p_sync.set_defaults(func=_cmd_sync)

    p_status = sub.add_parser("status", help="Catalog sync status + quarantine count")
    _add_common(p_status)
    p_status.set_defaults(func=_cmd_status)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
