#!/usr/bin/env python3
"""Patch tbbo_aggregate.py: use `working` (has ts_minute) for side pivot, not `df`."""
from __future__ import annotations

from pathlib import Path

OLD = """        del grouped, working
        release_memory()

        side_counts = (
            df.assign(side=df["side"].astype(str))
            .pivot_table(
                index=["instrument_id", "ts_minute"],
                columns="side",
                values="price",
                aggfunc="size",
                fill_value=0,
            )
            .rename(
                columns={
                    "A": "sell_aggressor_count",
                    "B": "buy_aggressor_count",
                    "N": "unknown_aggressor_count",
                }
            )
            .reset_index()
        )

        summary = summary.merge(side_counts, on=["instrument_id", "ts_minute"], how="left")
        del side_counts
        release_memory()"""

NEW = """        if "side" in working.columns:
            side_counts = (
                working.assign(side=working["side"].astype(str))
                .pivot_table(
                    index=["instrument_id", "ts_minute"],
                    columns="side",
                    values="price",
                    aggfunc="size",
                    fill_value=0,
                )
                .rename(
                    columns={
                        "A": "sell_aggressor_count",
                        "B": "buy_aggressor_count",
                        "N": "unknown_aggressor_count",
                    }
                )
                .reset_index()
            )
            summary = summary.merge(side_counts, on=["instrument_id", "ts_minute"], how="left")
            del side_counts
        else:
            logger.warning("TBBO aggregate: missing 'side' column; aggressor counts set to 0")

        del grouped, working
        release_memory()"""


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    path = root / "OptionBackend" / "layer1" / "data_cleaning" / "tbbo_aggregate.py"
    text = path.read_text(encoding="utf-8")
    if "_side_aggressor_counts" in text and "df.assign(side=df" not in text:
        print(f"Already patched (v2): {path}")
        return
    if "working.assign(side=working" in text and "_side_aggressor_counts" not in text:
        print(f"Partial patch detected; upload full tbbo_aggregate.py via scp: {path}")
        raise SystemExit(1)
    if OLD not in text:
        raise SystemExit(
            f"Cannot auto-patch {path}: layout changed. Upload fixed tbbo_aggregate.py via scp."
        )
    path.write_text(text.replace(OLD, NEW), encoding="utf-8")
    print(f"Patched (legacy block): {path}")


if __name__ == "__main__":
    main()
