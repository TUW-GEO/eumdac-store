# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 TU Wien
# SPDX-FileContributor: For a full list of authors, see the AUTHORS file.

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
        "download_root_dir": args.download_root_dir or None,
    }
    try:
        return StoreConfig.from_yaml(Path(yaml_path) if yaml_path else None, **overrides)
    except ValidationError as e:
        raise SystemExit(f"config error: {_validation_error_message(e)}")


def _parse_iso(s: Optional[str]) -> Optional[datetime.datetime]:
    return datetime.datetime.fromisoformat(s) if s else None


def _window_kwargs(args: argparse.Namespace) -> dict:
    if args.start or args.end:
        kwargs = {}
        if args.start:
            kwargs["start"] = _parse_iso(args.start)
        if args.end:
            kwargs["end"] = _parse_iso(args.end)
        return kwargs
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
    print(f"synced {config.product_name}: {rows} rows from {config.product_dir} -> {config.catalog_path}")


def _cmd_status(args: argparse.Namespace) -> None:
    from ducats.catalog import open_catalog, sync_status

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

    n_quarantine = len(list(config.product_dir.glob("*.quarantine")))
    if n_quarantine:
        print(f"quarantine sidecars: {n_quarantine} in {config.product_dir}")


def _cmd_gaps(args: argparse.Namespace) -> None:
    from . import catalog

    config = _load_config(args)
    start = _parse_iso(args.start)
    end = _parse_iso(args.end)
    if start is None and end is None and args.days is not None:
        end = datetime.datetime.now(datetime.UTC)
        start = end - datetime.timedelta(days=args.days)
    breaks = catalog.gaps(config, start=start, end=end)
    window = f"{start.isoformat() if start else '-'} .. {end.isoformat() if end else '-'}"
    groups = ",".join(catalog.gap_group_cols(config)) or "-"
    print(f"gaps in {config.product_dir} by {groups}, window {window}: {len(breaks)}")
    for b in breaks:
        group = "/".join(str(v) for v in b.group) or "-"
        print(f"  {b.kind} {group} {b.end_ts:%Y-%m-%dT%H:%M:%S} -> {b.next_start_ts:%Y-%m-%dT%H:%M:%S} ({b.delta})")
    if breaks:
        raise SystemExit(4)


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--config", help="Path to a YAML config file (or $EUMDAC_STORE_CONFIG)")
    p.add_argument("--download-root-dir", help="EUMDAC downloads root: a directory, or s3://bucket/prefix with eumdac-store[s3]")


def _add_window(p: argparse.ArgumentParser) -> None:
    p.add_argument("--days", type=int, default=1, help="Window size in days ending now (default 1)")
    p.add_argument("--start", help="ISO datetime window start; open-ended (everything since) if --end omitted")
    p.add_argument("--end", help="ISO datetime window end; open-ended (everything up to) if --start omitted")


def main(argv: Optional[list[str]] = None) -> None:
    logging.basicConfig(
        level=os.environ.get("EUMDAC_STORE_LOGLEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    parser = argparse.ArgumentParser(prog="eumdac-store")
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

    p_sync = sub.add_parser("sync", help="Re-sync the ducats catalog from the store")
    _add_common(p_sync)
    p_sync.set_defaults(func=_cmd_sync)

    p_status = sub.add_parser("status", help="Catalog sync status + quarantine count")
    _add_common(p_status)
    p_status.set_defaults(func=_cmd_status)

    p_gaps = sub.add_parser(
        "gaps", help="Breaks in the stored files' time chain (exit 4 if any)"
    )
    _add_common(p_gaps)
    p_gaps.add_argument("--days", type=float, default=None, help="Window: the last N days (default: all)")
    p_gaps.add_argument("--start", help="ISO datetime: only gaps beginning at or after it")
    p_gaps.add_argument("--end", help="ISO datetime: only gaps beginning before it")
    p_gaps.set_defaults(func=_cmd_gaps)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
