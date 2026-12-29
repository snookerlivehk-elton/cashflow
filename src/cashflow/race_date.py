"""Reliable race date of a meeting from its stored snapshots."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from .lifecycle import estimate_minutes_from_time_bar
from .models import OddsSnapshot, parse_fetched_at
from .parse import HKT

# Snapshots can start the day before a meeting, so only near-post frames date it.
_NEAR_POST_LIFECYCLES = {"LATE", "NEAR", "AT_POST", "SEALED", "CLOSED"}


def hkt_date(stamp: object) -> str | None:
    """HKT calendar day of an ISO timestamp or date string."""
    if stamp is None:
        return None
    text = str(stamp).strip()
    if not text:
        return None
    if len(text) == 10:
        try:
            return date.fromisoformat(text.replace("/", "-")).isoformat()
        except ValueError:
            return None
    ts = _hkt(text)
    return ts.date().isoformat() if ts is not None else None


def _hkt(stamp: str) -> datetime | None:
    try:
        ts = parse_fetched_at(stamp)
    except (AttributeError, TypeError, ValueError):
        return None
    return ts.replace(tzinfo=HKT) if ts.tzinfo is None else ts.astimezone(HKT)


def recorded_race_date(snap: OddsSnapshot) -> str | None:
    """Race date or post time the poller wrote onto this snapshot."""
    meta = snap.raw_meta or {}
    return hkt_date(meta.get("race_date")) or hkt_date(meta.get("post_time"))


def near_post_race_date(snap: OddsSnapshot) -> str | None:
    """Race date implied by a snapshot taken close to or after post."""
    minutes = estimate_minutes_from_time_bar(snap.time_bar)
    if minutes is None:
        status = snap.scene_status
        near = snap.lifecycle in _NEAR_POST_LIFECYCLES or (
            isinstance(status, int) and 1 <= status <= 6
        )
        if not near:
            return None
        minutes = 0.0
    ts = _hkt(snap.fetched_at)
    if ts is None:
        return None
    return (ts + timedelta(minutes=minutes)).date().isoformat()
