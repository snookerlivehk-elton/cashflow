"""Checkpoint node scores, lock after 封盤, and separate checkpoint returns."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from conftest import seal_tail

from cashflow.checkpoint_stats import attach_stat_boards, previous_live_snapshots, snapshots_up_to
from cashflow.checkpoint_store import CheckpointBoardStore, ensure_checkpoints_for_scene
from cashflow.checkpoints import SEALED_LABEL, build_checkpoint_board, frame_by_label
from cashflow.index_boards import build_index_boards
from cashflow.hypothetical_returns import evaluate_hypothetical_returns
from conftest import settle_day
from cashflow.models import OddsSnapshot
from cashflow.result_store import ResultStore
from cashflow.return_store import ReturnStore
from cashflow.store import JsonlSnapshotStore
from cashflow.web import PAGE_HTML, stats_payload, AppState

HKT = timezone(timedelta(hours=8))
POST = datetime(2026, 12, 16, 20, 30, 0, tzinfo=HKT)


def _ts(minutes_before_post: float) -> str:
    return (POST - timedelta(minutes=minutes_before_post)).isoformat()


def _snap(
    minutes_before_post: float,
    *,
    pool: float,
    win: dict[str, float],
    lifecycle: str = "LATE",
    sealed: bool = False,
) -> OddsSnapshot:
    life = "SEALED" if sealed else lifecycle
    return OddsSnapshot(
        fetched_at=_ts(minutes_before_post),
        date_id=571,
        scene_num=5,
        win=win,
        pla={h: max(1.2, v / 2) for h, v in win.items()},
        pool={"WIN": pool, "PLA": pool * 0.55},
        lifecycle=life,
        scene_status=5 if sealed or life == "AT_POST" else 1,
    )


def _series(*, sealed: bool) -> list[OddsSnapshot]:
    snaps: list[OddsSnapshot] = []
    pool = 2_500_000.0
    o1, o2, o7 = 12.0, 6.0, 3.5
    minutes = [35 - i * 1.5 for i in range(0, 24)]
    for m in minutes:
        o1 = max(7.5, o1 - 0.08)
        pool += 18_000
        life = "NEAR" if m <= 5 else ("LATE" if m <= 30 else "OPEN")
        if m <= 1.5:
            life = "AT_POST"
        snaps.append(
            _snap(m, pool=pool, win={"1": round(o1, 2), "2": o2, "7": o7}, lifecycle=life)
        )
    if sealed:
        snaps = seal_tail(snaps)
    return snaps


def test_snapshots_up_to_cuts_at_node_time():
    snaps = _series(sealed=False)
    cut = snapshots_up_to(snaps, snaps[5].fetched_at)
    assert cut[-1].fetched_at == snaps[5].fetched_at
    assert len(cut) == 6


def test_previous_live_snapshots_uses_prior_scoring_frame():
    open_snaps = _series(sealed=False)
    prev_open = previous_live_snapshots(open_snaps)
    assert prev_open[-1].fetched_at == open_snaps[-2].fetched_at
    sealed_snaps = _series(sealed=True)
    prev_sealed = previous_live_snapshots(sealed_snaps)
    assert prev_sealed[-1].lifecycle != "SEALED"
    assert prev_sealed[-1].fetched_at == open_snaps[-2].fetched_at


def test_checkpoint_nodes_store_board_scores_and_consensus(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    for snap in _series(sealed=True):
        store.append(snap)
    checkpoints = CheckpointBoardStore(tmp_path / "checkpoints")
    board = ensure_checkpoints_for_scene(store, checkpoints, 5, date_id=571)
    assert board is not None
    assert board.sealed is True
    assert board.stat_boards_locked is True
    t5 = frame_by_label(board, "T-5")
    sealed = frame_by_label(board, SEALED_LABEL)
    assert t5 is not None and t5.stat_boards
    assert sealed is not None and sealed.stat_boards
    assert t5.stat_boards["rank_points"]
    assert "consensus" in t5.stat_boards
    horses = t5.stat_boards["consensus"]["horses"]
    if horses:
        interval_ranks = {row.horse: row.rank for row in t5.leaderboard}
        cum_ranks = {row.horse: row.rank for row in t5.cumulative_leaderboard}
        top = horses[0]
        horse = str(top["horse"])
        assert top["ranks"]["interval"] == interval_ranks.get(horse)
        assert top["ranks"]["cumulative"] == cum_ranks.get(horse)


def test_sealed_nodes_lock_and_do_not_rewrite(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    snaps = _series(sealed=True)
    for snap in snaps:
        store.append(snap)
    checkpoints = CheckpointBoardStore(tmp_path / "checkpoints")
    first = ensure_checkpoints_for_scene(store, checkpoints, 5, date_id=571)
    assert first is not None
    path = tmp_path / "checkpoints" / "571_scene5.json"
    before = path.read_text(encoding="utf-8")
    # Extra sealed frames must not move locked node scores.
    store.append(
        _snap(-2.0, pool=snaps[-1].pool_win, win={"1": 7.4, "2": 6.0, "7": 3.5}, sealed=True)
    )
    second = ensure_checkpoints_for_scene(store, checkpoints, 5, date_id=571)
    assert second is not None
    assert second.stat_boards_locked is True
    after = path.read_text(encoding="utf-8")
    assert after == before
    t30_a = frame_by_label(first, "T-30")
    t30_b = frame_by_label(second, "T-30")
    assert t30_a is not None and t30_b is not None
    assert t30_a.stat_boards == t30_b.stat_boards


def test_unsealed_checkpoint_returns_stay_unsettled(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    for snap in _series(sealed=False):
        store.append(snap)
    results = ResultStore(tmp_path / "results")
    returns = ReturnStore(tmp_path / "returns")
    checkpoint_returns = ReturnStore(tmp_path / "returns" / "checkpoints")
    checkpoints = CheckpointBoardStore(tmp_path / "checkpoints")
    settle_day(
        store, results, returns, 571,
        checkpoint_returns=checkpoint_returns, checkpoints=checkpoints,
    )
    payload = evaluate_hypothetical_returns(
        store,
        results,
        returns,
        pool="WIN",
        date_id=571,
        fetch=False,
        checkpoint="T-5",
        checkpoint_returns=checkpoint_returns,
        checkpoints=checkpoints,
    )
    assert payload["n_unsettled"] == 1
    assert payload["unsettled"][0]["reason_zh"] == "未封盤"
    assert payload["source"] == "stored_checkpoint_returns"
    assert returns.load(571) is None or not (returns.load(571) or {}).get("races", {}).get("5", {}).get("status") == "settled"


def test_checkpoint_returns_do_not_overwrite_sealed_returns(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    for snap in _series(sealed=True):
        store.append(snap)
    results = ResultStore(tmp_path / "results")
    returns = ReturnStore(tmp_path / "returns")
    checkpoint_returns = ReturnStore(tmp_path / "returns" / "checkpoints")
    checkpoints = CheckpointBoardStore(tmp_path / "checkpoints")
    results.save(
        571,
        {
            "date_id": 571,
            "race_date": "2026-12-16",
            "venue_zh": "跑馬地",
            "status": "ok",
            "races": {
                "5": {
                    "scene_num": 5,
                    "finish": [{"place": 1, "horse": "1"}],
                    "payouts": {
                        "WIN": [{"combo": "1", "amount": 40.0}],
                        "PLACE": [{"combo": "1", "amount": 18.0}],
                        "QUINELLA": [{"combo": "1,2", "amount": 80.0}],
                        "QUINELLA PLACE": [{"combo": "1,2", "amount": 40.0}],
                    },
                    "settled": True,
                }
            },
        },
    )
    settle_day(
        store, results, returns, 571,
        checkpoint_returns=checkpoint_returns, checkpoints=checkpoints,
    )
    sealed = evaluate_hypothetical_returns(
        store, results, returns, pool="WIN", date_id=571, fetch=False
    )
    assert sealed["source"] == "stored_returns"
    stored_before = returns.load(571)
    assert stored_before is not None
    checkpoint = evaluate_hypothetical_returns(
        store,
        results,
        returns,
        pool="WIN",
        date_id=571,
        fetch=False,
        checkpoint="T-5",
        checkpoint_returns=checkpoint_returns,
        checkpoints=checkpoints,
    )
    assert checkpoint["source"] == "stored_checkpoint_returns"
    assert "模擬投注回報" in checkpoint["hint_zh"]
    assert "假設投注" not in checkpoint["hint_zh"]
    assert "封盤" in checkpoint["hint_zh"]
    assert {row["board_zh"] for row in checkpoint["rows"]} == {
        "區間資金指數",
        "累計名次指數",
        "落飛指數",
        "位置追趕指數",
        "突發流入指數",
        "綜合指數",
    }
    interval = next(row for row in checkpoint["rows"] if row["board"] == "latest_interval")
    assert interval["board_zh"] == "區間資金指數"
    assert interval["n_unsettled"] == 0
    t5_store = checkpoint_returns.load(571)
    assert t5_store is not None
    t5_race = ((t5_store.get("checkpoints") or {}).get("T-5") or {}).get("races", {}).get("5")
    assert t5_race is not None
    assert t5_race["ranks"]["latest_interval"]
    assert "latest_interval" in t5_race["boards"]
    stored_after = returns.load(571)
    assert stored_after == stored_before
    sealed_node = evaluate_hypothetical_returns(
        store,
        results,
        returns,
        pool="WIN",
        date_id=571,
        fetch=False,
        checkpoint="SEALED",
        checkpoint_returns=checkpoint_returns,
        checkpoints=checkpoints,
    )
    assert sealed_node["checkpoint_zh"] == "封盤（前1分鐘）"
    assert {row["board"] for row in sealed_node["rows"]} >= {"latest_interval"}
    assert returns.load(571) == stored_before
    assert {row["board"] for row in sealed["rows"]} >= {"latest_interval"}
    node_store = checkpoint_returns.load(571)
    assert node_store is not None
    assert "T-5" in (node_store.get("checkpoints") or {})
    shorten = next(row for row in checkpoint["rows"] if row["board"] == "odds_shorten")
    # Positive-only board may skip a race with no positive scores.
    assert shorten["n_unsettled"] == 0


def test_stored_checkpoint_returns_fill_interval_board(tmp_path):
    store = JsonlSnapshotStore(tmp_path / "s.jsonl")
    for snap in _series(sealed=True):
        store.append(snap)
    results = ResultStore(tmp_path / "results")
    returns = ReturnStore(tmp_path / "returns")
    checkpoint_returns = ReturnStore(tmp_path / "returns" / "checkpoints")
    checkpoints = CheckpointBoardStore(tmp_path / "checkpoints")
    results.save(
        571,
        {
            "date_id": 571,
            "race_date": "2026-12-16",
            "venue_zh": "跑馬地",
            "status": "ok",
            "races": {
                "5": {
                    "scene_num": 5,
                    "finish": [{"place": 1, "horse": "1"}],
                    "payouts": {
                        "WIN": [{"combo": "1", "amount": 40.0}],
                    },
                    "settled": True,
                }
            },
        },
    )
    settle_day(
        store, results, returns, 571,
        checkpoint_returns=checkpoint_returns, checkpoints=checkpoints,
    )
    first = evaluate_hypothetical_returns(
        store,
        results,
        returns,
        pool="WIN",
        date_id=571,
        fetch=False,
        checkpoint="T-5",
        checkpoint_returns=checkpoint_returns,
        checkpoints=checkpoints,
    )
    stored = checkpoint_returns.load(571)
    assert stored is not None
    race = stored["checkpoints"]["T-5"]["races"]["5"]
    kept = {
        board_id: race["boards"][board_id]
        for board_id in race["boards"]
        if board_id != "latest_interval"
    }
    race["boards"].pop("latest_interval", None)
    race["ranks"].pop("latest_interval", None)
    checkpoint_returns.save(571, stored)
    settle_day(
        store, results, returns, 571,
        checkpoint_returns=checkpoint_returns, checkpoints=checkpoints,
    )

    again = evaluate_hypothetical_returns(
        store,
        results,
        returns,
        pool="WIN",
        date_id=571,
        fetch=False,
        checkpoint="T-5",
        checkpoint_returns=checkpoint_returns,
        checkpoints=checkpoints,
    )
    filled = checkpoint_returns.load(571)["checkpoints"]["T-5"]["races"]["5"]
    assert "latest_interval" in filled["boards"]
    assert filled["ranks"]["latest_interval"]
    for board_id, board in kept.items():
        assert filled["boards"][board_id] == board
    interval = next(row for row in again["rows"] if row["board"] == "latest_interval")
    assert interval["n_races"] == 1
    first_interval = next(row for row in first["rows"] if row["board"] == "latest_interval")
    assert interval["net"] == first_interval["net"]
    sealed = evaluate_hypothetical_returns(
        store, results, returns, pool="WIN", date_id=571, fetch=False
    )
    assert {row["board"] for row in sealed["rows"]} >= {"latest_interval"}


def test_sealed_checkpoints_read_stored_file(tmp_path):
    store_path = tmp_path / "s.jsonl"
    store = JsonlSnapshotStore(store_path)
    for snap in _series(sealed=True):
        store.append(snap)
    state = AppState(
        store_path=str(store_path),
        scenes=[5],
        default_scene=5,
        window=0,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=0.0,
        fetch_hkjc_results=False,
    )
    stored = state.checkpoints.load(5, date_id=571)
    assert stored is not None and stored.sealed

    def boom(*_args, **_kwargs):
        raise AssertionError("sealed checkpoints must not reload snapshots")

    state.store.load_scene = boom  # type: ignore[method-assign]
    payload = state.checkpoint_payload(5, date_id=571)
    assert payload["board"]["sealed"] is True
    assert payload["board"]["frames"][-1]["label"] == "SEALED"


def test_stats_payload_has_live_and_checkpoint_changes(tmp_path):
    store_path = tmp_path / "s.jsonl"
    store = JsonlSnapshotStore(store_path)
    for snap in _series(sealed=True):
        store.append(snap)
    state = AppState(
        store_path=str(store_path),
        scenes=[5],
        default_scene=5,
        window=0,
        base_url="https://example.invalid",
        enable_poller=False,
        min_interval=0.0,
        fetch_hkjc_results=False,
    )
    def boom(*_args, **_kwargs):
        raise AssertionError("sealed stats must read stored checkpoints")

    state.store.load_scene = boom  # type: ignore[method-assign]
    payload = stats_payload(state, scene=5, date_id=571)
    assert payload["locked"] is True
    assert payload["labels"][-1] == "SEALED"
    board = payload["boards"]["rank_points"]
    assert board["rows"]
    row = board["rows"][0]
    assert "live_rank" in row and "live_score" in row
    assert len(row["checkpoints"]) == 9
    assert row["checkpoints"][0]["label"] == "T-30"
    assert row["checkpoints"][-1]["label_zh"] == "封盤"
    assert "live_rank_change" in row
    ranked = [item for item in board["rows"] if item.get("live_rank") is not None]
    assert ranked
    assert any(item.get("live_rank_change") is not None for item in ranked)
    consensus = payload["boards"]["consensus"]
    assert consensus["rows"]
    assert "live_rank_change" in consensus["rows"][0]
    interval = payload["boards"]["latest_interval"]
    assert interval["rows"]
    assert interval["rows"][0]["live_rank"] == 1
    assert "live_rank_change" in interval["rows"][0]
    assert interval["rows"][0]["checkpoints"][-1]["rank"] is not None
    assert payload["weights"] == {
        "interval": 30,
        "rank_points": 15,
        "shorten": 20,
        "gap": 20,
        "cumulative": 10,
        "sudden": 5,
    }


def test_fast_checkpoint_scores_match_full_rescore():
    from cashflow.checkpoint_stats import (
        attach_stat_boards,
        score_boards_at_snapshots,
        snapshots_up_to,
        _cumulative_rows,
        _interval_rows,
    )
    from cashflow.checkpoints import build_checkpoint_board

    snaps = _series(sealed=True)
    board = build_checkpoint_board(snaps)
    assert board is not None
    attach_stat_boards(board, snaps)
    for frame in board.frames:
        sliced = snapshots_up_to(snaps, frame.t) or snaps[:1]
        if frame.label == SEALED_LABEL:
            sliced = snaps
        old = score_boards_at_snapshots(
            sliced,
            interval_rows=_interval_rows(frame),
            cumulative_rows=_cumulative_rows(frame),
        )
        new = frame.stat_boards or {}
        for key in ("rank_points", "odds_shorten", "pla_catchup", "burst_count"):
            assert [
                (row.get("horse"), row.get("rank"), row.get("points", row.get("score", row.get("event_count"))))
                for row in new.get(key) or []
            ] == [
                (row.get("horse"), row.get("rank"), row.get("points", row.get("score", row.get("event_count"))))
                for row in old.get(key) or []
            ]
        assert [
            (row["horse"], row["rank"], row["score"])
            for row in (new.get("consensus") or {}).get("horses") or []
        ] == [
            (row["horse"], row["rank"], row["score"])
            for row in (old.get("consensus") or {}).get("horses") or []
        ]


def test_page_html_has_stats_view_and_glow():
    assert 'data-page="stats"' in PAGE_HTML
    assert 'id="view-stats"' in PAGE_HTML
    assert "scene-live-glow" in PAGE_HTML
    assert "0 0 12px 3px rgba(61, 154, 106, 0.7)" in PAGE_HTML
    assert "outline: 1px solid var(--accent)" in PAGE_HTML
    assert "/api/stats" in PAGE_HTML
    assert "histReturnsCheckpoint" in PAGE_HTML
    assert "statsReturnsCheckpoint" in PAGE_HTML
    assert 'id="statsOverview"' in PAGE_HTML
    assert 'id="statsOverviewPanel"' in PAGE_HTML
    assert "指數總覽" in PAGE_HTML
    assert "五指數總覽" not in PAGE_HTML
    assert "總覽" in PAGE_HTML
    assert "live_rank_change" in PAGE_HTML
    assert "statsBoard: 'overview'" in PAGE_HTML
    overview_ids = [
        "consensus",
        "latest_interval",
        "odds_shorten",
        "pla_catchup",
        "rank_points",
        "burst_count",
    ]
    board_block = PAGE_HTML.split("const STATS_BOARDS = [", 1)[1].split("];", 1)[0]
    positions = [board_block.find("id: '" + board_id + "'") for board_id in overview_ids]
    assert all(pos >= 0 for pos in positions)
    assert positions == sorted(positions)
    assert "區間資金指數" in board_block
    overview_js = PAGE_HTML.split("function renderStatsOverview()", 1)[1].split("function renderStatsBoard()", 1)[0]
    assert 'class="ord"' not in overview_js
    assert "row.live_rank + '</span>'" not in overview_js
    assert "stats-overview-rows" in PAGE_HTML
    assert "stats-overview-grid" not in PAGE_HTML
    assert "horseChipStyle" in PAGE_HTML
    assert "#134086" in PAGE_HTML
    assert "#fff9d9" in PAGE_HTML
    assert "#ff9d00" in PAGE_HTML
    assert "#ffebac" in PAGE_HTML
    assert "border-radius: 50%" in PAGE_HTML
    assert "密封" not in PAGE_HTML
    assert "封盤" in PAGE_HTML
    assert "累計名次指數 15、落飛指數 20、位置追趕指數 20" in PAGE_HTML
    assert "累計分數 25、賠率縮短 15、位置錢追上來 15" not in PAGE_HTML
    assert "loadStatsScene(false)" in PAGE_HTML
    assert "封盤（前1分鐘）" in PAGE_HTML
    scene_js = PAGE_HTML.split("async function loadStatsScene(", 1)[1].split("async function loadStatsPage(", 1)[0]
    assert "state.statsDateId" in scene_js
    assert "statsSelectionMatches" in PAGE_HTML
    assert "Number(state.statsDateId || 0) !== Number(dateId || 0)" in PAGE_HTML
    returns_js = PAGE_HTML.split("async function loadStatsReturns()", 1)[1].split("function statsSelectionMatches(", 1)[0]
    assert "statsReturnsSelectionMatches" in PAGE_HTML
    assert "date_id=" in returns_js
    assert "data.date_id" in returns_js
    day_click = PAGE_HTML.split("$('statsDayNav').onclick", 1)[1].split("const day = days.find", 1)[0]
    assert "loadStatsReturns()" in day_click
    assert "state.statsReturnsSeq += 1" in day_click


def test_sealed_node_index_scores_match_index_boards():
    early = _snap(40, pool=100_000, win={"1": 999.0, "2": 6.0, "7": 3.5}, lifecycle="OPEN")
    snaps = [replace(s, raw_meta={"post_time": POST.isoformat()}) for s in [early, *_series(sealed=True)]]
    board = attach_stat_boards(build_checkpoint_board(snaps), snaps)
    stored = frame_by_label(board, SEALED_LABEL).stat_boards
    live = build_index_boards(snaps)
    assert live["first_at"] == _ts(35)
    for key, live_key in (("odds_shorten", "shorten"), ("pla_catchup", "gap_widen")):
        expected = [(r["horse"], r["rank"], r["score"]) for r in live[live_key]["leaderboard"]]
        assert [(r["horse"], r["rank"], r["score"]) for r in stored[key]] == expected
    for key, rows in live["candidates"].items():
        assert stored["candidates"][key] == rows
    assert stored["candidates"]["odds_shorten_late"]


def test_stale_sample_flag_when_snapshot_lags_90_seconds():
    snaps = _series(sealed=True)
    # Anchor is T-0.5, so the T-5 node sits at T-5.5.
    snaps = [s for s in snaps if not (_ts(7.0) < s.fetched_at < _ts(5.0))]
    snaps.append(_snap(7.0, pool=snaps[17].pool_win + 1_000, win=snaps[17].win))
    board = attach_stat_boards(build_checkpoint_board(snaps), snaps)
    t5 = frame_by_label(board, "T-5")
    assert t5.offset_sec == 0.0
    assert t5.lag_sec == 90.0
    assert "stale_sample" in t5.flags
    sealed = frame_by_label(board, SEALED_LABEL)
    assert sealed.lag_sec == 0.0
    assert "stale_sample" not in sealed.flags
