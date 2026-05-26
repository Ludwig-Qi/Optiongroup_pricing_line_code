from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path


def _default_start() -> str:
    """Default to 6 months before today for history backfill."""
    today = date.today()
    six_months_ago = today - timedelta(days=180)
    return six_months_ago.strftime("%Y-%m-%d")


def _default_end() -> str:
    """Default to today."""
    return date.today().strftime("%Y-%m-%d")


@dataclass
class FetchConfig:
    """Stage 1 batch download configuration."""

    start: str = field(default_factory=_default_start)
    end: str = field(default_factory=_default_end)
    market_data_schema: str = "tbbo"
    api_key: str | None = field(
        default_factory=lambda: os.environ.get("DATABENTO_API_KEY")
    )
    output_root: Path = field(
        default_factory=lambda: Path(
            os.environ.get(
                "OPTION_SOURCE_ROOT",
                "/srv/quant/research/options/data/tmp/databento",
            )
        )
    )
