from __future__ import annotations

import gc
import json
import logging
import re
import shutil
from collections import Counter, defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Any, Sequence

import databento as db
import pandas as pd
from tqdm import tqdm

from OptionBackend.pipeline.gold_filter import filter_market_frame
from OptionBackend.pipeline.memory_utils import downgrade_dtypes, release_memory
from OptionBackend.pipeline.quality_checks import DataQualityChecker

if TYPE_CHECKING:
    from OptionBackend.pipeline.gold_filter import GoldDefinitionFilter
    from OptionBackend.pipeline.instrument_config import InstrumentConfig
    from OptionBackend.pipeline.memory_monitor import MemoryMonitor
    from OptionBackend.layer1.data_cleaning.tbbo_aggregate import TbboMinuteAggregator

logger = logging.getLogger(__name__)


class DailyDecoder:
    DATE_PATTERN = re.compile(r"(\d{8})\.[^.]+\.dbn\.zst$")
    DBN_SUFFIX = ".dbn.zst"

    def __init__(
        self,
        *,
        raw_root: Path,
        daily_root: Path,
        memory_monitor: MemoryMonitor | None = None,
        instrument: InstrumentConfig | str | None = None,
    ):
        self.raw_root = Path(raw_root)
        self.daily_root = Path(daily_root)
        self.memory_monitor = memory_monitor
        if instrument is not None and isinstance(instrument, str):
            from OptionBackend.pipeline.instrument_config import get_instrument_config

            instrument = get_instrument_config(instrument)
        self.instrument = instrument
        self.direct_aggregate_tbbo = False
        self.keep_decoded_tbbo = True
        self.gold_filter: GoldDefinitionFilter | None = None
        self.tbbo_aggregator: TbboMinuteAggregator | None = None

    def _dtype_map(self) -> dict[str, str] | None:
        if self.instrument is None:
            return None
        return self.instrument.effective_dtype_map()

    def _track(self, phase: str, context: str):
        if self.memory_monitor is None:
            from contextlib import nullcontext

            return nullcontext()
        return self.memory_monitor.track("Stage2", phase, context=context)

    def clear_daily_root(self) -> None:
        if self.daily_root.exists():
            shutil.rmtree(self.daily_root)
        self.daily_root.mkdir(parents=True, exist_ok=True)

    def parse_dbn_path(self, dbn_path: Path, *, raw_root: Path | None = None) -> dict[str, str]:
        effective_raw_root = self.raw_root if raw_root is None else Path(raw_root)
        relative_path = dbn_path.relative_to(effective_raw_root)
        if len(relative_path.parts) < 5:
            raise ValueError(f"unexpected raw path structure: {dbn_path}")

        schema, dataset_dir, leaf_name, job_id = relative_path.parts[:4]
        filename = relative_path.name
        match = self.DATE_PATTERN.search(filename)
        if match is None:
            raise ValueError(f"could not parse date from filename: {filename}")

        file_date = pd.Timestamp(match.group(1)).strftime("%Y-%m-%d")
        return {
            "schema": schema,
            "dataset_dir": dataset_dir,
            "leaf_name": leaf_name,
            "job_id": job_id,
            "file_date": file_date,
            "filename": filename,
            "relative_path": str(relative_path),
        }

    def iter_dbn_files(
        self,
        *,
        schemas: Sequence[str] | None = None,
        leaf_names: Sequence[str] | None = None,
    ) -> list[Path]:
        schema_filter = {value.lower() for value in schemas} if schemas else None
        leaf_filter = {value.lower() for value in leaf_names} if leaf_names else None
        files: list[Path] = []
        for path in self.raw_root.rglob(f"*{self.DBN_SUFFIX}"):
            meta = self.parse_dbn_path(path)
            if schema_filter is not None and meta["schema"].lower() not in schema_filter:
                continue
            if leaf_filter is not None and meta["leaf_name"].lower() not in leaf_filter:
                continue
            files.append(path)
        return sorted(files)

    def build_daily_groups(
        self,
        *,
        schemas: Sequence[str] | None = None,
        leaf_names: Sequence[str] | None = None,
    ) -> dict[tuple[str, str, str], list[Path]]:
        groups: dict[tuple[str, str, str], list[Path]] = defaultdict(list)
        for path in self.iter_dbn_files(schemas=schemas, leaf_names=leaf_names):
            meta = self.parse_dbn_path(path)
            groups[(meta["leaf_name"], meta["schema"], meta["file_date"])] += [path]
        return dict(sorted(groups.items()))

    def summarize_group_counts(self, groups: dict[tuple[str, str, str], list[Path]]) -> pd.DataFrame:
        counter = Counter((leaf_name, schema) for leaf_name, schema, _ in groups.keys())
        rows = [
            {"leaf_name": leaf_name, "schema": schema, "group_count": group_count}
            for (leaf_name, schema), group_count in sorted(counter.items())
        ]
        return pd.DataFrame(rows)

    def daily_output_paths(self, *, leaf_name: str, schema: str, file_date: str) -> tuple[Path, Path]:
        output_dir = self.daily_root / leaf_name / schema
        parquet_path = output_dir / f"{file_date}.parquet"
        sources_path = output_dir / f"{file_date}.sources.json"
        return parquet_path, sources_path

    def should_decode_group(
        self,
        *,
        dbn_paths: Sequence[Path],
        overwrite: bool = False,
        force: bool = False,
    ) -> tuple[bool, dict[str, str], Path, Path]:
        first_meta = self.parse_dbn_path(dbn_paths[0])
        parquet_path, sources_path = self.daily_output_paths(
            leaf_name=first_meta["leaf_name"],
            schema=first_meta["schema"],
            file_date=first_meta["file_date"],
        )

        if overwrite or force:
            return True, first_meta, parquet_path, sources_path

        if not parquet_path.exists() or not sources_path.exists():
            return True, first_meta, parquet_path, sources_path

        return False, first_meta, parquet_path, sources_path

    def _prepare_df(self, df: pd.DataFrame, meta: dict[str, str]) -> pd.DataFrame:
        df["source_file"] = meta["filename"]
        df["source_job_id"] = meta["job_id"]
        df["source_schema"] = meta["schema"]
        df["leaf_name"] = meta["leaf_name"]
        df["file_date"] = meta["file_date"]
        sort_columns = [
            column
            for column in ["ts_event", "ts_recv", "instrument_id", "raw_symbol", "source_job_id"]
            if column in df.columns
        ]
        if sort_columns:
            df = df.sort_values(sort_columns, kind="stable").reset_index(drop=True)
        return downgrade_dtypes(df, dtype_map=self._dtype_map())

    def _write_decoded_parquet(self, df: pd.DataFrame, parquet_path: Path) -> int:
        parquet_path.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(parquet_path, index=False)
        return len(df)

    def _direct_aggregate_tbbo(
        self,
        df: pd.DataFrame,
        meta: dict[str, str],
    ) -> dict[str, Any]:
        if self.gold_filter is None or self.tbbo_aggregator is None:
            raise RuntimeError("direct_aggregate_tbbo requires gold_filter and tbbo_aggregator on DailyDecoder")
        if self.instrument is None:
            raise RuntimeError("direct_aggregate_tbbo requires instrument config on DailyDecoder")

        from OptionBackend.pipeline.memory_utils import read_parquet_subset

        leaf_name = meta["leaf_name"]
        file_date = meta["file_date"]
        definition_path = self.daily_root / leaf_name / "definition" / f"{file_date}.parquet"
        if definition_path.exists():
            definition_df = read_parquet_subset(
                definition_path, columns=list(self.instrument.definition_fields)
            )
        else:
            logger.warning(
                "direct_aggregate_tbbo: missing definition for %s/%s; output may be empty",
                leaf_name,
                file_date,
            )
            definition_df = pd.DataFrame()

        _, selected_ids = self.gold_filter.filter_definition_in_memory(leaf_name, definition_df)
        filtered_ticks = filter_market_frame(df, selected_ids)
        del df
        release_memory()

        minute_df = self.tbbo_aggregator.aggregate_to_minute(filtered_ticks)
        del filtered_ticks
        release_memory()

        output_path = self.tbbo_aggregator.build_output_path(leaf_name, file_date)
        minute_df = downgrade_dtypes(minute_df, dtype_map=self._dtype_map())
        minute_df.to_parquet(output_path, index=False)
        row_count = len(minute_df)
        DataQualityChecker.log_issues(minute_df, "Stage2.DirectTBBO", f"{leaf_name}/{file_date}")
        del minute_df
        release_memory()
        return {"tbbo_1m_rows": row_count, "output_path": str(output_path)}

    def decode_daily_group(
        self,
        dbn_paths: Sequence[Path],
        *,
        overwrite: bool = False,
        force: bool = False,
    ) -> dict[str, object]:
        should_decode, first_meta, parquet_path, sources_path = self.should_decode_group(
            dbn_paths=dbn_paths,
            overwrite=overwrite,
            force=force,
        )

        context = f"{first_meta['leaf_name']}/{first_meta['schema']}/{first_meta['file_date']}"
        use_direct = (
            self.direct_aggregate_tbbo
            and first_meta["schema"] == "tbbo"
            and self.gold_filter is not None
            and self.tbbo_aggregator is not None
            and len(dbn_paths) == 1
        )

        if not should_decode:
            return {
                "leaf_name": first_meta["leaf_name"],
                "schema": first_meta["schema"],
                "file_date": first_meta["file_date"],
                "source_file_count": len(dbn_paths),
                "decoded_path": str(parquet_path),
                "sources_path": str(sources_path),
                "row_count": None,
                "skipped": True,
                "reason": "unchanged",
            }

        source_files: list[dict[str, str]] = []
        direct_info: dict[str, Any] = {}

        with self._track("decode_group", context):
            if use_direct:
                meta = self.parse_dbn_path(dbn_paths[0])
                df = db.read_dbn(dbn_paths[0]).to_df().reset_index()
                df = self._prepare_df(df, meta)
                source_files.append(
                    {
                        "job_id": meta["job_id"],
                        "relative_path": meta["relative_path"],
                        "filename": meta["filename"],
                    }
                )
                if self.keep_decoded_tbbo:
                    row_count = self._write_decoded_parquet(df.copy(), parquet_path)
                    decoded_path = str(parquet_path)
                else:
                    row_count = len(df)
                    decoded_path = ""
                direct_info = self._direct_aggregate_tbbo(df, meta)
                del df
                release_memory()
            elif len(dbn_paths) == 1:
                row_count = self._decode_single(dbn_paths[0], parquet_path, source_files)
                decoded_path = str(parquet_path)
            else:
                row_count = self._decode_streaming(sorted(dbn_paths), parquet_path, source_files)
                decoded_path = str(parquet_path)

        sources_payload = {
            "leaf_name": first_meta["leaf_name"],
            "schema": first_meta["schema"],
            "file_date": first_meta["file_date"],
            "source_job_ids": sorted({item["job_id"] for item in source_files}),
            "source_file_count": len(source_files),
            "source_files": source_files,
            "direct_aggregate_tbbo": use_direct,
        }
        sources_path.parent.mkdir(parents=True, exist_ok=True)
        sources_path.write_text(json.dumps(sources_payload, ensure_ascii=False, indent=2), encoding="utf-8")

        result: dict[str, object] = {
            "leaf_name": first_meta["leaf_name"],
            "schema": first_meta["schema"],
            "file_date": first_meta["file_date"],
            "source_file_count": len(dbn_paths),
            "decoded_path": decoded_path,
            "sources_path": str(sources_path),
            "row_count": row_count,
            "skipped": False,
            "reason": "decoded",
        }
        result.update(direct_info)
        return result

    def _decode_single(
        self, dbn_path: Path, parquet_path: Path, source_files: list[dict[str, str]]
    ) -> int:
        meta = self.parse_dbn_path(dbn_path)
        df = db.read_dbn(dbn_path).to_df().reset_index()
        df = self._prepare_df(df, meta)
        source_files.append(
            {"job_id": meta["job_id"], "relative_path": meta["relative_path"], "filename": meta["filename"]}
        )
        row_count = self._write_decoded_parquet(df, parquet_path)
        DataQualityChecker.log_issues(df, "Stage2.Decode", f"{meta['leaf_name']}/{meta['schema']}/{meta['file_date']}")
        del df
        release_memory()
        return row_count

    def _decode_streaming(
        self, dbn_paths: Sequence[Path], parquet_path: Path, source_files: list[dict[str, str]]
    ) -> int:
        import pyarrow as pa
        import pyarrow.parquet as pq

        writer: pq.ParquetWriter | None = None
        row_count = 0
        dtype_map = self._dtype_map()

        try:
            for dbn_path in dbn_paths:
                meta = self.parse_dbn_path(dbn_path)
                df = db.read_dbn(dbn_path).to_df().reset_index()
                df = self._prepare_df(df, meta)
                source_files.append(
                    {
                        "job_id": meta["job_id"],
                        "relative_path": meta["relative_path"],
                        "filename": meta["filename"],
                    }
                )

                table = pa.Table.from_pandas(df, preserve_index=False)
                if writer is None:
                    writer = pq.ParquetWriter(str(parquet_path), table.schema)
                else:
                    table = table.cast(writer.schema)
                writer.write_table(table)

                row_count += len(df)
                del df, table
                gc.collect()
        finally:
            if writer is not None:
                writer.close()

        release_memory()
        return row_count

    def build_daily_decoded_tree(
        self,
        *,
        schemas: Sequence[str] | None = None,
        leaf_names: Sequence[str] | None = None,
        limit_groups: int | None = None,
        overwrite: bool = False,
        target_groups: set[tuple[str, str, str]] | None = None,
    ) -> pd.DataFrame:
        groups = self.build_daily_groups(schemas=schemas, leaf_names=leaf_names)
        items = list(groups.items())
        if target_groups is not None:
            items = [(group_key, paths) for group_key, paths in items if group_key in target_groups]
        if limit_groups is not None:
            items = items[:limit_groups]

        records: list[dict[str, object]] = []
        total = len(items)
        current_phase: tuple[str, str] | None = None
        progress = tqdm(items, total=total, desc="Decoding daily files", unit="group")
        for index, ((leaf_name, schema, file_date), dbn_paths) in enumerate(progress, start=1):
            phase = (leaf_name, schema)
            if phase != current_phase:
                current_phase = phase
                phase_total = sum(
                    1
                    for (group_leaf, group_schema, _), _ in items
                    if group_leaf == leaf_name and group_schema == schema
                )
                logger.info("starting leaf=%s schema=%s groups=%d", leaf_name, schema, phase_total)

            progress.set_postfix(
                leaf=leaf_name,
                schema=schema,
                date=file_date,
                source_files=len(dbn_paths),
                refresh=False,
            )

            record = self.decode_daily_group(
                dbn_paths,
                overwrite=overwrite,
                force=target_groups is not None,
            )
            record["index"] = index
            record["total"] = total
            records.append(record)

        progress.close()
        return pd.DataFrame(records)

    def preview_daily_decoded(
        self,
        *,
        leaf_name: str,
        schema: str,
        file_date: str | None = None,
        rows: int = 5,
    ) -> pd.DataFrame:
        base_dir = self.daily_root / leaf_name / schema
        parquet_files = sorted(base_dir.glob("*.parquet"))
        if not parquet_files:
            return pd.DataFrame()

        sample_path = parquet_files[0] if file_date is None else base_dir / f"{file_date}.parquet"
        if not sample_path.exists():
            raise FileNotFoundError(sample_path)

        logger.info("preview file: %s", sample_path)
        return pd.read_parquet(sample_path).head(rows)
