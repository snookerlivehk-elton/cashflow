import gzip
import json

from test_fund_frames import _get, _store
from test_fund_replay_browser import _serve

from cashflow import fund_frames as ff
from cashflow.index_cache import INDEX_CACHE
from cashflow.index_frames import COMBINED_KEYS, INTERVAL_KEYS, pack_interval, pack_points
from cashflow.leaderboard import build_live_leaderboard
from cashflow.pool_index import build_pool_index
from cashflow.rank_points import build_interval_rank_points
from cashflow.web import PAGE_HTML, leaderboard_payload


def test_index_frames_match_direct_builds(tmp_path):
    store = _store(tmp_path)
    frames = ff.FundFrames(store)
    assert frames.get(5, 571, index=True) is None
    assert frames.step()
    assert len(list(frames.directory.iterdir())) == 1
    doc = json.loads(gzip.decompress(frames.get(5, 571, index=True)))
    fund = json.loads(gzip.decompress(frames.get(5, 571)))
    assert doc["timeline"] == fund["timeline"]
    assert doc["categories"] == ["", "WIN", "PLA", "QIN", "QPL"]
    INDEX_CACHE.clear()
    snaps = store.load_scene(5, date_id=571)
    times = doc["timeline"]["frames"]
    for i, at in enumerate(times):
        scope = snaps if i == len(times) - 1 else [s for s in snaps if s.fetched_at <= at]
        odds, cells = doc["frames"][i]
        board = build_live_leaderboard(scope) if len(scope) > 1 else None
        pools = build_pool_index(scope)["pools"]
        want = [(pack_interval(board.to_dict(), COMBINED_KEYS) if board else None,
                 build_interval_rank_points(scope))]
        want += [(pack_interval(p["interval"], INTERVAL_KEYS), p["rank_points"]) for p in pools.values()]
        for (iv, rp), (a, b) in zip(want, cells):
            if iv is not None:
                assert doc["intervals"][a] == json.loads(json.dumps(iv))
            assert doc["points"][b] == pack_points(rp)
            for row in rp["leaderboard"]:
                assert doc["odds"][odds][row["horse"]] == row["odds_win"]
    final = leaderboard_payload(store, scene=5, date_id=571)
    assert doc["intervals"][doc["frames"][-1][1][0][0]] == json.loads(
        json.dumps(pack_interval(final, COMBINED_KEYS)))


def test_index_frames_endpoint(tmp_path):
    httpd, state, _s, port = _serve(tmp_path)
    url = f"http://127.0.0.1:{port}/api/index-frames?scene=5&date_id=571"
    try:
        state.fund_frames = ff.FundFrames(state.store)
        assert json.loads(_get(url)[1]) == {"ready": False, "pending": True}
        state.fund_frames.step()
        assert json.loads(_get(url)[1])["ready"] is True
    finally:
        httpd.shutdown()


def test_live_rank_tab_folded_into_interval():
    assert 'id="rankPointsPanel"' not in PAGE_HTML
    assert "{ id: 'rank', title: '累計名次指數' }" not in PAGE_HTML
    assert 'id="histRankPointsPanel"' in PAGE_HTML
