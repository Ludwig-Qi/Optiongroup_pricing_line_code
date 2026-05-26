from __future__ import annotations

import json
import logging
import os
import sys
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterator

logger = logging.getLogger(__name__)

_tracemalloc_enabled = False


def get_rss_mb() -> float:
    """Process RSS in megabytes."""
    try:
        import psutil

        return psutil.Process().memory_info().rss / 1024**2
    except ImportError:
        if sys.platform == "win32":
            try:
                import psutil  # type: ignore[no-redef]

                return psutil.Process().memory_info().rss / 1024**2
            except ImportError:
                return 0.0
        import resource

        usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if sys.platform == "darwin":
            return usage / 1024**2
        return usage / 1024


@dataclass
class MemorySnapshot:
    stage: str
    phase: str
    context: str
    rss_mb: float
    rss_delta_mb: float
    timestamp: str


class MemoryMonitor:
    """RSS sampling with optional JSONL persistence."""

    def __init__(self, log_dir: Path | None = None, *, enabled: bool = True):
        self._enabled = enabled
        self._log_dir = Path(log_dir) if log_dir is not None else self._default_log_dir()
        self._snapshots: list[MemorySnapshot] = []
        self._global_peak_rss = 0.0
        self._stage_peaks: dict[str, float] = {}
        if self._enabled:
            self._log_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _default_log_dir() -> Path:
        override = os.environ.get("OPTION_MEMORY_LOG_DIR")
        if override:
            return Path(override)
        merged = os.environ.get(
            "OPTION_MERGED_ROOT", "/srv/quant/shared_data/options/merged"
        )
        return Path(merged).parent / "logs" / "memory"

    def sample(self, stage: str, phase: str, context: str = "") -> MemorySnapshot | None:
        if not self._enabled:
            return None
        rss = get_rss_mb()
        self._global_peak_rss = max(self._global_peak_rss, rss)
        self._stage_peaks[stage] = max(self._stage_peaks.get(stage, 0.0), rss)
        snap = MemorySnapshot(
            stage=stage,
            phase=phase,
            context=context,
            rss_mb=rss,
            rss_delta_mb=0.0,
            timestamp=time.strftime("%Y-%m-%d %H:%M:%S"),
        )
        self._snapshots.append(snap)
        return snap

    @contextmanager
    def track(self, stage: str, phase: str, context: str = "") -> Iterator[None]:
        if not self._enabled:
            yield
            return
        rss_before = get_rss_mb()
        try:
            yield
        finally:
            rss_after = get_rss_mb()
            self._global_peak_rss = max(self._global_peak_rss, rss_after)
            self._stage_peaks[stage] = max(self._stage_peaks.get(stage, 0.0), rss_after)
            snap = MemorySnapshot(
                stage=stage,
                phase=phase,
                context=context,
                rss_mb=rss_after,
                rss_delta_mb=rss_after - rss_before,
                timestamp=time.strftime("%Y-%m-%d %H:%M:%S"),
            )
            self._snapshots.append(snap)
            logger.info(
                "内存 [%s.%s] context=%s RSS=%.1fMB delta=%+.1fMB",
                stage,
                phase,
                context,
                rss_after,
                snap.rss_delta_mb,
            )

    def check_budget(self, stage: str, budget_mb: int, *, fail: bool = False) -> bool:
        peak = self._stage_peaks.get(stage, get_rss_mb())
        if peak <= budget_mb:
            return True
        msg = f"内存预算超限 {stage}: peak={peak:.1f}MB budget={budget_mb}MB"
        if fail:
            raise RuntimeError(msg)
        logger.warning(msg)
        return False

    def flush_log(self, run_id: str) -> Path | None:
        if not self._enabled or not self._snapshots:
            return None
        path = self._log_dir / f"memory_{run_id}.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            for snapshot in self._snapshots:
                handle.write(json.dumps(asdict(snapshot), ensure_ascii=False) + "\n")
        return path

    def summary(self, top_n: int = 5) -> dict:
        top_deltas = sorted(self._snapshots, key=lambda s: s.rss_delta_mb, reverse=True)[:top_n]
        return {
            "global_peak_rss_mb": self._global_peak_rss,
            "stage_peaks_mb": dict(self._stage_peaks),
            "snapshot_count": len(self._snapshots),
            "top_deltas": [asdict(s) for s in top_deltas],
        }

    def log_report(self, run_id: str) -> None:
        summary = self.summary()
        logger.info("=== Memory Report [run_id=%s] ===", run_id)
        logger.info("Global RSS Peak: %.1f MB", summary["global_peak_rss_mb"])
        for stage, peak in summary["stage_peaks_mb"].items():
            logger.info("  %s: %.1f MB", stage, peak)
        for index, item in enumerate(summary["top_deltas"], start=1):
            logger.info(
                "  %d. %s.%s / %s  +%.1f MB",
                index,
                item["stage"],
                item["phase"],
                item["context"],
                item["rss_delta_mb"],
            )
        log_path = self.flush_log(run_id)
        if log_path:
            logger.info("Log: %s", log_path)


def enable_tracemalloc_debug() -> None:
    global _tracemalloc_enabled
    import tracemalloc

    if not _tracemalloc_enabled:
        tracemalloc.start()
        _tracemalloc_enabled = True
        logger.info("tracemalloc enabled (debug only)")


class NullMemoryMonitor(MemoryMonitor):
    """No-op monitor when memory logging is disabled."""

    def __init__(self) -> None:
        super().__init__(enabled=False)
