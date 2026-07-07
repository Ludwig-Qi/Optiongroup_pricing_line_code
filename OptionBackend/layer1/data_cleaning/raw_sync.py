from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import pandas as pd


@dataclass(frozen=True)
class SyncCandidate:
    relative_path: Path
    source_path: Path
    target_path: Path
    source_size: int
    target_size: int | None
    source_mtime_ns: int
    target_mtime_ns: int | None
    action: str


class IncrementalRawSync:
    def __init__(self, *, source_root: Path, target_root: Path, suffix: str = ".dbn.zst"):
        self.source_root = Path(source_root)
        self.target_root = Path(target_root)
        self.suffix = suffix

    def iter_source_files(self) -> list[Path]:
        if not self.source_root.exists():
            raise FileNotFoundError(self.source_root)
        return sorted(path for path in self.source_root.rglob(f"*{self.suffix}") if path.is_file())

    def compare(self) -> list[SyncCandidate]:
        candidates: list[SyncCandidate] = []
        for source_path in self.iter_source_files():
            relative_path = source_path.relative_to(self.source_root)
            target_path = self.target_root / relative_path

            source_stat = source_path.stat()
            if not target_path.exists():
                candidates.append(
                    SyncCandidate(
                        relative_path=relative_path,
                        source_path=source_path,
                        target_path=target_path,
                        source_size=source_stat.st_size,
                        target_size=None,
                        source_mtime_ns=source_stat.st_mtime_ns,
                        target_mtime_ns=None,
                        action="new",
                    )
                )
                continue

            target_stat = target_path.stat()
            same_size = source_stat.st_size == target_stat.st_size
            same_mtime = source_stat.st_mtime_ns == target_stat.st_mtime_ns
            if same_size and same_mtime:
                continue

            candidates.append(
                SyncCandidate(
                    relative_path=relative_path,
                    source_path=source_path,
                    target_path=target_path,
                    source_size=source_stat.st_size,
                    target_size=target_stat.st_size,
                    source_mtime_ns=source_stat.st_mtime_ns,
                    target_mtime_ns=target_stat.st_mtime_ns,
                    action="updated",
                )
            )

        return candidates

    def apply(self, candidates: Iterable[SyncCandidate]) -> pd.DataFrame:
        records: list[dict[str, object]] = []
        self.target_root.mkdir(parents=True, exist_ok=True)

        for candidate in candidates:
            candidate.target_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(candidate.source_path, candidate.target_path)
            records.append(
                {
                    "action": candidate.action,
                    "relative_path": str(candidate.relative_path),
                    "source_path": str(candidate.source_path),
                    "target_path": str(candidate.target_path),
                    "source_size": candidate.source_size,
                    "target_size_before": candidate.target_size,
                }
            )

        return pd.DataFrame(records)
