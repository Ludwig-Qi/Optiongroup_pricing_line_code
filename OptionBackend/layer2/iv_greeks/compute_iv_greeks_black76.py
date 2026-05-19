#!/usr/bin/env python3
from __future__ import annotations

import argparse
import logging
import math
from pathlib import Path
from typing import Iterable

import numba as nb
import numpy as np
import pandas as pd
from scipy.special import ndtr


DEFAULT_OPTIONS_DIR = Path("/srv/quant/shared_data/options/merged/gc_options")
DEFAULT_FUTURES_DIR = Path("/srv/quant/shared_data/options/merged/gc_futures")
DEFAULT_OUTPUT_DIR = Path("/srv/quant/research/options/results/shared/features/black76/gc_options")
DEFAULT_LOG_DIR = Path("/srv/quant/research/options/logs/iv_greeks")

SECONDS_PER_YEAR = 365.0 * 24.0 * 3600.0


@nb.njit(cache=True)
def _black76_price(F: float, K: float, T: float, r: float, sigma: float, is_call: bool) -> float:
    if T <= 0.0:
        intrinsic = max(F - K, 0.0) if is_call else max(K - F, 0.0)
        return math.exp(-r * T) * intrinsic
    if sigma <= 0.0:
        intrinsic = max(F - K, 0.0) if is_call else max(K - F, 0.0)
        return math.exp(-r * T) * intrinsic

    sqrt_t = math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * sigma * sigma * T) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    disc = math.exp(-r * T)

    if is_call:
        return disc * (F * 0.5 * (1.0 + math.erf(d1 / math.sqrt(2.0))) - K * 0.5 * (1.0 + math.erf(d2 / math.sqrt(2.0))))
    return disc * (K * 0.5 * (1.0 + math.erf(-d2 / math.sqrt(2.0))) - F * 0.5 * (1.0 + math.erf(-d1 / math.sqrt(2.0))))


@nb.njit(cache=True, parallel=True)
def _implied_vol_bisect_batch(
    option_mid: np.ndarray,
    fut_px: np.ndarray,
    strike: np.ndarray,
    t_years: np.ndarray,
    is_call: np.ndarray,
    r: float,
    max_iter: int,
    tol: float,
) -> np.ndarray:
    n = option_mid.shape[0]
    out = np.empty(n, dtype=np.float64)
    out[:] = np.nan

    low_vol = 1e-8
    high_vol = 5.0

    for i in nb.prange(n):
        m = option_mid[i]
        F = fut_px[i]
        K = strike[i]
        T = t_years[i]
        call_flag = bool(is_call[i])

        if not (m > 0.0 and F > 0.0 and K > 0.0 and T > 0.0):
            continue

        intrinsic = math.exp(-r * T) * (max(F - K, 0.0) if call_flag else max(K - F, 0.0))
        if m < intrinsic - 1e-10:
            continue

        p_low = _black76_price(F, K, T, r, low_vol, call_flag)
        p_high = _black76_price(F, K, T, r, high_vol, call_flag)
        if m < p_low - 1e-10 or m > p_high + 1e-10:
            continue

        lo = low_vol
        hi = high_vol
        for _ in range(max_iter):
            mid_v = 0.5 * (lo + hi)
            p_mid = _black76_price(F, K, T, r, mid_v, call_flag)
            if abs(p_mid - m) < tol:
                out[i] = mid_v
                break
            if p_mid < m:
                lo = mid_v
            else:
                hi = mid_v
        else:
            out[i] = 0.5 * (lo + hi)

    return out


def build_logger(log_dir: Path) -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("iv_greeks_black76")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    formatter = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
    file_handler = logging.FileHandler(log_dir / "compute_iv_greeks_black76.log")
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.addHandler(stream_handler)
    return logger


def select_gc_options(df: pd.DataFrame) -> pd.DataFrame:
    cls = df["instrument_class"].fillna("").astype(str).str.upper()
    is_option = cls.isin(["C", "P"])

    asset = df["asset"].fillna("").astype(str).str.upper()
    fut_asset = df["fut_asset"].fillna("").astype(str).str.upper() if "fut_asset" in df.columns else ""
    raw_symbol = df["raw_symbol"].fillna("").astype(str).str.upper()
    underlying = df["underlying"].fillna("").astype(str).str.upper()
    fut_symbol = df["fut_symbol"].fillna("").astype(str).str.upper() if "fut_symbol" in df.columns else ""

    is_gc = (
        asset.str.startswith("OG")
        | raw_symbol.str.startswith("OG")
        | underlying.str.startswith("GC")
        | fut_symbol.str.startswith("GC")
    )
    if isinstance(fut_asset, pd.Series):
        is_gc = is_gc | fut_asset.eq("GC")

    return df[is_option & is_gc].copy()


def compute_futures_px(fut: pd.DataFrame) -> pd.DataFrame:
    fut = fut.copy()
    fut["fut_mid_fallback"] = fut["mid_px"]
    if "close" in fut.columns:
        fut["fut_mid_fallback"] = fut["fut_mid_fallback"].fillna(fut["close"])
    if "last_trade_price" in fut.columns:
        fut["fut_mid_fallback"] = fut["fut_mid_fallback"].fillna(fut["last_trade_price"])
    if "bid_px" in fut.columns and "ask_px" in fut.columns:
        fut["fut_mid_fallback"] = fut["fut_mid_fallback"].fillna((fut["bid_px"] + fut["ask_px"]) / 2.0)

    return fut[["datetime", "instrument_id", "fut_mid_fallback"]]


def compute_option_mid(df: pd.DataFrame) -> pd.Series:
    mid = df["mid_px"].copy()
    if "bid_px" in df.columns and "ask_px" in df.columns:
        mid = mid.fillna((df["bid_px"] + df["ask_px"]) / 2.0)
    if "last_trade_price" in df.columns:
        mid = mid.fillna(df["last_trade_price"])
    return mid


def compute_greeks_vectorized(
    F: np.ndarray,
    K: np.ndarray,
    T: np.ndarray,
    iv: np.ndarray,
    is_call: np.ndarray,
    r: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    delta = np.full_like(iv, np.nan)
    gamma = np.full_like(iv, np.nan)
    vega = np.full_like(iv, np.nan)
    theta = np.full_like(iv, np.nan)

    valid = np.isfinite(iv) & (iv > 0.0) & (F > 0.0) & (K > 0.0) & (T > 0.0)
    if not np.any(valid):
        return delta, gamma, vega, theta

    Fv = F[valid]
    Kv = K[valid]
    Tv = T[valid]
    sv = iv[valid]
    cv = is_call[valid]

    sqrt_t = np.sqrt(Tv)
    disc = np.exp(-r * Tv)
    d1 = (np.log(Fv / Kv) + 0.5 * sv * sv * Tv) / (sv * sqrt_t)
    d2 = d1 - sv * sqrt_t
    pdf_d1 = np.exp(-0.5 * d1 * d1) / np.sqrt(2.0 * np.pi)

    delta_v = np.where(cv, disc * ndtr(d1), -disc * ndtr(-d1))
    gamma_v = disc * pdf_d1 / (Fv * sv * sqrt_t)
    vega_v = disc * Fv * pdf_d1 * sqrt_t / 100.0

    theta_call = -disc * Fv * pdf_d1 * sv / (2.0 * sqrt_t) + r * disc * (Fv * ndtr(d1) - Kv * ndtr(d2))
    theta_put = -disc * Fv * pdf_d1 * sv / (2.0 * sqrt_t) + r * disc * (Kv * ndtr(-d2) - Fv * ndtr(-d1))
    theta_v = np.where(cv, theta_call, theta_put) / 365.0

    delta[valid] = delta_v
    gamma[valid] = gamma_v
    vega[valid] = vega_v
    theta[valid] = theta_v
    return delta, gamma, vega, theta


def list_dates(option_dir: Path, requested_dates: Iterable[str] | None) -> list[str]:
    if requested_dates:
        return sorted(set(requested_dates))
    return sorted(p.stem for p in option_dir.glob("*.parquet"))


def process_one_date(
    date_str: str,
    options_dir: Path,
    futures_dir: Path,
    output_dir: Path,
    r: float,
    max_iter: int,
    tol: float,
    logger: logging.Logger,
) -> None:
    opt_path = options_dir / f"{date_str}.parquet"
    fut_path = futures_dir / f"{date_str}.parquet"
    out_path = output_dir / f"{date_str}.parquet"

    if not opt_path.exists():
        logger.warning("skip %s: options file missing: %s", date_str, opt_path)
        return
    if not fut_path.exists():
        logger.warning("skip %s: futures file missing: %s", date_str, fut_path)
        return

    logger.info("start date=%s", date_str)
    opt = pd.read_parquet(opt_path)
    fut = pd.read_parquet(fut_path)

    before_rows = len(opt)
    opt = select_gc_options(opt)
    after_rows = len(opt)
    if after_rows == 0:
        logger.warning("skip %s: no gc option rows after filter", date_str)
        return

    fut_px = compute_futures_px(fut)
    opt["underlying_join_id"] = opt["fut_instrument_id"].fillna(opt["underlying_id"])
    merged = opt.merge(
        fut_px,
        left_on=["datetime", "underlying_join_id"],
        right_on=["datetime", "instrument_id"],
        how="left",
        suffixes=("", "_fut"),
    )

    merged["option_mid_px_used"] = compute_option_mid(merged)
    t_seconds = (merged["expiration"] - merged["datetime"]).dt.total_seconds()
    merged["time_to_expiry_minutes"] = (t_seconds / 60.0).clip(lower=0.0)
    merged["time_to_expiry_years"] = (t_seconds / SECONDS_PER_YEAR).clip(lower=0.0)

    is_call = merged["instrument_class"].fillna("").astype(str).str.upper().eq("C").to_numpy(dtype=np.bool_)
    mid_arr = merged["option_mid_px_used"].to_numpy(dtype=np.float64)
    fut_arr = merged["fut_mid_fallback"].to_numpy(dtype=np.float64)
    strike_arr = merged["strike_price"].to_numpy(dtype=np.float64)
    t_arr = merged["time_to_expiry_years"].to_numpy(dtype=np.float64)

    iv = _implied_vol_bisect_batch(mid_arr, fut_arr, strike_arr, t_arr, is_call, r=r, max_iter=max_iter, tol=tol)
    delta, gamma, vega, theta = compute_greeks_vectorized(fut_arr, strike_arr, t_arr, iv, is_call, r=r)

    merged["iv_black76"] = iv
    merged["delta_black76"] = delta
    merged["gamma_black76"] = gamma
    merged["vega_black76"] = vega
    merged["theta_black76"] = theta
    merged["rf_rate_used"] = r
    merged["model_name"] = "black76"

    merged = merged.drop(columns=["instrument_id_fut", "underlying_join_id"], errors="ignore")
    output_dir.mkdir(parents=True, exist_ok=True)
    merged.to_parquet(out_path, index=False)

    iv_valid = int(np.isfinite(iv).sum())
    logger.info(
        "done date=%s input_rows=%d gc_rows=%d iv_valid=%d output=%s",
        date_str,
        before_rows,
        after_rows,
        iv_valid,
        out_path,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Compute GC option IV/Greeks with Black-76.")
    parser.add_argument("--options-dir", type=Path, default=DEFAULT_OPTIONS_DIR)
    parser.add_argument("--futures-dir", type=Path, default=DEFAULT_FUTURES_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--log-dir", type=Path, default=DEFAULT_LOG_DIR)
    parser.add_argument("--dates", nargs="*", default=None, help="YYYY-MM-DD list. Empty means all dates in options-dir.")
    parser.add_argument("--risk-free-rate", type=float, default=0.03)
    parser.add_argument("--max-iter", type=int, default=120)
    parser.add_argument("--tol", type=float, default=1e-8)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    logger = build_logger(args.log_dir)
    dates = list_dates(args.options_dir, args.dates)
    if not dates:
        logger.error("no date files found in %s", args.options_dir)
        raise SystemExit(1)

    logger.info("start batch dates=%d output_dir=%s", len(dates), args.output_dir)
    for date_str in dates:
        process_one_date(
            date_str=date_str,
            options_dir=args.options_dir,
            futures_dir=args.futures_dir,
            output_dir=args.output_dir,
            r=args.risk_free_rate,
            max_iter=args.max_iter,
            tol=args.tol,
            logger=logger,
        )
    logger.info("batch finished")


if __name__ == "__main__":
    main()
