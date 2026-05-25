#!/usr/bin/env python3
"""Report Stage 1 readiness and how to enable production downloads."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from OptionBackend.layer1.raw_data_fetch.batch_downloader import DatabentoBatchDownloader
from OptionBackend.layer1.raw_data_fetch.config import FetchConfig

NOTEBOOK = (
    Path(__file__).resolve().parents[2]
    / "quant-server-option-main"
    / "OptionBackend"
    / "layer1"
    / "raw_data_fetch"
    / "datafetch_longterm_tbbo.ipynb"
)


def main() -> None:
    api_key = os.environ.get("DATABENTO_API_KEY")
    print("Stage 1 (raw_data_fetch) status")
    print(f"  DATABENTO_API_KEY: {'set' if api_key else 'NOT SET'}")
    print(f"  OPTION_SOURCE_ROOT: {FetchConfig().output_root}")
    print(f"  Reference notebook: {NOTEBOOK}")
    print(f"  Notebook exists: {NOTEBOOK.exists()}")

    try:
        DatabentoBatchDownloader(FetchConfig()).run()
    except NotImplementedError as exc:
        print(f"  CLI --stage 1: {exc}")
        if not api_key:
            print("\nTo enable downloads: export DATABENTO_API_KEY=... and run the notebook above.")
        else:
            print(
                "\nAPI key is set but Stage 1 is not migrated into batch_downloader.py yet. "
                "Run the notebook or port its logic into batch_downloader.py."
            )


if __name__ == "__main__":
    main()
