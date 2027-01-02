"""Version stamped on stored checkpoints and 模擬投注 records."""

from __future__ import annotations

from typing import Any, Mapping

LEGACY_SCORING_VERSION = 1
SCORING_VERSION = 5
LEGACY_SCORING_ZH = "舊版計分"


def record_scoring_version(record: Mapping[str, Any] | None) -> int:
    """Stored version; records written before versioning are version 1."""
    try:
        return int((record or {}).get("scoring_version") or LEGACY_SCORING_VERSION)
    except (TypeError, ValueError):
        return LEGACY_SCORING_VERSION


def is_current_version(record: Mapping[str, Any] | None) -> bool:
    return record_scoring_version(record) == SCORING_VERSION
