from __future__ import annotations

import logging
import sys


def setup_pipeline_logger(
    name: str = "OptionBackend",
    level: int = logging.INFO,
) -> logging.Logger:
    """Configure and return a logger for the pipeline.

    Safe to call multiple times — handlers are only added once.
    """
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    logger.setLevel(level)
    return logger
