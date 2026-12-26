"""Persist settled hypothetical returns, one JSON file per race day."""

from __future__ import annotations

from pathlib import Path

from .result_store import ResultStore


def default_returns_dir(store_path: str | Path) -> Path:
    return Path(store_path).resolve().parent / "returns"


def default_checkpoint_returns_dir(store_path: str | Path) -> Path:
    return default_returns_dir(store_path) / "checkpoints"


class ReturnStore(ResultStore):
    """Same dated-JSON layout as meeting results, under ``returns/``."""
