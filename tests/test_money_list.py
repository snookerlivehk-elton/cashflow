"""Combined money list."""

from __future__ import annotations

from conftest import seal_tail
from test_candidates import _series

from cashflow.anomalies import build_anomaly_boards
from cashflow.combo_store import ComboStore, default_combo_dir
from cashflow.money_list import build_money_list, combo_horse_shares, inflow_mark
from cashflow.store import JsonlSnapshotStore
from cashflow.web import money_list_payload


def test_marks_use_burst_threshold():
    assert inflow_mark(39_999, 40_000) is None
    assert inflow_mark(40_000, 40_000) == "burst"
    assert inflow_mark(160_000, 40_000) == "burst"
    assert inflow_mark(160_001, 40_000) == "large"
    assert inflow_mark(None, 40_000) is None


def test_combo_shares_sum_to_two():
    shares = combo_horse_shares({"1_2": 4.0, "1_3": 8.0, "2_3": 8.0, "3_4": 999})
    assert abs(sum(shares.values()) - 2.0) < 1e-9
    assert shares["1"] == 0.75 and "4" not in shares


def test_combo_999_still_excluded_from_reverse():
    from cashflow.combo_inflow import combo_horse_money

    odds = {"1_2": 4.0, "1_3": 8.0, "2_3": 8.0, "3_4": 999}
    money = combo_horse_money(odds, 1_000_000)
    assert "4" not in money
    assert abs(sum(money.values()) - 1_000_000) < 1e-6


def test_half_share_money_matches_combo_split():
    from cashflow.combo_inflow import combo_horse_money

    odds = {"1_2": 4.0, "1_3": 8.0, "2_3": 8.0, "3_4": 999}
    pool = 1_000_000.0
    shares = combo_horse_shares(odds)
    money = combo_horse_money(odds, pool)
    half = {horse: share / 2 * pool for horse, share in shares.items()}
    assert half == money
    assert abs(sum(half.values()) - pool) < 1e-6
    assert abs(sum(share * pool for share in shares.values()) - 2 * pool) < 1e-6


def test_list_matches_burst_bucket():
    snaps = seal_tail(_series())
    out = build_money_list(snaps)
    latest = build_anomaly_boards(snaps)["latest_interval"]
    assert out["sealed"] and out["sealed_zh"] == "封盤"
    assert out["window"]["t2"] == latest["t2"]
    assert out["threshold"] == latest["threshold"]
    assert len(out["rows"]) == 3 and not out["has_combos"]
    assert abs(sum(r["win"]["money"] for r in out["rows"]) - snaps[-1].pool_win) < 1e-3
    ranks = {row["horse"]: row["market_rank"] for row in out["rows"]}
    hottest = min(out["rows"], key=lambda row: (row["odds_win"], int(row["horse"])))
    assert ranks[hottest["horse"]] == 1
    assert all(row["qin"] is None and row["qpl"] is None for row in out["rows"])
    assert out["pools"]["QIN"] is None or out["pools"]["WIN"] is not None


def test_combo_share_and_change(tmp_path):
    snaps = _series()
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    store.extend(snaps)
    window = build_money_list(snaps)["window"]
    combos = ComboStore(default_combo_dir(store.path))
    for at, odds, pool in ((window["t1"], 4.0, 1_000_000), (window["t2"], 2.0, 6_000_000)):
        q = {"1_2": odds, "1_3": 4.0, "2_3": 4.0}
        combos.append({"fetched_at": at, "date_id": 571, "scene_num": 5,
                       "pool": {"QIN": pool, "QPL": pool}, "qin": q, "qpl": q})
    out = money_list_payload(store, scene=5, date_id=571)
    assert out["has_combos"]
    row = next(r for r in out["rows"] if r["horse"] == "1")
    assert row["qin"]["share"] == 0.75
    assert abs(row["qin"]["change"] - (0.75 - 2 / 3)) < 1e-9
    assert row["qpl"]["mark"] == "large"
    assert len(combos.load_recent(571, 5, window["t1"])) == 2
    assert len(combos.load_recent(571, 5, window["t2"])) == 1


def test_recent_combos_cross_read_chunks(tmp_path):
    combos = ComboStore(tmp_path)
    pad = {f"1_{i}": 10.0 for i in range(2, 400)}
    for i in range(150):
        combos.append({"fetched_at": f"{i:04d}", "date_id": 1, "scene_num": 1, "qin": pad})
    rows = combos.load_recent(1, 1, "0010")
    assert [r["fetched_at"] for r in rows] == [f"{i:04d}" for i in range(10, 150)]
    combos.compress_days([1])
    assert len(combos.load_recent(1, 1, "0010")) == 150


def test_empty_list():
    assert build_money_list([])["empty_reason"] == "尚無快照"


def test_money_list_shows_amounts_in_wan():
    import json
    import shutil
    import subprocess

    import pytest

    from cashflow.web import PAGE_HTML

    section = PAGE_HTML[PAGE_HTML.index("function moneyWan("):PAGE_HTML.index("async function loadMoneyList")]
    assert "fmt(" not in section
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    js = section[:section.index("function moneyCell(")]
    cases = "moneyWan(34800), moneyFlow(124837), moneyFlow(-5677), moneyWan(99), moneyFlow(-42), moneyFlow(0.2), moneyWan(100), moneyWan(null), moneyWan(7030474)"
    out = subprocess.run([node, "-e", js + f"console.log(JSON.stringify([{cases}]))"],
                         capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == ["3.5", "+12.5", "-0.6", "0", "0", "0", "0", "—", "703"]


def test_money_list_shows_combo_half_share_money():
    import json
    import shutil
    import subprocess

    import pytest

    from cashflow.web import PAGE_HTML

    assert "<th>連贏%</th>" not in PAGE_HTML
    assert "全場合計 200%" not in PAGE_HTML
    assert "連贏、位置Q 尚無組合賠率，不顯示每匹馬拆分" in PAGE_HTML
    assert "資金表（展示）" in PAGE_HTML
    section = PAGE_HTML[PAGE_HTML.index("function moneyWan("):PAGE_HTML.index("async function loadMoneyList")]
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    js = section + """
const pool = 1000000;
const cell = {share: 0.75, change: 0.1, inflow: 200000, mark: 'large'};
const html = comboCell('連贏', cell, pool, 40000, 160000);
const missing = comboCell('位置Q', cell, null, 40000, 160000);
const bar = comboMoney(cell, pool);
console.log(JSON.stringify({html, missing, bar, full: cell.share * pool}));
"""
    stubs = """
function moneyMark(mark) { return mark ? ' ' + mark : ''; }
"""
    out = subprocess.run([node, "-e", stubs + js], capture_output=True, text=True, check=True).stdout
    data = json.loads(out)
    assert data["bar"] == 375000
    assert data["full"] == 750000
    assert "37.5" in data["html"]
    assert "75.0" not in data["html"]
    assert "%" not in data["html"]
    assert "+10" in data["html"]
    assert "+20" not in data["html"]
    assert "burst" in data["html"]
    assert "large" not in data["html"]
    assert "—" in data["missing"]
    assert "37.5" not in data["missing"]
