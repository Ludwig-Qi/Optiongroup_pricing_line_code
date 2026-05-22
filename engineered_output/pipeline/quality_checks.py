from __future__ import annotations

import logging

import pandas as pd

logger = logging.getLogger(__name__)


class DataQualityChecker:
    """Lightweight quality-gate checks for daily pipeline outputs."""

    @staticmethod
    def check_daily_parquet(
        df: pd.DataFrame,
        stage: str,
        context: str,
    ) -> list[str]:
        """Return a list of quality-issue descriptions (empty = all good).

        Parameters
        ----------
        df : DataFrame to check.
        stage : e.g. ``"Stage2.Decode"`` — used as a prefix in messages.
        context : e.g. ``"gc_options/2026-05-01"`` — human-readable location.
        """
        issues: list[str] = []

        if df.empty:
            issues.append(f"[{stage}] {context}: output DataFrame is empty")
            return issues

        if "instrument_id" in df.columns:
            na_count = int(df["instrument_id"].isna().sum())
            if na_count > 0:
                issues.append(
                    f"[{stage}] {context}: instrument_id has {na_count} NaN values"
                )

        if "datetime" in df.columns:
            na_count = int(df["datetime"].isna().sum())
            if na_count > 0:
                issues.append(
                    f"[{stage}] {context}: datetime has {na_count} NaN values"
                )

        for col in ("open", "high", "low", "close"):
            if col in df.columns:
                neg_count = int((df[col].dropna() < 0).sum())
                if neg_count > 0:
                    issues.append(
                        f"[{stage}] {context}: {col} has {neg_count} negative values"
                    )

        return issues

    @classmethod
    def log_issues(
        cls,
        df: pd.DataFrame,
        stage: str,
        context: str,
    ) -> list[str]:
        """Run checks and log any issues as warnings."""
        issues = cls.check_daily_parquet(df, stage, context)
        for issue in issues:
            logger.warning(issue)
        return issues
