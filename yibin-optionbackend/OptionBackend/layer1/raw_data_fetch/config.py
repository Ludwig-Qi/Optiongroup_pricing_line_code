from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class FetchConfig:
    """Stage 1 batch download configuration."""

    start: str = "2026-05-01"
    end: str = "2026-05-19"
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
