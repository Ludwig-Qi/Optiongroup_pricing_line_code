#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd


DEFAULT_INPUT_OPTIONS_DIR = Path("/srv/quant/shared_data/options/merged/gc_options")
DEFAULT_OUTPUT_DIR = Path("/srv/quant/research/options/results/shared/features/black76/gc_options")


REQUIRED_OUTPUT_COLUMNS = [
    "datetime",
    "instrument_id",
    "instrument_class",
    "strike_price",
    "fut_mid_fallback",
    "option_mid_px_used",
    "time_to_expiry_minutes",
    "time_to_expiry_years",
    "iv_black76",
    "delta_black76",
    "gamma_black76",
    "vega_black76",
    "theta_black76",
    "model_name",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Check IV/Greeks pipeline input-output correctness.")
    parser.add_argument("--input-options-dir", type=Path, default=DEFAULT_INPUT_OPTIONS_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--dates", nargs="*", default=None, help="Only check specific YYYY-MM-DD files.")
    parser.add_argument("--fail-on-warning", action="store_true", help="Treat warnings as failures.")
    return parser.parse_args()


def list_dates(input_dir: Path, output_dir: Path, requested: list[str] | None) -> list[str]:
    if requested:
        return sorted(set(requested))
    input_dates = {p.stem for p in input_dir.glob("*.parquet")}
    output_dates = {p.stem for p in output_dir.glob("*.parquet")}
    return sorted(input_dates & output_dates)


def check_one_date(date_str: str, input_dir: Path, output_dir: Path) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    in_path = input_dir / f"{date_str}.parquet"
    out_path = output_dir / f"{date_str}.parquet"
    if not in_path.exists():
        errors.append(f"[{date_str}] missing input file: {in_path}")
        return errors, warnings
    if not out_path.exists():
        errors.append(f"[{date_str}] missing output file: {out_path}")
        return errors, warnings

    in_df = pd.read_parquet(in_path, columns=["instrument_class"])
    out_df = pd.read_parquet(out_path)

    missing_cols = [c for c in REQUIRED_OUTPUT_COLUMNS if c not in out_df.columns]
    if missing_cols:
        errors.append(f"[{date_str}] missing output columns: {missing_cols}")
        return errors, warnings

    if len(out_df) == 0:
        errors.append(f"[{date_str}] output has zero rows")
        return errors, warnings

    input_option_rows = int(in_df["instrument_class"].fillna("").astype(str).str.upper().isin(["C", "P"]).sum())
    output_rows = len(out_df)
    if output_rows > input_option_rows:
        warnings.append(
            f"[{date_str}] output rows ({output_rows}) > input option rows ({input_option_rows}), check join duplication"
        )

    if (out_df["time_to_expiry_minutes"] < -1e-9).any() or (out_df["time_to_expiry_years"] < -1e-9).any():
        errors.append(f"[{date_str}] found negative time_to_expiry")

    iv = out_df["iv_black76"].to_numpy(dtype=np.float64)
    finite_iv = np.isfinite(iv)
    if finite_iv.any():
        if np.nanmin(iv[finite_iv]) <= 0.0:
            errors.append(f"[{date_str}] iv_black76 has non-positive finite values")
        if np.nanmax(iv[finite_iv]) > 5.0:
            warnings.append(f"[{date_str}] iv_black76 has unusually high values > 5.0")
    else:
        warnings.append(f"[{date_str}] no finite iv values generated")

    valid_mask = finite_iv & (out_df["time_to_expiry_years"].to_numpy(dtype=np.float64) > 0.0)
    if valid_mask.any():
        greek_valid_ratio = float(np.isfinite(out_df.loc[valid_mask, "delta_black76"]).mean())
        if greek_valid_ratio < 0.5:
            warnings.append(f"[{date_str}] low greek valid ratio among finite-IV rows: {greek_valid_ratio:.2%}")

    bad_model = out_df["model_name"].fillna("").ne("black76").sum()
    if bad_model > 0:
        warnings.append(f"[{date_str}] {bad_model} rows have unexpected model_name")

    return errors, warnings


def main() -> None:
    args = parse_args()
    if not args.input_options_dir.exists():
        raise SystemExit(f"ERROR: input dir not exists: {args.input_options_dir}")
    if not args.output_dir.exists():
        raise SystemExit(f"ERROR: output dir not exists: {args.output_dir}")

    dates = list_dates(args.input_options_dir, args.output_dir, args.dates)
    if not dates:
        raise SystemExit("ERROR: no dates found to check")

    all_errors: list[str] = []
    all_warnings: list[str] = []

    for d in dates:
        errors, warnings = check_one_date(d, args.input_options_dir, args.output_dir)
        all_errors.extend(errors)
        all_warnings.extend(warnings)

    print(f"checked_dates={len(dates)}")
    print(f"errors={len(all_errors)} warnings={len(all_warnings)}")
    for msg in all_errors:
        print(f"ERROR: {msg}")
    for msg in all_warnings:
        print(f"WARNING: {msg}")

    if all_errors:
        raise SystemExit(1)
    if args.fail_on_warning and all_warnings:
        raise SystemExit(2)
    print("CHECK PASSED")


if __name__ == "__main__":
    main()
