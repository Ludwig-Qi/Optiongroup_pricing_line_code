from __future__ import annotations

import json
import re
import shutil
from collections import Counter, defaultdict
from pathlib import Path
from typing import Sequence

import databento as db
import pandas as pd
from tqdm import tqdm


class DailyDecoder:
    DATE_PATTERN = re.compile(r"(\d{8})\.[^.]+\.dbn\.zst$")
    DBN_SUFFIX = ".dbn.zst"

    def __init__(self, *, raw_root: Path, daily_root: Path):
        self.raw_root = Path(raw_root)
        self.daily_root = Path(daily_root)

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
        parquet_path.parent.mkdir(parents=True, exist_ok=True)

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

        frames: list[pd.DataFrame] = []
        source_files: list[dict[str, str]] = []
        for dbn_path in sorted(dbn_paths):
            meta = self.parse_dbn_path(dbn_path)
            df = db.read_dbn(dbn_path).to_df().reset_index()
            df["source_file"] = meta["filename"]
            df["source_job_id"] = meta["job_id"]
            df["source_schema"] = meta["schema"]
            df["leaf_name"] = meta["leaf_name"]
            df["file_date"] = meta["file_date"]
            frames.append(df)
            source_files.append(
                {
                    "job_id": meta["job_id"],
                    "relative_path": meta["relative_path"],
                    "filename": meta["filename"],
                }
            )

        combined = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        sort_columns = [
            column
            for column in ["ts_event", "ts_recv", "instrument_id", "raw_symbol", "source_job_id"]
            if column in combined.columns
        ]
        if sort_columns:
            combined = combined.sort_values(sort_columns, kind="stable").reset_index(drop=True)

        combined.to_parquet(parquet_path, index=False)
        sources_payload = {
            "leaf_name": first_meta["leaf_name"],
            "schema": first_meta["schema"],
            "file_date": first_meta["file_date"],
            "source_job_ids": sorted({item["job_id"] for item in source_files}),
            "source_file_count": len(source_files),
            "source_files": source_files,
        }
        sources_path.write_text(json.dumps(sources_payload, ensure_ascii=False, indent=2), encoding="utf-8")

        return {
            "leaf_name": first_meta["leaf_name"],
            "schema": first_meta["schema"],
            "file_date": first_meta["file_date"],
            "source_file_count": len(dbn_paths),
            "decoded_path": str(parquet_path),
            "sources_path": str(sources_path),
            "row_count": len(combined),
            "skipped": False,
            "reason": "decoded",
        }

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
                print(f"starting leaf={leaf_name} schema={schema} groups={phase_total}")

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

        print("preview file:", sample_path)
        return pd.read_parquet(sample_path).head(rows)