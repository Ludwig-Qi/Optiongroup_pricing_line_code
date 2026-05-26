from __future__ import annotations

import logging
from pathlib import Path
from typing import Sequence

import pandas as pd
from tqdm import tqdm

from OptionBackend.pipeline.instrument_config import FilterRules, InstrumentConfig, get_instrument_config
from OptionBackend.pipeline.memory_utils import downgrade_dtypes, read_parquet_subset, release_memory
from OptionBackend.pipeline.quality_checks import DataQualityChecker

logger = logging.getLogger(__name__)


def normalize_text_column(df: pd.DataFrame, column: str) -> pd.Series:
    if column not in df.columns:
        return pd.Series([""] * len(df), index=df.index, dtype="string")
    return df[column].fillna("").astype(str).str.upper()


def definition_mask(definition_df: pd.DataFrame, rules: FilterRules, leaf_name: str) -> pd.Series:
    if definition_df.empty:
        return pd.Series(dtype=bool)

    if rules.is_options_leaf(leaf_name):
        raw_symbol = normalize_text_column(definition_df, "raw_symbol")
        underlying = normalize_text_column(definition_df, "underlying")
        return raw_symbol.str.startswith(rules.option_raw_prefix) & underlying.str.startswith(
            rules.option_underlying_prefix
        )

    if rules.is_futures_leaf(leaf_name):
        asset = normalize_text_column(definition_df, "asset")
        raw_symbol = normalize_text_column(definition_df, "raw_symbol")
        symbol = normalize_text_column(definition_df, "symbol")
        underlying = normalize_text_column(definition_df, "underlying")
        mask = pd.Series(False, index=definition_df.index)
        if rules.future_asset:
            mask = mask | (asset == rules.future_asset.upper())
        for prefix in rules.future_symbol_prefixes:
            p = prefix.upper()
            mask = (
                mask
                | raw_symbol.str.startswith(p)
                | symbol.str.startswith(p)
                | underlying.str.startswith(p)
            )
        return mask

    raise ValueError(f"Unsupported leaf_name for filtering: {leaf_name}")


def filter_definition_frame(
    leaf_name: str,
    definition_df: pd.DataFrame,
    rules: FilterRules,
) -> pd.DataFrame:
    if definition_df.empty:
        return definition_df.copy()

    mask = definition_mask(definition_df, rules, leaf_name)
    filtered = definition_df.loc[mask].copy()
    if "instrument_id" in filtered.columns:
        filtered["instrument_id"] = pd.to_numeric(filtered["instrument_id"], errors="coerce").astype("Int64")
        filtered = filtered.dropna(subset=["instrument_id"]).drop_duplicates(
            subset=["instrument_id"], keep="last"
        )
    return filtered.reset_index(drop=True)


def filter_market_frame(frame: pd.DataFrame, instrument_ids: pd.Index) -> pd.DataFrame:
    if frame.empty or "instrument_id" not in frame.columns or len(instrument_ids) == 0:
        return frame.iloc[0:0].copy()

    filtered = frame.copy()
    filtered["instrument_id"] = pd.to_numeric(filtered["instrument_id"], errors="coerce").astype("Int64")
    filtered = filtered.loc[filtered["instrument_id"].isin(instrument_ids)].copy()
    return filtered.reset_index(drop=True)


class GoldDefinitionFilter:
    """Filter decoded daily data to instrument-specific universe (e.g. COMEX gold)."""

    def __init__(
        self,
        *,
        decoded_daily_root: Path,
        cleaned_root: Path,
        instrument: InstrumentConfig | str,
        leaf_names: Sequence[str] | None = None,
    ):
        self.decoded_daily_root = Path(decoded_daily_root)
        self.cleaned_root = Path(cleaned_root)
        if isinstance(instrument, str):
            instrument = get_instrument_config(instrument)
        self.instrument = instrument
        self.leaf_names = tuple(leaf_names) if leaf_names is not None else instrument.leaf_names

    def _rules_for_leaf(self, leaf_name: str) -> FilterRules:
        if leaf_name not in self.instrument.filter_rules:
            raise KeyError(f"No filter rules for leaf {leaf_name!r} in instrument {self.instrument.code!r}")
        return self.instrument.filter_rules[leaf_name]

    def filter_definition_in_memory(
        self,
        leaf_name: str,
        definition_df: pd.DataFrame,
    ) -> tuple[pd.DataFrame, pd.Index]:
        """Return filtered definition and instrument id whitelist."""
        rules = self._rules_for_leaf(leaf_name)
        filtered = filter_definition_frame(leaf_name, definition_df, rules)
        selected_ids = pd.Index(filtered.get("instrument_id", pd.Series(dtype="Int64"))).dropna().unique()
        return filtered, selected_ids

    def _should_skip_date(self, leaf_name: str, date_text: str, source_definition_path: Path) -> bool:
        """Return True if all outputs for this date are up-to-date (mtime >= source)."""
        source_mtime = source_definition_path.stat().st_mtime

        target_def = self.cleaned_root / leaf_name / "definition" / f"{date_text}.parquet"
        if not target_def.exists() or target_def.stat().st_mtime < source_mtime:
            return False

        for schema_name in self.instrument.market_schemas_to_filter:
            source_schema = self.decoded_daily_root / leaf_name / schema_name / f"{date_text}.parquet"
            target_schema = self.cleaned_root / leaf_name / schema_name / f"{date_text}.parquet"
            if source_schema.exists():
                if not target_schema.exists() or target_schema.stat().st_mtime < source_schema.stat().st_mtime:
                    return False
            else:
                if not target_schema.exists():
                    return False

        return True

    def build_cleaned_data(
        self, *, target_dates: set[str] | None = None, overwrite: bool = False
    ) -> pd.DataFrame:
        build_rows: list[dict[str, object]] = []
        dtype_map = self.instrument.effective_dtype_map()

        for leaf_name in self.leaf_names:
            source_definition_dir = self.decoded_daily_root / leaf_name / "definition"
            target_definition_dir = self.cleaned_root / leaf_name / "definition"
            target_definition_dir.mkdir(parents=True, exist_ok=True)

            if not source_definition_dir.exists():
                logger.warning("missing definition dir: %s", source_definition_dir)
                continue

            definition_paths = sorted(source_definition_dir.glob("*.parquet"))
            if target_dates is not None:
                definition_paths = [p for p in definition_paths if p.stem in target_dates]

            rules = self._rules_for_leaf(leaf_name)
            progress = tqdm(definition_paths, desc=f"Filter {leaf_name} definitions", unit="file")

            for definition_path in progress:
                date_text = definition_path.stem

                if not overwrite and self._should_skip_date(leaf_name, date_text, definition_path):
                    progress.set_postfix(status="skip", refresh=False)
                    continue

                definition_df = read_parquet_subset(
                    definition_path, columns=list(self.instrument.definition_fields)
                )
                filtered_definition_df = filter_definition_frame(leaf_name, definition_df, rules)
                del definition_df
                release_memory()

                filtered_definition_df = downgrade_dtypes(filtered_definition_df, dtype_map=dtype_map)
                filtered_definition_df.to_parquet(
                    target_definition_dir / definition_path.name, index=False
                )
                DataQualityChecker.log_issues(
                    filtered_definition_df,
                    "Stage2.GoldFilter",
                    f"{leaf_name}/definition/{date_text}",
                )

                selected_ids = pd.Index(
                    filtered_definition_df.get("instrument_id", pd.Series(dtype="Int64"))
                ).dropna().unique()

                schema_rows: dict[str, int] = {}
                for schema_name in self.instrument.market_schemas_to_filter:
                    source_schema_path = self.decoded_daily_root / leaf_name / schema_name / f"{date_text}.parquet"
                    target_schema_dir = self.cleaned_root / leaf_name / schema_name
                    target_schema_dir.mkdir(parents=True, exist_ok=True)

                    if source_schema_path.exists():
                        schema_df = read_parquet_subset(source_schema_path)
                        filtered_schema_df = filter_market_frame(schema_df, selected_ids)
                        del schema_df
                    else:
                        filtered_schema_df = pd.DataFrame()

                    filtered_schema_df = downgrade_dtypes(filtered_schema_df, dtype_map=dtype_map)
                    filtered_schema_df.to_parquet(target_schema_dir / f"{date_text}.parquet", index=False)
                    schema_rows[schema_name] = int(len(filtered_schema_df))
                    release_memory()

                build_rows.append(
                    {
                        "leaf_name": leaf_name,
                        "file_date": date_text,
                        "definition_rows": int(len(filtered_definition_df)),
                        "unique_instruments": int(len(selected_ids)),
                        "ohlcv_rows": schema_rows.get("ohlcv-1m", 0),
                        "tbbo_rows": schema_rows.get("tbbo", 0),
                    }
                )
                progress.set_postfix(
                    definitions=len(filtered_definition_df),
                    instruments=len(selected_ids),
                    refresh=False,
                )
                del filtered_definition_df
                release_memory()

            progress.close()

        return pd.DataFrame(build_rows)
