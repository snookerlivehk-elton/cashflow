from __future__ import annotations

import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def fixtures_dir() -> Path:
    return FIXTURES


@pytest.fixture
def load_fixture():
    def _load(name: str):
        return json.loads((FIXTURES / name).read_text(encoding="utf-8"))

    return _load


def seal_tail(snaps, *, lifecycle="SEALED"):
    """Append quiet frames so the series is confirmed 封盤 at its last frame."""
    from dataclasses import replace
    from datetime import timedelta

    from cashflow.models import parse_fetched_at

    rows = list(snaps)
    last = rows[-1]
    if not any((s.scene_status or 0) >= 5 or s.lifecycle in {"AT_POST", "SEALED"} for s in rows):
        last = replace(last, lifecycle="AT_POST", scene_status=5)
        rows[-1] = last
    start = parse_fetched_at(last.fetched_at)
    for sec in (45, 90):
        rows.append(
            replace(
                last,
                fetched_at=(start + timedelta(seconds=sec)).isoformat(),
                lifecycle=lifecycle,
                scene_status=5,
            )
        )
    return rows


@pytest.fixture(autouse=True)
def _no_live_race_pages(monkeypatch):
    monkeypatch.setattr("cashflow.hypothetical_returns.fetch_race_runners", lambda *a, **k: [])
