# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 TU Wien
# SPDX-FileContributor: For a full list of authors, see the AUTHORS file.

from __future__ import annotations

import datetime
from pathlib import Path

import duckdb
import pytest

from eumdac_store import catalog
from eumdac_store.config import StoreConfig

EXAMPLES_DIR = Path(__file__).resolve().parents[1] / "examples"

SAMPLES = {
    "ascat_szf": (
        "ASCA_SZF_1B_M01_20260811093300Z_20260811111459Z_N_O_20260811102652Z.zip",
        {"sat": "M01"},
        ("2026-08-11 09:33:00", "2026-08-11 11:14:59"),
    ),
    "msg_hrsevir": (
        "MSG3-SEVI-MSG15-0100-NA-20260811095743.442000000Z-NA.zip",
        {"sat": "MSG3"},
        ("2026-08-11 09:57:43", None),
    ),
    "sentinel3_olci_l1b": (
        "S3A_OL_1_EFR____20260811T101042_20260811T101235_20260811T133722_0113_142_336_1260_MAR_O_NR_004.SEN3.zip",
        {"sat": "S3A"},
        ("2026-08-11 10:10:42", "2026-08-11 10:12:35"),
    ),
    "iasi_l1c": (
        "IASI_xxx_1C_M01_20260811093254Z_20260811111454Z_N_O_20260811102422Z.zip",
        {"sat": "M01"},
        ("2026-08-11 09:32:54", "2026-08-11 11:14:54"),
    ),
    "mtg_fci_l1c": (
        "W_XX-EUMETSAT-Darmstadt,IMG+SAT,MTI1+FCI-1C-RRAD-FDHSI-FD--x-x---x_C_EUMT_20260811095314_IDPFI_OPE_20260811095007_20260811095939_N__O_0060_0000.zip",
        {"sat": "1"},
        ("2026-08-11 09:50:07", "2026-08-11 09:59:39"),
    ),
    "metop_nto": (
        "S-O3M_GOME_O3-NO2-NO2Tropo-HCHO_L2_20260811135657_001_METOPC_40270_DLR_04.zip",
        {"sat": "METOPC"},
        ("2026-08-11 13:56:57", None),
    ),
}


def _example_configs() -> list[Path]:
    return sorted(EXAMPLES_DIR.glob("*.yaml"))


@pytest.mark.parametrize("yaml_path", _example_configs(), ids=lambda p: p.stem)
def test_example_products_sync(tmp_path: Path, yaml_path: Path) -> None:
    cfg = StoreConfig.from_yaml(yaml_path, download_root_dir=tmp_path)
    product = catalog.raw_product(cfg)

    filename, expected_groups, (expected_start, expected_end) = SAMPLES[yaml_path.stem]
    cfg.product_dir.mkdir(parents=True, exist_ok=True)
    (cfg.product_dir / filename).write_bytes(b"x")

    con = duckdb.connect()
    product.extractor.build_relation(con, str(cfg.product_dir), cfg.filename_glob)

    cols = [c[0] for c in con.execute("DESCRIBE items").fetchall()]
    assert cols == ["file", *expected_groups.keys(), "start_ts", "end_ts"], cols

    row = con.execute(
        f"SELECT {', '.join(expected_groups.keys())}, start_ts, end_ts FROM items"
    ).fetchone()
    assert row == (
        *expected_groups.values(),
        datetime.datetime.fromisoformat(expected_start),
        None if expected_end is None else datetime.datetime.fromisoformat(expected_end),
    ), row
