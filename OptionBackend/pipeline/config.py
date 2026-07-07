from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .instrument_config import InstrumentConfig, get_instrument_config


def _env_path(name: str, default: str) -> Path:
    return Path(os.environ.get(name, default))


@dataclass(frozen=True)
class PipelinePaths:
    """Central path configuration for the three-stage data pipeline."""

    instrument: str = "gc"
    source_root: Path = field(
        default_factory=lambda: _env_path(
            "OPTION_SOURCE_ROOT",
            "/srv/quant/research/options/data/tmp/databento",
        )
    )
    raw_root: Path = field(
        default_factory=lambda: _env_path(
            "OPTION_RAW_ROOT",
            "/srv/quant/shared_data/options/raw_data",
        )
    )
    decoded_root: Path = field(
        default_factory=lambda: _env_path(
            "OPTION_DECODED_ROOT",
            "/srv/quant/shared_data/options/decoded_data",
        )
    )
    cleaned_root: Path = field(
        default_factory=lambda: _env_path(
            "OPTION_CLEANED_ROOT",
            "/srv/quant/shared_data/options/cleaned_data",
        )
    )
    merged_root: Path = field(
        default_factory=lambda: _env_path(
            "OPTION_MERGED_ROOT",
            "/srv/quant/shared_data/options/merged",
        )
    )

    @property
    def instrument_config(self) -> InstrumentConfig:
        return get_instrument_config(self.instrument)

    @property
    def leaf_names(self) -> tuple[str, ...]:
        return self.instrument_config.leaf_names

    @property
    def daily_root(self) -> Path:
        return self.decoded_root / "daily"

    @property
    def definition_root(self) -> Path:
        return self.merged_root / "definitions"

    def ensure_dirs(self) -> None:
        for path in (
            self.source_root,
            self.raw_root,
            self.decoded_root,
            self.daily_root,
            self.cleaned_root,
            self.merged_root,
            self.definition_root,
        ):
            path.mkdir(parents=True, exist_ok=True)

    def validate(self) -> list[str]:
        """Check path validity and disk space, return a list of warnings."""
        warnings: list[str] = []

        for name, path in [
            ("source_root", self.source_root),
            ("raw_root", self.raw_root),
            ("decoded_root", self.decoded_root),
            ("cleaned_root", self.cleaned_root),
        ]:
            if not path.exists():
                warnings.append(f"{name} does not exist: {path}")

        for name, path in [
            ("merged_root", self.merged_root),
            ("cleaned_root", self.cleaned_root),
        ]:
            check_path = path if path.exists() else path.parent
            if check_path.exists():
                try:
                    usage = shutil.disk_usage(check_path)
                    free_gb = usage.free / (1024**3)
                    if free_gb < 10:
                        warnings.append(
                            f"{name} disk space low: {free_gb:.1f} GB free at {check_path}"
                        )
                except OSError:
                    pass

        return warnings
