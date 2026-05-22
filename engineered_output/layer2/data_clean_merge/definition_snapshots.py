from __future__ import annotations

import logging
from pathlib import Path
from typing import Sequence

import pandas as pd
from tqdm import tqdm

from OptionBackend.pipeline.memory_utils import read_parquet_subset, release_memory

logger = logging.getLogger(__name__)

DEFINITION_FIELDS = [
    "instrument_id",
    "raw_symbol",
    "symbol",
    "instrument_class",
    "exchange",
    "asset",
    "security_type",
    "currency",
    "settl_currency",
    "underlying",
    "underlying_id",
    "expiration",
    "strike_price",
    "strike_price_currency",
    "contract_multiplier",
    "min_price_increment",
    "unit_of_measure",
    "cfi",
    "md_security_trading_status",
]


def available_columns(frame: pd.DataFrame, columns: list[str]) -> list[str]:
    return [column for column in columns if column in frame.columns]


# ---------------------------------------------------------------------------
# Original batch builder (kept for backward compatibility)
# ---------------------------------------------------------------------------


class DefinitionSnapshotBuilder:
    """Build cumulative definition long table and per-date latest snapshots."""

    def __init__(self, *, cleaned_root: Path, definition_root: Path):
        self.cleaned_root = Path(cleaned_root)
        self.definition_root = Path(definition_root)
        self.definition_root.mkdir(parents=True, exist_ok=True)

    def collect_definition_long_table(self, leaf_name: str) -> pd.DataFrame:
        definition_dir = self.cleaned_root / leaf_name / "definition"
        frames: list[pd.DataFrame] = []

        for path in sorted(definition_dir.glob("*.parquet")):
            frame = read_parquet_subset(path, columns=DEFINITION_FIELDS)
            keep_columns = available_columns(frame, DEFINITION_FIELDS)
            if "instrument_id" not in keep_columns:
                release_memory()
                continue

            definition = frame.loc[:, keep_columns].copy()
            definition["definition_date"] = pd.Timestamp(path.stem)
            definition["definition_file"] = path.name
            frames.append(definition)
            release_memory()

        if not frames:
            return pd.DataFrame(columns=DEFINITION_FIELDS + ["definition_date", "definition_file"])

        long_table = pd.concat(frames, ignore_index=True, sort=False)
        del frames
        release_memory()
        long_table["instrument_id"] = pd.to_numeric(long_table["instrument_id"], errors="coerce").astype(
            "Int64"
        )
        long_table = (
            long_table.dropna(subset=["instrument_id"])
            .sort_values(["definition_date", "instrument_id"])
            .reset_index(drop=True)
        )
        long_table.to_parquet(self.definition_root / f"{leaf_name}_definition_long.parquet", index=False)
        return long_table

    def build_definition_snapshots(
        self,
        long_table: pd.DataFrame,
        market_dates: Sequence[str],
        *,
        leaf_name: str,
    ) -> tuple[dict[str, pd.DataFrame], pd.DataFrame]:
        if long_table.empty:
            empty_summary = pd.DataFrame(
                [
                    {
                        "leaf_name": leaf_name,
                        "long_rows": 0,
                        "unique_instrument_ids": 0,
                        "snapshot_dates_built": 0,
                        "latest_snapshot_rows": 0,
                    }
                ]
            )
            return {date_text: pd.DataFrame() for date_text in market_dates}, empty_summary

        updates_by_date: dict[pd.Timestamp, pd.DataFrame] = {}
        for definition_date, frame in long_table.groupby("definition_date", sort=True):
            updates_by_date[pd.Timestamp(definition_date)] = (
                frame.drop_duplicates(subset=["instrument_id"], keep="last").set_index("instrument_id")
            )

        update_dates = sorted(updates_by_date)
        current_snapshot = pd.DataFrame()
        snapshots: dict[str, pd.DataFrame] = {}
        update_ptr = 0
        built_snapshot_dates = 0

        progress = tqdm(market_dates, desc=f"{leaf_name} definition snapshots", unit="date")
        for date_text in progress:
            market_date = pd.Timestamp(date_text)
            while update_ptr < len(update_dates) and update_dates[update_ptr] <= market_date:
                updates = updates_by_date[update_dates[update_ptr]]
                if current_snapshot.empty:
                    current_snapshot = updates.copy()
                else:
                    current_snapshot = current_snapshot[~current_snapshot.index.isin(updates.index)]
                    current_snapshot = pd.concat([current_snapshot, updates], axis=0)
                update_ptr += 1

            if current_snapshot.empty:
                snapshots[date_text] = pd.DataFrame()
            else:
                snapshot_frame = current_snapshot.reset_index().sort_values("instrument_id").reset_index(
                    drop=True
                )
                snapshots[date_text] = snapshot_frame
                built_snapshot_dates += 1
                progress.set_postfix(
                    rows=len(snapshot_frame),
                    instruments=snapshot_frame["instrument_id"].nunique(),
                    refresh=False,
                )

        latest_non_empty_snapshot = next(
            (snapshots[date_text] for date_text in reversed(market_dates) if not snapshots[date_text].empty),
            pd.DataFrame(),
        )
        if not latest_non_empty_snapshot.empty:
            latest_non_empty_snapshot.to_parquet(
                self.definition_root / f"{leaf_name}_definition_latest.parquet",
                index=False,
            )

        summary = pd.DataFrame(
            [
                {
                    "leaf_name": leaf_name,
                    "long_rows": int(len(long_table)),
                    "unique_instrument_ids": int(long_table["instrument_id"].nunique()),
                    "snapshot_dates_built": int(built_snapshot_dates),
                    "latest_snapshot_rows": int(len(latest_non_empty_snapshot)),
                }
            ]
        )
        return snapshots, summary


# ---------------------------------------------------------------------------
# Incremental (rolling) snapshot builder — O(1 x snapshot_size) memory
# ---------------------------------------------------------------------------


class IncrementalDefinitionSnapshots:
    """Rolling definition snapshot builder that keeps only the latest state.

    Instead of materializing snapshots for every market date up-front
    (O(N_dates * snapshot_size)), this class maintains a single running
    snapshot and advances it on demand.  Memory cost is O(snapshot_size).
    """

    def __init__(self, cleaned_root: Path, leaf_name: str):
        self._definition_dir = Path(cleaned_root) / leaf_name / "definition"
        self._leaf_name = leaf_name

        self._definition_files: list[tuple[pd.Timestamp, Path]] = []
        if self._definition_dir.exists():
            for p in sorted(self._definition_dir.glob("*.parquet")):
                try:
                    ts = pd.Timestamp(p.stem)
                except Exception:
                    continue
                self._definition_files.append((ts, p))

        self._file_ptr = 0
        self._current_snapshot: pd.DataFrame = pd.DataFrame()
        self._snapshot_rows = 0

    # -- public API --

    def get_snapshot_for_date(self, target_date: str) -> pd.DataFrame:
        """Return the cumulative definition snapshot as of *target_date*.

        Files with ``definition_date <= target_date`` that have not been
        consumed yet are merged into the running snapshot.  The returned
        DataFrame is a *copy* so the caller may mutate it freely.
        """
        target_ts = pd.Timestamp(target_date)

        while self._file_ptr < len(self._definition_files):
            file_ts, file_path = self._definition_files[self._file_ptr]
            if file_ts > target_ts:
                break

            updates = read_parquet_subset(file_path, columns=DEFINITION_FIELDS)
            keep = available_columns(updates, DEFINITION_FIELDS)
            if "instrument_id" not in keep:
                self._file_ptr += 1
                release_memory()
                continue

            updates = updates.loc[:, keep].copy()
            updates["instrument_id"] = pd.to_numeric(
                updates["instrument_id"], errors="coerce"
            ).astype("Int64")
            updates = (
                updates.dropna(subset=["instrument_id"])
                .drop_duplicates(subset=["instrument_id"], keep="last")
                .set_index("instrument_id")
            )

            if self._current_snapshot.empty:
                self._current_snapshot = updates
            else:
                self._current_snapshot = self._current_snapshot[
                    ~self._current_snapshot.index.isin(updates.index)
                ]
                self._current_snapshot = pd.concat(
                    [self._current_snapshot, updates], axis=0
                )

            self._file_ptr += 1
            release_memory()

        if self._current_snapshot.empty:
            return pd.DataFrame()

        result = (
            self._current_snapshot.reset_index()
            .sort_values("instrument_id")
            .reset_index(drop=True)
        )
        self._snapshot_rows = len(result)
        return result

    @property
    def current_snapshot_rows(self) -> int:
        return self._snapshot_rows

    @property
    def leaf_name(self) -> str:
        return self._leaf_name

    @property
    def total_files(self) -> int:
        return len(self._definition_files)

    @property
    def consumed_files(self) -> int:
        return self._file_ptr
