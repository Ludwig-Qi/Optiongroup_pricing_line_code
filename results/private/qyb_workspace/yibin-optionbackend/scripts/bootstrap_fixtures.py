#!/usr/bin/env python3
"""
Bootstrap minimal GC pipeline fixtures (decoded daily parquets) for local/CI runs.

Use when Databento .dbn.zst files are unavailable. Stage 2 sync/decode are no-ops if
source has no DBN files; gold_filter → tbbo aggregate → align → stage 3 still run.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pandas as pd

FILE_DATE = "2026-05-01"
JOB_ID = "FIXTURE-JOB-001"
LEAVES = ("gc_futures", "gc_options")
FUT_INSTRUMENT_ID = 100
OPT_INSTRUMENT_ID = 200


def _paths() -> dict[str, Path]:
    base = Path(os.environ.get("OPTION_DATA_BASE", "/workspace/quant-data/options"))
    return {
        "decoded": Path(os.environ.get("OPTION_DECODED_ROOT", base / "decoded_data")),
        "source": Path(os.environ.get("OPTION_SOURCE_ROOT", base / "source/databento")),
    }


def _ts() -> pd.Timestamp:
    return pd.Timestamp(f"{FILE_DATE} 14:30:00", tz="UTC")


def _definition_rows(leaf: str) -> pd.DataFrame:
    ts = _ts()
    if leaf == "gc_futures":
        return pd.DataFrame(
            [
                {
                    "instrument_id": FUT_INSTRUMENT_ID,
                    "raw_symbol": "GCM6",
                    "symbol": "GCM6",
                    "instrument_class": "F",
                    "exchange": "XCME",
                    "asset": "GC",
                    "security_type": "FUT",
                    "currency": "USD",
                    "settl_currency": "USD",
                    "underlying": "GC",
                    "underlying_id": 0,
                    "expiration": ts + pd.Timedelta(days=90),
                    "strike_price": None,
                    "strike_price_currency": "",
                    "contract_multiplier": 100,
                    "min_price_increment": 0.1,
                    "unit_of_measure": "TRYOZ",
                    "cfi": "",
                    "md_security_trading_status": 255,
                    "ts_event": ts,
                    "publisher_id": 1,
                    "leaf_name": leaf,
                    "file_date": FILE_DATE,
                    "rtype": 19,
                    "source_file": "fixture.definition.dbn.zst",
                    "source_job_id": JOB_ID,
                    "source_schema": "definition",
                }
            ]
        )
    return pd.DataFrame(
        [
            {
                "instrument_id": OPT_INSTRUMENT_ID,
                "raw_symbol": "OGC6 C2000",
                "symbol": "OGC6 C2000",
                "instrument_class": "C",
                "exchange": "XCME",
                "asset": "OG",
                "security_type": "OOF",
                "currency": "USD",
                "settl_currency": "USD",
                "underlying": "GC",
                "underlying_id": FUT_INSTRUMENT_ID,
                "expiration": ts + pd.Timedelta(days=60),
                "strike_price": 2000.0,
                "strike_price_currency": "USD",
                "contract_multiplier": 100,
                "min_price_increment": 0.1,
                "unit_of_measure": "TRYOZ",
                "cfi": "",
                "md_security_trading_status": 255,
                "ts_event": ts,
                "publisher_id": 1,
                "leaf_name": leaf,
                "file_date": FILE_DATE,
                "rtype": 19,
                "source_file": "fixture.definition.dbn.zst",
                "source_job_id": JOB_ID,
                "source_schema": "definition",
            }
        ]
    )


def _ohlcv_rows(leaf: str, instrument_id: int) -> pd.DataFrame:
    ts = _ts()
    px = 2000.0
    return pd.DataFrame(
        [
            {
                "instrument_id": instrument_id,
                "ts_event": ts,
                "datetime": ts,
                "open": px,
                "high": px + 1,
                "low": px - 1,
                "close": px,
                "volume": 10,
                "symbol": "GCM6" if leaf == "gc_futures" else "OGC6 C2000",
                "publisher_id": 1,
                "leaf_name": leaf,
                "file_date": FILE_DATE,
                "rtype": 33,
                "source_file": "fixture.ohlcv-1m.dbn.zst",
                "source_job_id": JOB_ID,
                "source_schema": "ohlcv-1m",
            }
        ]
    )


def _tbbo_rows(leaf: str, instrument_id: int) -> pd.DataFrame:
    ts = _ts()
    px = 2000.0
    return pd.DataFrame(
        [
            {
                "instrument_id": instrument_id,
                "ts_event": ts,
                "ts_recv": ts,
                "ts_minute": ts.floor("min"),
                "datetime": ts,
                "price": px,
                "size": 1,
                "side": "A",
                "sequence": 1,
                "bid_px_00": px - 0.1,
                "ask_px_00": px + 0.1,
                "bid_sz_00": 5,
                "ask_sz_00": 5,
                "bid_ct_00": 1,
                "ask_ct_00": 1,
                "symbol": "GCM6" if leaf == "gc_futures" else "OGC6 C2000",
                "publisher_id": 1,
                "leaf_name": leaf,
                "file_date": FILE_DATE,
                "source_file": "fixture.tbbo.dbn.zst",
                "source_job_id": JOB_ID,
                "source_schema": "tbbo",
            }
        ]
    )


def _write_parquet(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=False)


def _write_sources(path: Path, leaf: str, schema: str) -> None:
    sources = {
        "leaf_name": leaf,
        "schema": schema,
        "file_date": FILE_DATE,
        "source_job_ids": [JOB_ID],
        "source_file_count": 1,
        "source_files": [
            {
                "job_id": JOB_ID,
                "relative_path": f"{schema}/glbx_mdp3/{leaf}/{JOB_ID}/fixture.{schema}.dbn.zst",
                "filename": f"fixture.{schema}.dbn.zst",
            }
        ],
        "direct_aggregate_tbbo": False,
    }
    path.write_text(json.dumps(sources, ensure_ascii=False, indent=2), encoding="utf-8")


def bootstrap() -> None:
    paths = _paths()
    daily = paths["decoded"] / "daily"
    paths["source"].mkdir(parents=True, exist_ok=True)

    for leaf in LEAVES:
        iid = FUT_INSTRUMENT_ID if leaf == "gc_futures" else OPT_INSTRUMENT_ID
        for schema, builder in (
            ("definition", lambda: _definition_rows(leaf)),
            ("ohlcv-1m", lambda: _ohlcv_rows(leaf, iid)),
            ("tbbo", lambda: _tbbo_rows(leaf, iid)),
        ):
            out_dir = daily / leaf / schema
            parquet_path = out_dir / f"{FILE_DATE}.parquet"
            sources_path = out_dir / f"{FILE_DATE}.sources.json"
            _write_parquet(builder(), parquet_path)
            _write_sources(sources_path, leaf, schema)
            print(f"wrote {parquet_path}")

    print(f"Fixture date={FILE_DATE} ready under {daily}")


if __name__ == "__main__":
    bootstrap()
