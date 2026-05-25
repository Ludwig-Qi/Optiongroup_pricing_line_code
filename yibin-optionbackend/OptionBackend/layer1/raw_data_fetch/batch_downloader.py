from __future__ import annotations

import logging

from .config import FetchConfig

logger = logging.getLogger(__name__)


class DatabentoBatchDownloader:
    """Stage 1 batch downloader.

    Full implementation lives in ``OptionBackend/layer1/raw_data_fetch/datafetch_longterm_tbbo.ipynb``.
    Extract that notebook into this module for production ``--stage 1`` runs.
    """

    def __init__(self, config: FetchConfig):
        self.config = config

    def run(self) -> None:
        raise NotImplementedError(
            "Stage 1 (raw_data_fetch) is not bundled in engineered_output. "
            "Set DATABENTO_API_KEY and migrate logic from datafetch_longterm_tbbo.ipynb, "
            "or run Stage 2/3 only via: python -m OptionBackend.run_pipeline --stage 2"
        )
