"""Parse HKJC public Results All HTML. No live network."""

from __future__ import annotations

from pathlib import Path

from cashflow.hkjc_results import combo_key, parse_results_all, results_all_url

FIXTURE = Path(__file__).parent / "fixtures" / "hkjc-resultsall-hv-20261223-sample.html"


def test_results_all_url_uses_slash_date():
    assert results_all_url("2026-12-23").endswith("RaceDate=2026/12/23")


def test_combo_key_sorts_quinella_pairs():
    assert combo_key("13,7") == "7,13"
    assert combo_key("7,13") == "7,13"
    assert combo_key("11") == "11"


def test_parse_results_all_sample_finish_and_dividends():
    html = FIXTURE.read_text(encoding="utf-8")
    parsed = parse_results_all(html)
    assert parsed["venue_zh"] == "跑馬地"
    assert parsed["race_date"] == "2026-12-23"
    race1 = parsed["races"]["1"]
    assert [row["horse"] for row in race1["finish"][:3]] == ["11", "8", "1"]
    win = race1["payouts"]["WIN"]
    assert win == [{"combo": "11", "amount": 121.5, "pool_zh": "獨贏"}]
    place = {row["combo"]: row["amount"] for row in race1["payouts"]["PLACE"]}
    assert place == {"11": 34.5, "8": 25.5, "1": 24.0}
    quin = race1["payouts"]["QUINELLA"]
    assert quin[0]["combo"] == "8,11"
    assert quin[0]["amount"] == 466.0
    qpl = {row["combo"]: row["amount"] for row in race1["payouts"]["QUINELLA PLACE"]}
    assert qpl["8,11"] == 140.0
    assert qpl["1,11"] == 166.0
    assert qpl["1,8"] == 110.5
    assert race1["settled"] is True

    race8 = parsed["races"]["8"]
    win8 = {row["combo"]: row["amount"] for row in race8["payouts"]["WIN"]}
    assert win8 == {"1": 25.5, "9": 47.0}
    assert race8["finish"][0]["place"] == 1
    assert race8["finish"][1]["place"] == 1
