"""Hypothetical $10 returns from 封盤-frozen ranking boards.

Each ranking board is one historical row. Picks use the ranking frozen at
封盤. Boards that only rank positive scores contribute only those horses.
WIN / PLACE take the top two at $10 each. QUINELLA / QUINELLA PLACE take
every pair of the top three at $10 each. Short fields bet the actual count.

Dividends are official HKJC amounts for a $10 unit. A miss pays 0 and still
counts its stake. Every settled race with tickets is included, hit or miss.
A race with no dividend rows for that pool is skipped. Net = payout − cost
and may be negative. Return rate = net / cost over all settled race costs.
Races without stored results stay 未結算.

Settled races are written per race, per board, per pool. The history list
reads those stored records. A refresh does not drop a race that already
settled.
"""

from __future__ import annotations

import threading
import time
from datetime import date, datetime
from functools import wraps
from itertools import combinations
from typing import Any, Iterable, Mapping

from .anomalies import build_anomaly_boards
from .consensus import consensus_from_boards
from .checkpoint_stats import (
    CHECKPOINT_LABELS,
    FROZEN_RETURN_ZH,
    checkpoint_return_zh,
    label_zh,
    normalize_checkpoint_label,
    pick_list_from_stat_boards,
)
from .checkpoint_store import CheckpointBoardStore, ensure_checkpoints_for_scene
from .checkpoints import SEALED_LABEL, build_checkpoint_board, frame_by_label
from .hit_rate import (
    BASELINE_ID,
    BASELINE_ZH,
    HIT_METRICS,
    INCOMPLETE_ZH,
    PLACE_RATE_METRICS,
    add_hits,
    add_place_rate,
    empty_hits,
    finalize_hits,
    incomplete_odds,
    odds_baseline_ranks,
    withdrawn_of,
)
from .hkjc_results import combo_key, fetch_and_parse_meeting, fetch_race_runners, withdrawn_horses
from .index_boards import build_index_boards
from .leaderboard import build_live_leaderboard
from .models import OddsSnapshot, parse_fetched_at
from .parse import HKT
from .rank_points import build_interval_rank_points
from .result_store import ResultStore
from .retention import load_archived_day
from .return_store import ReturnStore
from .scoring_version import (
    LEGACY_SCORING_ZH,
    SCORING_VERSION,
    is_current_version,
    record_scoring_version,
)
from .seal import is_legacy_tail, mark_recording_ended, resolve_seal, sealed_view
from .store import JsonlSnapshotStore

UNIT_STAKE = 10.0

# Background finalizing and page requests write the same returns files.
_SETTLE_LOCK = threading.RLock()


def _serialized(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        with _SETTLE_LOCK:
            return fn(*args, **kwargs)

    return wrapper


POOLS = ("WIN", "PLACE", "QUINELLA", "QUINELLA PLACE")
POOL_ZH = {
    "WIN": "獨贏",
    "PLACE": "位置",
    "QUINELLA": "連贏",
    "QUINELLA PLACE": "位置Q",
}

BOARD_DEFS = (
    {
        "id": "latest_interval",
        "label_zh": "區間資金指數",
        "positive_only": False,
    },
    {
        "id": "rank_points",
        "label_zh": "累計名次指數",
        "positive_only": False,
    },
    {
        "id": "odds_shorten",
        "label_zh": "落飛指數",
        "positive_only": True,
    },
    {
        "id": "pla_catchup",
        "label_zh": "位置追趕指數",
        "positive_only": True,
    },
    {
        "id": "burst_count",
        "label_zh": "突發流入指數",
        "positive_only": False,
    },
    {
        "id": "consensus",
        "label_zh": "綜合指數",
        "positive_only": False,
    },
)

CHECKPOINT_BOARD_DEFS = (
    {
        "id": "latest_interval",
        "label_zh": "區間資金指數",
        "positive_only": False,
    },
    {
        "id": "rank_points",
        "label_zh": "累計名次指數",
        "positive_only": False,
    },
    {
        "id": "odds_shorten",
        "label_zh": "落飛指數",
        "positive_only": True,
    },
    {
        "id": "pla_catchup",
        "label_zh": "位置追趕指數",
        "positive_only": True,
    },
    {
        "id": "burst_count",
        "label_zh": "突發流入指數",
        "positive_only": False,
    },
    {
        "id": "consensus",
        "label_zh": "綜合指數",
        "positive_only": False,
    },
)

HINT_ZH = (
    "模擬投注回報只列歷史結果，不寫進即時排行。"
    "每一列是一個排行榜。落注名單用該場封盤時凍結的排名。"
    "封盤（最後一幀）的區間資金指數用封盤前最後一對有變動的快照；封盤（前1分鐘）用 T-1 至封盤的區間。"
    "正分才入選的榜只取正分馬。"
    "獨贏、位置：頭兩位各 $10。連贏、位置Q：頭三位兩兩組合，每注 $10。"
    "不足則按實際注數。派彩用馬會官方 WIN、PLACE、QUINELLA、QUINELLA PLACE，"
    "金額已是 $10 一注。未中該注派彩 0，成本照計。"
    "沒有命中的已結算場次也計入成本與場次，不只統計有中的場次。"
    "該池沒有派彩則該場該池跳過。"
    "期間累計回報＝期間內淨回報合計。累計回報率＝期間內淨回報合計／成本合計。"
    "未中成本照扣，累計回報和累計回報率可以是負數。"
    "取不到賽果或派彩的場次標成未結算，不編造。"
    "每場、每榜、每個彩池在賽日完結且官方派彩已存後寫入已存結果。"
    "頁面只讀這份紀錄並加總。缺檔的場次顯示未結算，由背景補上。"
    "已結算的場次重新整理後仍保留。"
)

HIT_HINT_ZH = (
    "命中率：獨贏看頭 2 名是否有馬勝出；位置看頭 2 名逐匹入位；連贏和位置Q 看頭 3 名組合是否中獎。"
    "各指數名次按分數排列。市場熱門對照按當時獨贏賠率由熱到冷排列，同場對照是它在同一批場次的結果。"
    "含退出馬的注碼退回，不計入命中率。"
    "封盤獨贏賠率與官方最終賠率不符的場次標為資料不完整。"
)

PLACE_RATE_HINT_ZH = (
    "入圍率沿用已存排名和已存賽果，不改模擬投注落注。"
    "獨贏：頭 2 名是否有馬勝出。"
    "位置：頭 2 名逐匹是否取得位置派彩，命中匹數除以檢查匹數。"
    "連贏和位置Q：頭 3 名組合是否中獎。"
    "頭 5 包 3 甲、頭 6 包 4 甲：推介名次是否包住官方名次的全部 3 甲或 4 甲。"
    "市場熱門對照按當時獨贏賠率由熱到冷排列。"
)


def meeting_race_date(snapshots: Iterable[OddsSnapshot]) -> date | None:
    """Race date = latest snapshot calendar day in HKT."""
    latest: datetime | None = None
    for snap in snapshots:
        try:
            ts = parse_fetched_at(snap.fetched_at)
        except ValueError:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=HKT)
        else:
            ts = ts.astimezone(HKT)
        if latest is None or ts > latest:
            latest = ts
    if latest is None:
        return None
    return latest.date()


def scene_is_sealed(snapshots: list[OddsSnapshot]) -> bool:
    return resolve_seal(snapshots).sealed


def _positive_horses(rows: list[Mapping[str, Any]], *, score_key: str) -> list[str]:
    out: list[str] = []
    for row in rows:
        horse = str(row.get("horse") or "")
        if not horse:
            continue
        try:
            score = float(row.get(score_key) or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        ranked = row.get("ranked")
        if ranked is False:
            continue
        if score > 0:
            out.append(horse)
    return out


def frozen_board_ranks(snapshots: list[OddsSnapshot]) -> dict[str, list[str]]:
    """Horse order frozen at 封盤 for each ranking board."""
    latest: list[str] = []
    board = build_live_leaderboard(snapshots, min_abs_delta_i=0.0, min_delta_p=0.0)
    if board is not None:
        latest = [str(entry.horse) for entry in board.leaderboard]

    points = build_interval_rank_points(snapshots)
    rank_points = [str(row["horse"]) for row in points.get("leaderboard") or []]

    index = build_index_boards(snapshots)
    shorten = _positive_horses(
        list((index.get("shorten") or {}).get("leaderboard") or []),
        score_key="score",
    )
    catchup = _positive_horses(
        list((index.get("gap_widen") or {}).get("leaderboard") or []),
        score_key="score",
    )

    anomalies = build_anomaly_boards(snapshots)
    burst_rows = list(anomalies.get("count_board") or [])
    burst = [str(row["horse"]) for row in burst_rows]
    interval_rows = []
    if board is not None:
        interval_rows = [
            {"horse": str(entry.horse), "rank": entry.rank}
            for entry in board.leaderboard
        ]
    consensus = consensus_from_boards(
        interval_rows=interval_rows,
        rank_point_rows=points.get("leaderboard") or [],
        shorten_rows=list((index.get("shorten") or {}).get("leaderboard") or []),
        gap_rows=list((index.get("gap_widen") or {}).get("leaderboard") or []),
        cumulative_rows=_sealed_cumulative_rows(snapshots),
        sudden_rows=burst_rows,
    )
    consensus_horses = [str(row["horse"]) for row in consensus.get("horses") or []]

    return {
        "latest_interval": latest,
        "rank_points": rank_points,
        "odds_shorten": shorten,
        "pla_catchup": catchup,
        "burst_count": burst,
        "consensus": consensus_horses,
    }


def _sealed_cumulative_rows(snapshots: list[OddsSnapshot]) -> list[dict[str, Any]]:
    """Cumulative-money ranks at 封盤, used by 綜合指數."""
    built = build_checkpoint_board(snapshots, min_abs_delta_i=0.0)
    if built is None:
        return []
    frame = frame_by_label(built, SEALED_LABEL)
    if frame is None and built.frames:
        frame = built.frames[-1]
    if frame is None:
        return []
    return [
        {"horse": row.horse, "rank": row.rank, "cum_combined": row.cum_combined}
        for row in frame.cumulative_leaderboard
    ]


def win_place_picks(ranked: list[str]) -> list[str]:
    return list(ranked[:2])


def quinella_picks(ranked: list[str]) -> list[str]:
    top = list(ranked[:3])
    return [combo_key(",".join(pair)) or "" for pair in combinations(top, 2)]


def index_payouts(rows: Iterable[Mapping[str, Any]] | None) -> dict[str, float] | None:
    """Last dividend wins when the same combo appears twice. Empty → None."""
    if not rows:
        return None
    indexed: dict[str, float] = {}
    for row in rows:
        combo = combo_key(str(row.get("combo") or ""))
        if combo is None:
            continue
        try:
            amount = float(row.get("amount"))
        except (TypeError, ValueError):
            continue
        indexed[combo] = amount
    return indexed or None


def settle_pool_bet(
    ranked: list[str],
    pool: str,
    payouts: Mapping[str, float] | None,
    withdrawn: Iterable[str] = (),
) -> dict[str, Any] | None:
    """Settle one board / one race / one pool. Missing pool dividends → None."""
    if not payouts:
        return None
    if pool in {"WIN", "PLACE"}:
        tickets = win_place_picks(ranked)
    elif pool in {"QUINELLA", "QUINELLA PLACE"}:
        tickets = [c for c in quinella_picks(ranked) if c]
    else:
        return None
    if not tickets:
        return None
    payout = 0.0
    hits = 0
    refunds = 0
    gone = {str(h) for h in withdrawn}
    for ticket in tickets:
        key = combo_key(ticket)
        if key is None:
            continue
        if gone and gone.intersection(key.split(",")):
            payout += UNIT_STAKE
            refunds += 1
            continue
        amount = payouts.get(key)
        if amount is None:
            continue
        payout += float(amount)
        hits += 1
    cost = UNIT_STAKE * len(tickets)
    net = payout - cost
    return {
        "tickets": tickets,
        "n_bets": len(tickets),
        "cost": cost,
        "payout": payout,
        "net": net,
        "hits": hits,
        "refunds": refunds,
        "return_rate": (net / cost) if cost else None,
    }


def empty_bucket() -> dict[str, Any]:
    return {
        "n_races": 0,
        "n_valid": 0,
        "n_unsettled": 0,
        "n_bets": 0,
        "cost": 0.0,
        "payout": 0.0,
        "net": 0.0,
        "hits": 0,
        "refunds": 0,
        "return_rate": None,
    }


def add_settle(bucket: dict[str, Any], settled: Mapping[str, Any]) -> None:
    bucket["n_races"] += 1
    bucket["n_bets"] += int(settled["n_bets"])
    bucket["cost"] += float(settled["cost"])
    bucket["payout"] += float(settled["payout"])
    bucket["hits"] += int(settled["hits"])
    bucket["refunds"] = bucket.get("refunds", 0) + int(settled.get("refunds") or 0)


def finalize_bucket(bucket: dict[str, Any]) -> dict[str, Any]:
    cost = float(bucket["cost"])
    payout = float(bucket["payout"])
    net = payout - cost
    bucket["cost"] = round(cost, 2)
    bucket["payout"] = round(payout, 2)
    bucket["net"] = round(net, 2)
    bucket["return_rate"] = None if cost <= 0 else (net / cost)
    return bucket


def race_result_ready(race: Mapping[str, Any] | None) -> bool:
    if not race:
        return False
    finish = race.get("finish") or []
    payouts = race.get("payouts") or {}
    return bool(finish) and bool(payouts)


def _stored_race_result(races: Mapping[str, Any] | None, scene: int) -> Mapping[str, Any] | None:
    if not isinstance(races, Mapping):
        return None
    race = races.get(str(scene))
    if race is None:
        race = races.get(scene)
    return race if isinstance(race, Mapping) else None


def stored_result_lacks_finish_and_dividends(race: Mapping[str, Any] | None) -> bool:
    """True when a stored race has neither finishing order nor dividends."""
    if not race:
        return True
    finish = race.get("finish") or []
    payouts = race.get("payouts") or {}
    return not finish and not payouts


def meeting_results_incomplete(
    existing: Mapping[str, Any] | None,
    scenes: Iterable[int],
) -> bool:
    """True when stored HKJC results cannot cover every meeting race.

    Incomplete if the stored race count is below the meeting race count, or a
    meeting race's stored result lacks both finishing order and dividends.
    """
    scene_list = [int(scene) for scene in scenes]
    races = (existing or {}).get("races") if existing else None
    if not isinstance(races, Mapping):
        return bool(scene_list) or existing is None
    if len(races) < len(scene_list):
        return True
    for scene in scene_list:
        if stored_result_lacks_finish_and_dividends(_stored_race_result(races, scene)):
            return True
    return False


RUNNER_RETRY_SEC = 15 * 60
_RUNNER_ATTEMPTS: dict[tuple[str, int], float] = {}


def missing_runners(meeting: Mapping[str, Any] | None) -> list[int]:
    races = (meeting or {}).get("races") or {}
    return sorted(
        int(key) for key, race in races.items()
        if str(key).isdigit() and race_result_ready(race) and not race.get("runners")
    )


def _fill_runners(results: ResultStore, date_id: int, meeting: dict[str, Any], *, force: bool) -> dict[str, Any]:
    """Add each race's runners from the per-race HKJC page."""
    todo = missing_runners(meeting)
    race_date = parse_race_date(meeting.get("race_date"))
    venue = meeting.get("venue_zh")
    if not todo or race_date is None or not venue:
        return meeting
    key = (str(results.directory), int(date_id))
    now = time.monotonic()
    last = _RUNNER_ATTEMPTS.get(key)
    if not force and last is not None and now - last < RUNNER_RETRY_SEC:
        return meeting
    _RUNNER_ATTEMPTS[key] = now
    races = dict(meeting.get("races") or {})
    added = False
    for scene in todo:
        try:
            runners = fetch_race_runners(race_date, venue, scene)
        except RuntimeError:
            break
        if not runners:
            continue
        race = dict(races[str(scene)])
        race["runners"] = runners
        race["withdrawn"] = withdrawn_horses(runners)
        races[str(scene)] = race
        added = True
    if added:
        meeting = dict(meeting, races=races)
        results.save(date_id, meeting)
    return meeting


@_serialized
def ensure_meeting_results(
    store: JsonlSnapshotStore,
    results: ResultStore,
    date_id: int,
    *,
    fetch: bool = True,
    force: bool = False,
    runners: bool = False,
) -> dict[str, Any]:
    """Load stored results, refetching HKJC when missing, incomplete, or forced.

    ``runners`` also downloads each race's page; it is meant for background work.
    """
    meeting = _ensure_meeting_results(store, results, date_id, fetch=fetch, force=force)
    if fetch and (runners or force) and meeting.get("races"):
        meeting = _fill_runners(results, date_id, meeting, force=force)
    return meeting


def _ensure_meeting_results(
    store: JsonlSnapshotStore,
    results: ResultStore,
    date_id: int,
    *,
    fetch: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """Load stored results, refetching HKJC when missing, incomplete, or forced."""
    existing = results.load(date_id)
    scenes = _scenes_for_date(store, date_id)
    incomplete = bool(existing) and meeting_results_incomplete(existing, scenes)
    if existing and not force and not incomplete:
        return existing
    snaps = [snap for scene in scenes for snap in store.load_scene(scene, date_id=int(date_id))]
    race_date = meeting_race_date(snaps)
    if race_date is None and existing:
        race_date = parse_race_date(existing.get("race_date"))
    if race_date is None and fetch and not existing:
        race_date = meeting_race_date(
            snap for rows in _archived_scenes(store, date_id).values() for snap in rows
        )
    payload: dict[str, Any] = {
        "date_id": int(date_id),
        "race_date": None if race_date is None else race_date.isoformat(),
        "venue_zh": None,
        "source_url": None,
        "fetched_at": None,
        "races": {},
        "fetch_error": None,
        "status": "missing",
    }
    if existing and not fetch:
        return existing
    if not fetch:
        return existing or payload
    if race_date is None:
        payload["fetch_error"] = "快照沒有賽日日期"
        payload["status"] = "unsettled"
        return existing or payload
    try:
        parsed = fetch_and_parse_meeting(race_date)
    except RuntimeError as exc:
        payload["fetch_error"] = str(exc)
        payload["status"] = "unsettled"
        if existing:
            existing["fetch_error"] = str(exc)
            return existing
        return payload
    payload.update(parsed)
    previous = (existing or {}).get("races") or {}
    for key, race in (payload.get("races") or {}).items():
        old = previous.get(key) or {}
        if old.get("runners") and not race.get("runners"):
            race["runners"] = old["runners"]
            race["withdrawn"] = old.get("withdrawn") or []
    payload["date_id"] = int(date_id)
    payload["status"] = "ok" if parsed.get("races") else "unsettled"
    results.save(date_id, payload)
    return payload


def _scenes_for_date(store: JsonlSnapshotStore, date_id: int) -> list[int]:
    return store.scenes_for(date_id)


def _archived_scenes(store: JsonlSnapshotStore, date_id: int) -> dict[int, list[OddsSnapshot]]:
    """Compressed snapshots of a day whose raw rows were removed."""
    if store.has_date(date_id):
        return {}
    try:
        scenes = load_archived_day(store.path, date_id)
    except Exception:  # noqa: BLE001 - an unreadable archive leaves stored records as they are
        return {}
    return {
        scene: store.combos.attach(
            mark_recording_ended(snaps)
            if snaps and is_legacy_tail(snaps[-1]) and not resolve_seal(snaps).sealed
            else snaps
        )
        for scene, snaps in scenes.items()
    }


def _now_iso() -> str:
    return datetime.now(tz=HKT).isoformat(timespec="seconds")


def _pool_record(
    ranked: list[str],
    pool: str,
    race: Mapping[str, Any],
) -> dict[str, Any]:
    indexed = index_payouts(((race.get("payouts") or {}).get(pool)))
    settled = settle_pool_bet(ranked, pool, indexed, withdrawn_of(race))
    if settled is None:
        return {
            "status": "skipped",
            "status_zh": "跳過",
            "tickets": [],
            "n_bets": 0,
            "cost": 0.0,
            "payout": 0.0,
            "net": 0.0,
            "hits": 0,
            "return_rate": None,
        }
    return {
        "status": "settled",
        "status_zh": "已結算",
        "tickets": list(settled["tickets"]),
        "n_bets": int(settled["n_bets"]),
        "cost": float(settled["cost"]),
        "payout": float(settled["payout"]),
        "net": float(settled["net"]),
        "hits": int(settled["hits"]),
        "refunds": int(settled["refunds"]),
        "return_rate": settled["return_rate"],
    }


def seal_win_odds(snaps: list[OddsSnapshot]) -> dict[str, float]:
    view, seal = sealed_view(snaps)
    if not view:
        return {}
    frame = view[seal.anchor_index] if seal.anchor_index is not None else view[-1]
    return {str(h): float(v) for h, v in (frame.win or {}).items() if v}


def frame_win_odds(frame: Any) -> dict[str, float]:
    """WIN odds of a stored checkpoint node."""
    if frame is None:
        return {}
    rows = (frame.stat_boards or {}).get("rank_points") or []
    odds = {str(row.get("horse")): row.get("odds_win") for row in rows if row.get("odds_win")}
    if not odds:
        odds = {str(h.horse): h.odds for h in frame.leaderboard if h.odds}
    return {h: float(v) for h, v in odds.items()}


def _board_record(board: Mapping[str, Any], ranked: list[str], race: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "board": board["id"],
        "board_zh": board["label_zh"],
        "ranked": ranked,
        "n_valid": 1 if ranked else 0,
        "pools": {pool: _pool_record(ranked, pool, race) for pool in POOLS},
    }


def _with_odds(
    record: dict[str, Any],
    odds: Mapping[str, float],
    seal_odds: Mapping[str, float],
    race: Mapping[str, Any],
) -> dict[str, Any]:
    record["odds_win"] = dict(odds)
    record["seal_odds_win"] = dict(seal_odds)
    record["withdrawn"] = sorted(withdrawn_of(race))
    return record


def _refresh_record(
    record: Mapping[str, Any],
    race: Mapping[str, Any],
    defs: Iterable[Mapping[str, Any]],
    odds: Mapping[str, float],
    seal_odds: Mapping[str, float],
    present: set[str] | None,
) -> dict[str, Any] | None:
    """Bring a stored current-version record up to date. None when unchanged."""
    gone = sorted(withdrawn_of(race))
    ranks = dict(record.get("ranks") or {})
    stale = [
        board_id for board_id in ("rank_points", "burst_count")
        if present and any(str(h) not in present for h in ranks.get(board_id) or [])
    ]
    has_odds = "odds_win" in record
    if has_odds and not stale and list(record.get("withdrawn") or []) == gone:
        return None
    out = dict(record)
    boards = dict(record.get("boards") or {})
    for board in defs:
        board_id = board["id"]
        if board_id not in boards:
            continue
        ranked = [str(h) for h in (boards[board_id].get("ranked") or [])]
        if board_id in stale:
            ranked = [h for h in ranked if h in present]
            ranks[board_id] = ranked
        boards[board_id] = _board_record(board, ranked, race)
    out["boards"] = boards
    out["ranks"] = ranks
    return _with_odds(
        out,
        record.get("odds_win") if has_odds else odds,
        record.get("seal_odds_win") if has_odds else seal_odds,
        race,
    )


def build_settled_race_record(
    *,
    date_id: int,
    scene_num: int,
    snaps: list[OddsSnapshot],
    race: Mapping[str, Any],
) -> dict[str, Any]:
    """Settle every board and every pool for one 封盤 race."""
    ranks = frozen_board_ranks(snaps)
    boards: dict[str, Any] = {}
    for board in BOARD_DEFS:
        ranked = list(ranks.get(board["id"]) or [])
        pools = {
            pool: _pool_record(ranked, pool, race) if ranked else {
                "status": "skipped",
                "status_zh": "跳過",
                "tickets": [],
                "n_bets": 0,
                "cost": 0.0,
                "payout": 0.0,
                "net": 0.0,
                "hits": 0,
                "return_rate": None,
            }
            for pool in POOLS
        }
        boards[board["id"]] = {
            "board": board["id"],
            "board_zh": board["label_zh"],
            "ranked": ranked,
            "n_valid": 1 if ranked else 0,
            "pools": pools,
        }
    return {
        "date_id": int(date_id),
        "scene_num": int(scene_num),
        "status": "settled",
        "status_zh": "已結算",
        "settled_at": _now_iso(),
        "first_seal_at": resolve_seal(snaps).anchor_at,
        "scoring_version": SCORING_VERSION,
        "ranks": ranks,
        "boards": boards,
        "odds_win": seal_win_odds(snaps),
        "seal_odds_win": seal_win_odds(snaps),
        "withdrawn": sorted(withdrawn_of(race)),
    }


def race_is_stored_settled(record: Mapping[str, Any] | None) -> bool:
    return bool(record) and record.get("status") == "settled" and bool(record.get("boards"))


def _missing_return_boards(record: Mapping[str, Any]) -> list[str]:
    boards = record.get("boards") or {}
    return [board["id"] for board in BOARD_DEFS if board["id"] not in boards]


def _fill_missing_return_boards(
    record: dict[str, Any],
    *,
    snaps: list[OddsSnapshot],
    race: Mapping[str, Any],
) -> dict[str, Any]:
    """Add newly listed boards to an already settled race. Keep stored payouts."""
    missing = _missing_return_boards(record)
    if not missing or not snaps:
        return record
    fresh = build_settled_race_record(
        date_id=int(record.get("date_id") or 0),
        scene_num=int(record.get("scene_num") or 0),
        snaps=snaps,
        race=race,
    )
    boards = dict(record.get("boards") or {})
    ranks = dict(record.get("ranks") or {})
    for board_id in missing:
        if board_id in (fresh.get("boards") or {}):
            boards[board_id] = fresh["boards"][board_id]
        if board_id in (fresh.get("ranks") or {}):
            ranks[board_id] = fresh["ranks"][board_id]
    record["boards"] = boards
    record["ranks"] = ranks
    return record


@_serialized
def settle_and_store_meeting(
    store: JsonlSnapshotStore,
    results: ResultStore,
    returns: ReturnStore,
    date_id: int,
    *,
    fetch: bool = True,
    force_fetch: bool = False,
    runners: bool = False,
) -> dict[str, Any]:
    """Settle newly ready races and keep previously stored settlements."""
    stored = returns.load(date_id) or {
        "date_id": int(date_id),
        "races": {},
    }
    stored_races = dict(stored.get("races") or {})
    meeting = ensure_meeting_results(
        store, results, date_id, fetch=fetch, force=force_fetch, runners=runners
    )
    official = meeting.get("races") or {}
    scenes = set(_scenes_for_date(store, date_id))
    for key in stored_races:
        try:
            scenes.add(int(key))
        except (TypeError, ValueError):
            continue
    archived: dict[int, list[OddsSnapshot]] | None = None
    if not scenes and not store.has_date(date_id):
        archived = _archived_scenes(store, date_id)
        scenes.update(archived)
    changed = False
    for scene in sorted(scenes):
        key = str(scene)
        existing = stored_races.get(key)
        snaps = store.load_scene(scene, date_id=date_id)
        if not snaps and race_result_ready(official.get(key)) and (
            not race_is_stored_settled(existing) or _missing_return_boards(existing)
        ):
            if archived is None:
                archived = _archived_scenes(store, date_id)
            snaps = archived.get(scene, [])
        if race_is_stored_settled(existing):
            race = official.get(key)
            if snaps and is_current_version(existing) and race_result_ready(race):
                seal = resolve_seal(snaps)
                if seal.sealed and seal.anchor_at != existing.get("first_seal_at"):
                    stored_races[key] = build_settled_race_record(
                        date_id=date_id,
                        scene_num=scene,
                        snaps=snaps,
                        race=race or {},
                    )
                    changed = True
                    continue
            if _missing_return_boards(existing) and snaps and race_result_ready(race):
                stored_races[key] = _fill_missing_return_boards(
                    dict(existing),
                    snaps=snaps,
                    race=race or {},
                )
                changed = True
            record = stored_races[key]
            if is_current_version(record) and race_result_ready(race):
                source = snaps
                if not source and "odds_win" not in record:
                    if archived is None:
                        archived = _archived_scenes(store, date_id)
                    source = archived.get(scene, [])
                odds = record.get("odds_win") if "odds_win" in record else (
                    seal_win_odds(source) if source else {}
                )
                present = {h for h, v in (odds or {}).items() if v} or None
                ranks = record.get("ranks") or {}
                stale = present and any(
                    str(h) not in present
                    for board_id in ("rank_points", "burst_count")
                    for h in ranks.get(board_id) or []
                )
                if stale and source:
                    stored_races[key] = build_settled_race_record(
                        date_id=date_id, scene_num=scene, snaps=source, race=race or {},
                    )
                    changed = True
                    continue
                fresh = _refresh_record(record, race or {}, BOARD_DEFS, odds, odds, present)
                if fresh is not None:
                    stored_races[key] = fresh
                    changed = True
            continue
        sealed = scene_is_sealed(snaps)
        race = official.get(key)
        if sealed and race_result_ready(race) and snaps:
            stored_races[key] = build_settled_race_record(
                date_id=date_id,
                scene_num=scene,
                snaps=snaps,
                race=race or {},
            )
            changed = True
            continue
        reason = "未封盤" if snaps and not sealed else "未結算"
        stored_races[key] = {
            "date_id": int(date_id),
            "scene_num": int(scene),
            "status": "unsettled",
            "status_zh": "未結算",
            "reason_zh": reason,
        }
        changed = True
    stored.update(
        {
            "date_id": int(date_id),
            "race_date": meeting.get("race_date") or stored.get("race_date"),
            "venue_zh": meeting.get("venue_zh") or stored.get("venue_zh"),
            "source_url": meeting.get("source_url") or stored.get("source_url"),
            "fetched_at": meeting.get("fetched_at") or stored.get("fetched_at"),
            "fetch_error": meeting.get("fetch_error"),
            "updated_at": _now_iso(),
            "races": stored_races,
        }
    )
    settled_n = sum(
        1 for race in stored_races.values() if race_is_stored_settled(race)
    )
    stored["status"] = "ok" if settled_n else "unsettled"
    stored["settled_races"] = settled_n
    if changed or returns.load(date_id) is None:
        returns.save(date_id, stored)
    return stored


def _history_date_ids(
    store: JsonlSnapshotStore,
    returns: ReturnStore,
    date_id: int | None,
) -> list[int]:
    if date_id is not None:
        return [int(date_id)]
    ids = set(store.date_ids())
    ids.update(returns.list_date_ids())
    return sorted(ids)


def _indexed_scenes(store: JsonlSnapshotStore, date_id: int) -> list[int]:
    return sorted(
        {
            int(row["scene_num"])
            for row in store.scene_summaries()
            if int(row["date_id"]) == int(date_id)
        }
    )


def _unsettled_race(date_id: int, scene: int, *, reason: str = "未結算") -> dict[str, Any]:
    return {
        "date_id": int(date_id),
        "scene_num": int(scene),
        "status": "unsettled",
        "status_zh": "未結算",
        "reason_zh": reason,
    }


def read_stored_meeting_returns(
    store: JsonlSnapshotStore,
    results: ResultStore,
    returns: ReturnStore,
    date_id: int,
) -> dict[str, Any]:
    """Read stored 模擬投注 only. Missing races stay 未結算; this path does not settle."""
    stored = returns.load(date_id) or {}
    races = dict(stored.get("races") or {})
    scenes = set(_indexed_scenes(store, date_id))
    for key in races:
        try:
            scenes.add(int(key))
        except (TypeError, ValueError):
            continue
    official = (results.load(date_id) or {}).get("races") or {}
    for key in official:
        try:
            scenes.add(int(key))
        except (TypeError, ValueError):
            continue
    for scene in sorted(scenes):
        key = str(scene)
        if key not in races:
            races[key] = _unsettled_race(date_id, scene)
    meeting = results.load(date_id) or {}
    return {
        "date_id": int(date_id),
        "race_date": stored.get("race_date") or meeting.get("race_date") or store.race_date_for(date_id),
        "venue_zh": stored.get("venue_zh") or meeting.get("venue_zh"),
        "source_url": stored.get("source_url") or meeting.get("source_url"),
        "fetched_at": stored.get("fetched_at") or meeting.get("fetched_at"),
        "fetch_error": stored.get("fetch_error"),
        "status": stored.get("status") or "unsettled",
        "races": races,
    }


def read_stored_checkpoint_returns(
    store: JsonlSnapshotStore,
    results: ResultStore,
    checkpoint_returns: ReturnStore,
    checkpoints: CheckpointBoardStore,
    date_id: int,
    label: str,
) -> dict[str, Any]:
    """Read stored checkpoint 模擬投注 only. Missing races stay 未結算."""
    stored_all = checkpoint_returns.load(date_id) or {}
    stored = dict((stored_all.get("checkpoints") or {}).get(label) or {})
    races = dict(stored.get("races") or {})
    scenes = set(_indexed_scenes(store, date_id))
    scenes.update(checkpoints.index().get(int(date_id), []))
    for key in races:
        try:
            scenes.add(int(key))
        except (TypeError, ValueError):
            continue
    for scene in sorted(scenes):
        key = str(scene)
        if key not in races:
            row = _unsettled_race(date_id, scene)
            row["checkpoint"] = label
            races[key] = row
    meeting = results.load(date_id) or {}
    return {
        "date_id": int(date_id),
        "checkpoint": label,
        "race_date": (
            stored.get("race_date")
            or stored_all.get("race_date")
            or meeting.get("race_date")
            or store.race_date_for(date_id)
        ),
        "venue_zh": stored.get("venue_zh") or stored_all.get("venue_zh") or meeting.get("venue_zh"),
        "source_url": stored.get("source_url") or meeting.get("source_url"),
        "fetched_at": stored.get("fetched_at") or meeting.get("fetched_at"),
        "fetch_error": stored.get("fetch_error"),
        "status": stored.get("status") or "unsettled",
        "races": races,
    }


def parse_race_date(raw: Any) -> date | None:
    if raw is None:
        return None
    text = str(raw).strip().replace("/", "-")
    if not text:
        return None
    try:
        if len(text) == 8 and text.isdigit():
            return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def race_date_in_range(
    race_date: date | None,
    date_from: date | None,
    date_to: date | None,
) -> bool:
    if date_from is None and date_to is None:
        return True
    if race_date is None:
        return False
    if date_from is not None and race_date < date_from:
        return False
    if date_to is not None and race_date > date_to:
        return False
    return True


def _checkpoint_interval_picks(interval_leaderboard: Iterable[Any] | None) -> list[str]:
    """Horse order from the checkpoint interval board, ranked horses only."""
    ranked: list[tuple[int, str]] = []
    for row in interval_leaderboard or []:
        if hasattr(row, "horse"):
            horse = str(getattr(row, "horse") or "")
            rank = getattr(row, "rank", None)
        elif isinstance(row, Mapping):
            horse = str(row.get("horse") or "")
            rank = row.get("rank")
        else:
            continue
        if not horse or rank is None:
            continue
        try:
            ranked.append((int(rank), horse))
        except (TypeError, ValueError):
            continue
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [horse for _, horse in ranked]


def checkpoint_board_ranks(
    frame_stat_boards: Mapping[str, Any] | None,
    interval_leaderboard: Iterable[Any] | None = None,
) -> dict[str, list[str]]:
    ranks: dict[str, list[str]] = {}
    for board in CHECKPOINT_BOARD_DEFS:
        if board["id"] == "latest_interval":
            ranks[board["id"]] = _checkpoint_interval_picks(interval_leaderboard)
            continue
        ranks[board["id"]] = pick_list_from_stat_boards(
            frame_stat_boards,
            board["id"],
            positive_only=bool(board["positive_only"]),
        )
    return ranks


def _missing_checkpoint_return_boards(record: Mapping[str, Any]) -> list[str]:
    boards = record.get("boards") or {}
    return [board["id"] for board in CHECKPOINT_BOARD_DEFS if board["id"] not in boards]


def _fill_missing_checkpoint_return_boards(
    record: dict[str, Any],
    *,
    ranks: dict[str, list[str]],
    race: Mapping[str, Any],
) -> dict[str, Any]:
    """Add newly listed checkpoint boards. Keep stored payouts for the others."""
    missing = _missing_checkpoint_return_boards(record)
    if not missing:
        return record
    fresh = build_checkpoint_settled_race_record(
        date_id=int(record.get("date_id") or 0),
        scene_num=int(record.get("scene_num") or 0),
        label=str(record.get("checkpoint") or ""),
        frame_t=record.get("checkpoint_t"),
        ranks=ranks,
        race=race,
    )
    boards = dict(record.get("boards") or {})
    stored_ranks = dict(record.get("ranks") or {})
    for board_id in missing:
        if board_id in (fresh.get("boards") or {}):
            boards[board_id] = fresh["boards"][board_id]
        if board_id in (fresh.get("ranks") or {}):
            stored_ranks[board_id] = fresh["ranks"][board_id]
    record["boards"] = boards
    record["ranks"] = stored_ranks
    return record


def build_checkpoint_settled_race_record(
    *,
    date_id: int,
    scene_num: int,
    label: str,
    frame_t: str | None,
    ranks: dict[str, list[str]],
    race: Mapping[str, Any],
    scoring_version: int = SCORING_VERSION,
    odds: Mapping[str, float] | None = None,
    seal_odds: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    boards: dict[str, Any] = {}
    for board in CHECKPOINT_BOARD_DEFS:
        ranked = list(ranks.get(board["id"]) or [])
        pools = {
            pool: _pool_record(ranked, pool, race) if ranked else {
                "status": "skipped",
                "status_zh": "跳過",
                "tickets": [],
                "n_bets": 0,
                "cost": 0.0,
                "payout": 0.0,
                "net": 0.0,
                "hits": 0,
                "return_rate": None,
            }
            for pool in POOLS
        }
        boards[board["id"]] = {
            "board": board["id"],
            "board_zh": board["label_zh"],
            "ranked": ranked,
            "n_valid": 1 if ranked else 0,
            "pools": pools,
        }
    return {
        "date_id": int(date_id),
        "scene_num": int(scene_num),
        "checkpoint": label,
            "checkpoint_zh": checkpoint_return_zh(label),
            "checkpoint_t": frame_t,
        "status": "settled",
        "status_zh": "已結算",
        "settled_at": _now_iso(),
        "scoring_version": scoring_version,
        "ranks": ranks,
        "boards": boards,
        "odds_win": dict(odds or {}),
        "seal_odds_win": dict(seal_odds or {}),
        "withdrawn": sorted(withdrawn_of(race)),
    }


@_serialized
def settle_and_store_checkpoint_meeting(
    store: JsonlSnapshotStore,
    results: ResultStore,
    checkpoint_returns: ReturnStore,
    checkpoints: CheckpointBoardStore,
    date_id: int,
    label: str,
    *,
    fetch: bool = True,
    force_fetch: bool = False,
) -> dict[str, Any]:
    """Settle one checkpoint node. Does not write the 封盤 returns file."""
    stored_all = checkpoint_returns.load(date_id) or {
        "date_id": int(date_id),
        "checkpoints": {},
    }
    nodes = dict(stored_all.get("checkpoints") or {})
    stored = dict(nodes.get(label) or {"date_id": int(date_id), "checkpoint": label, "races": {}})
    stored_races = dict(stored.get("races") or {})
    meeting = ensure_meeting_results(
        store, results, date_id, fetch=fetch, force=force_fetch
    )
    official = meeting.get("races") or {}
    scenes = set(_scenes_for_date(store, date_id))
    if not scenes:
        scenes.update(checkpoints.index().get(int(date_id), []))
    for key in stored_races:
        try:
            scenes.add(int(key))
        except (TypeError, ValueError):
            continue
    changed = False
    for scene in sorted(scenes):
        key = str(scene)
        existing = stored_races.get(key)
        snaps = store.load_scene(scene, date_id=date_id)
        sealed = scene_is_sealed(snaps)
        race = official.get(key)
        board = None
        if snaps and sealed:
            board = ensure_checkpoints_for_scene(
                store, checkpoints, scene, date_id=date_id
            )
        elif not snaps and not (
            race_is_stored_settled(existing)
            and not _missing_checkpoint_return_boards(existing)
            and "odds_win" in existing
        ):
            board = ensure_checkpoints_for_scene(store, checkpoints, scene, date_id=date_id)
            sealed = bool(board and board.sealed)
        locked = bool(board and board.sealed and board.stat_boards_locked)
        frame = frame_by_label(board, label) if board is not None else None
        ranks = None
        if sealed and locked and frame is not None and race_result_ready(race):
            ranks = checkpoint_board_ranks(
                frame.stat_boards,
                interval_leaderboard=frame.leaderboard,
            )
        odds = frame_win_odds(frame)
        seal_odds = frame_win_odds(frame_by_label(board, SEALED_LABEL)) if board is not None else {}
        if race_is_stored_settled(existing):
            if (
                ranks is not None
                and frame is not None
                and board is not None
                and is_current_version(existing)
                and board.scoring_version == SCORING_VERSION
                and existing.get("checkpoint_t") != frame.t
            ):
                stored_races[key] = build_checkpoint_settled_race_record(
                    date_id=date_id,
                    scene_num=scene,
                    label=label,
                    frame_t=frame.t,
                    ranks=ranks,
                    race=race or {},
                    odds=odds,
                    seal_odds=seal_odds,
                )
                changed = True
                continue
            if (
                ranks is not None
                and _missing_checkpoint_return_boards(existing)
            ):
                stored_races[key] = _fill_missing_checkpoint_return_boards(
                    dict(existing),
                    ranks=ranks,
                    race=race or {},
                )
                changed = True
            record = stored_races[key]
            if is_current_version(record) and race_result_ready(race):
                present = set(odds) or None
                stored_ranks = record.get("ranks") or {}
                if ranks is not None and present and any(
                    str(h) not in present
                    for board_id in ("rank_points", "burst_count")
                    for h in stored_ranks.get(board_id) or []
                ):
                    stored_races[key] = build_checkpoint_settled_race_record(
                        date_id=date_id, scene_num=scene, label=label, frame_t=frame.t,
                        ranks=ranks, race=race or {}, odds=odds, seal_odds=seal_odds,
                    )
                    changed = True
                    continue
                fresh = _refresh_record(
                    record, race or {}, CHECKPOINT_BOARD_DEFS, odds, seal_odds, present
                )
                if fresh is not None:
                    stored_races[key] = fresh
                    changed = True
            continue
        if ranks is not None and frame is not None:
            stored_races[key] = build_checkpoint_settled_race_record(
                date_id=date_id,
                scene_num=scene,
                label=label,
                frame_t=frame.t,
                ranks=ranks,
                race=race or {},
                scoring_version=board.scoring_version if board is not None else SCORING_VERSION,
                odds=odds,
                seal_odds=seal_odds,
            )
            changed = True
            continue
        if snaps and not sealed:
            reason = "未封盤"
        elif snaps and sealed and not locked:
            reason = "節點尚未固定"
        else:
            reason = "未結算"
        stored_races[key] = {
            "date_id": int(date_id),
            "scene_num": int(scene),
            "checkpoint": label,
            "status": "unsettled",
            "status_zh": "未結算",
            "reason_zh": reason,
        }
        changed = True
    stored.update(
        {
            "date_id": int(date_id),
            "checkpoint": label,
            "checkpoint_zh": checkpoint_return_zh(label),
            "race_date": meeting.get("race_date") or stored.get("race_date"),
            "venue_zh": meeting.get("venue_zh") or stored.get("venue_zh"),
            "source_url": meeting.get("source_url") or stored.get("source_url"),
            "fetched_at": meeting.get("fetched_at") or stored.get("fetched_at"),
            "fetch_error": meeting.get("fetch_error"),
            "updated_at": _now_iso(),
            "races": stored_races,
        }
    )
    settled_n = sum(
        1 for race in stored_races.values() if race_is_stored_settled(race)
    )
    stored["status"] = "ok" if settled_n else "unsettled"
    stored["settled_races"] = settled_n
    nodes[label] = stored
    stored_all.update(
        {
            "date_id": int(date_id),
            "race_date": meeting.get("race_date") or stored_all.get("race_date"),
            "venue_zh": meeting.get("venue_zh") or stored_all.get("venue_zh"),
            "updated_at": _now_iso(),
            "checkpoints": nodes,
        }
    )
    if changed or checkpoint_returns.load(date_id) is None:
        checkpoint_returns.save(date_id, stored_all)
    return stored


class _HitTally:
    """Hit rates, baseline and incomplete races across one evaluation."""

    def __init__(self, defs, pool: str, exclude_incomplete: bool) -> None:
        self.defs = list(defs)
        self.pool = pool
        self.exclude = exclude_incomplete
        self.hits = {board["id"]: empty_hits() for board in self.defs}
        self.base_hits = empty_hits()
        self.place_hits = {
            board["id"]: {metric["id"]: empty_hits() for metric in PLACE_RATE_METRICS}
            for board in self.defs
        }
        self.place_base = {metric["id"]: empty_hits() for metric in PLACE_RATE_METRICS}
        self.base = empty_bucket()
        self.incomplete: list[dict[str, Any]] = []

    def add(self, did: int, scene: int, record: Mapping[str, Any], race: Mapping[str, Any] | None) -> bool:
        """Count one settled race. False when it is excluded as incomplete."""
        race = race or {}
        check = incomplete_odds(record.get("seal_odds_win"), race)
        if check and check["incomplete"]:
            self.incomplete.append({
                "date_id": did,
                "scene_num": scene,
                "label_zh": INCOMPLETE_ZH,
                "mismatched": len(check["mismatched"]),
                "checked": check["checked"],
            })
            if self.exclude:
                return False
        baseline = odds_baseline_ranks(record.get("odds_win"))
        if baseline:
            self.base["n_valid"] += 1
            add_hits(self.base_hits, baseline, baseline, self.pool, race)
            settled = settle_pool_bet(
                baseline, self.pool,
                index_payouts((race.get("payouts") or {}).get(self.pool)),
                withdrawn_of(race),
            )
            if settled is not None:
                add_settle(self.base, settled)
            for metric in PLACE_RATE_METRICS:
                add_place_rate(self.place_base[metric["id"]], baseline, baseline, metric, race)
        for board in self.defs:
            row = (record.get("boards") or {}).get(board["id"]) or {}
            ranked = list(row.get("ranked") or [])
            add_hits(self.hits[board["id"]], ranked, baseline, self.pool, race)
            for metric in PLACE_RATE_METRICS:
                add_place_rate(self.place_hits[board["id"]][metric["id"]], ranked, baseline, metric, race)
        return True

    def finish(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        for row in rows:
            row.update(finalize_hits(self.hits[row["board"]]))
        base = finalize_bucket(self.base)
        rate = base["return_rate"]
        baseline = {
            "board": BASELINE_ID,
            "board_zh": BASELINE_ZH,
            "n_races": base["n_races"],
            "cost": base["cost"],
            "payout": base["payout"],
            "net": base["net"],
            "return_rate": rate,
            "return_rate_pct": None if rate is None else round(rate * 100.0, 2),
            "hits": base["hits"],
            "refunds": base["refunds"],
            "n_valid": base["n_valid"],
            "n_bets": base["n_bets"],
            **finalize_hits(self.base_hits),
        }
        place_rows = []
        for board in self.defs:
            place_rows.append(
                {
                    "board": board["id"],
                    "board_zh": board["label_zh"],
                    "metrics": {
                        metric["id"]: finalize_hits(self.place_hits[board["id"]][metric["id"]])
                        for metric in PLACE_RATE_METRICS
                    },
                }
            )
        return {
            "baseline": baseline,
            "hit_metric": dict(HIT_METRICS[self.pool]),
            "incomplete": self.incomplete,
            "n_incomplete": len(self.incomplete),
            "exclude_incomplete": self.exclude,
            "place_rates": {
                "metrics": [dict(metric) for metric in PLACE_RATE_METRICS],
                "rows": place_rows,
                "baseline": {
                    "board": BASELINE_ID,
                    "board_zh": BASELINE_ZH,
                    "metrics": {
                        metric["id"]: finalize_hits(self.place_base[metric["id"]])
                        for metric in PLACE_RATE_METRICS
                    },
                },
                "hint_zh": PLACE_RATE_HINT_ZH,
            },
        }


def evaluate_checkpoint_returns(
    store: JsonlSnapshotStore,
    results: ResultStore,
    checkpoint_returns: ReturnStore,
    checkpoints: CheckpointBoardStore,
    *,
    label: str,
    pool: str = "WIN",
    date_id: int | None = None,
    date_from: str | date | None = None,
    date_to: str | date | None = None,
    fetch: bool = True,
    force_fetch: bool = False,
    current_only: bool = False,
    exclude_incomplete: bool = False,
) -> dict[str, Any]:
    pool_code = pool if pool in POOLS else "WIN"
    start = date_from if isinstance(date_from, date) else parse_race_date(date_from)
    end = date_to if isinstance(date_to, date) else parse_race_date(date_to)
    date_ids = _history_date_ids(store, checkpoint_returns, date_id)
    if date_id is None:
        date_ids = sorted(set(date_ids) | set(checkpoints.index()))
    buckets = {board["id"]: empty_bucket() for board in CHECKPOINT_BOARD_DEFS}
    tally = _HitTally(CHECKPOINT_BOARD_DEFS, pool_code, exclude_incomplete)
    meetings: list[dict[str, Any]] = []
    unsettled: list[dict[str, Any]] = []
    available_dates: list[str] = []
    legacy: list[dict[str, Any]] = []

    del fetch, force_fetch
    for did in date_ids:
        stored = read_stored_checkpoint_returns(
            store,
            results,
            checkpoint_returns,
            checkpoints,
            did,
            label,
        )
        race_day = parse_race_date(stored.get("race_date"))
        if race_day is not None:
            available_dates.append(race_day.isoformat())
        if not race_date_in_range(race_day, start, end):
            continue
        races = stored.get("races") or {}
        official = (results.load(did) or {}).get("races") or {}
        meeting_unsettled = 0
        meeting_settled = 0
        meeting_legacy = 0
        for key in sorted(races, key=lambda item: int(item) if str(item).isdigit() else 0):
            record = races[key]
            scene = int(record.get("scene_num") or key)
            if not race_is_stored_settled(record):
                meeting_unsettled += 1
                unsettled.append(
                    {
                        "date_id": did,
                        "scene_num": scene,
                        "status_zh": "未結算",
                        "reason_zh": record.get("reason_zh") or "未結算",
                    }
                )
                for board in CHECKPOINT_BOARD_DEFS:
                    buckets[board["id"]]["n_unsettled"] += 1
                continue
            version = record_scoring_version(record)
            if version != SCORING_VERSION:
                legacy.append(
                    {
                        "date_id": did,
                        "scene_num": scene,
                        "scoring_version": version,
                        "label_zh": LEGACY_SCORING_ZH,
                    }
                )
                if current_only:
                    continue
                meeting_legacy += 1
            if not tally.add(did, scene, record, official.get(str(scene))):
                continue
            meeting_settled += 1
            for board in CHECKPOINT_BOARD_DEFS:
                board_row = (record.get("boards") or {}).get(board["id"]) or {}
                if int(board_row.get("n_valid") or 0) > 0:
                    buckets[board["id"]]["n_valid"] += 1
                pool_row = (board_row.get("pools") or {}).get(pool_code) or {}
                if pool_row.get("status") != "settled":
                    continue
                add_settle(buckets[board["id"]], pool_row)
        meetings.append(
            {
                "date_id": did,
                "race_date": stored.get("race_date"),
                "venue_zh": stored.get("venue_zh"),
                "status": stored.get("status") or ("ok" if meeting_settled else "unsettled"),
                "source_url": stored.get("source_url"),
                "fetched_at": stored.get("fetched_at"),
                "fetch_error": stored.get("fetch_error"),
                "stored_races": meeting_settled,
                "settled_races": meeting_settled,
                "unsettled_races": meeting_unsettled,
                "legacy_races": meeting_legacy,
            }
        )

    rows = []
    for board in CHECKPOINT_BOARD_DEFS:
        bucket = finalize_bucket(buckets[board["id"]])
        rate = bucket["return_rate"]
        rows.append(
            {
                "board": board["id"],
                "board_zh": board["label_zh"],
                "positive_only": board["positive_only"],
                "n_races": bucket["n_races"],
                "cost": bucket["cost"],
                "payout": bucket["payout"],
                "net": bucket["net"],
                "return_rate": rate,
                "return_rate_pct": None if rate is None else round(rate * 100.0, 2),
                "hits": bucket["hits"],
                "refunds": bucket["refunds"],
                "n_valid": bucket["n_valid"],
                "n_unsettled": bucket["n_unsettled"],
                "n_bets": bucket["n_bets"],
            }
        )
    rows.sort(
        key=lambda row: (
            row["return_rate"] is None,
            -(row["return_rate"] or 0.0),
            -int(row["n_valid"]),
        )
    )
    node_zh = checkpoint_return_zh(label)
    return {
        "pool": pool_code,
        "pool_zh": POOL_ZH[pool_code],
        "pools": [{"id": code, "label_zh": POOL_ZH[code]} for code in POOLS],
        "unit_stake": UNIT_STAKE,
        "date_id": date_id,
        "date_ids": [m["date_id"] for m in meetings],
        "date_from": None if start is None else start.isoformat(),
        "date_to": None if end is None else end.isoformat(),
        "available_dates": sorted(set(available_dates)),
        "meetings": meetings,
        "rows": rows,
        "unsettled": unsettled,
        "n_unsettled": len(unsettled),
        "scoring_version": SCORING_VERSION,
        "current_only": bool(current_only),
        "legacy_scoring": legacy,
        "n_legacy_scoring": len(legacy),
        **tally.finish(rows),
        "checkpoint": label,
        "checkpoint_zh": node_zh,
        "checkpoints": [
            {"id": item, "label_zh": checkpoint_return_zh(item)} for item in CHECKPOINT_LABELS
        ],
        "hint_zh": (
            "模擬投注回報只列歷史結果，不寫進即時排行。"
            f"落注名單用該場 {node_zh} 檢查點已存的排名。"
            "正分才入選的榜只取正分馬。"
            "獨贏、位置：頭兩位各 $10。連贏、位置Q：頭三位兩兩組合，每注 $10。"
            "派彩用馬會官方金額。未封盤或節點尚未固定的場次標成未結算。"
            "封盤（前1分鐘）的區間資金指數用 T-1 至封盤的區間。"
            "檢查點回報另外保存，不會覆寫封盤（最後一幀）回報。"
            + HIT_HINT_ZH
        ),
        "pick_rule_zh": f"{node_zh} 檢查點排名；獨贏／位置頭兩位；連贏／位置Q頭三位組合",
        "source": "stored_checkpoint_returns",
    }


def evaluate_hypothetical_returns(
    store: JsonlSnapshotStore,
    results: ResultStore,
    returns: ReturnStore,
    *,
    pool: str = "WIN",
    date_id: int | None = None,
    date_from: str | date | None = None,
    date_to: str | date | None = None,
    fetch: bool = True,
    force_fetch: bool = False,
    checkpoint: str | None = None,
    checkpoint_returns: ReturnStore | None = None,
    checkpoints: CheckpointBoardStore | None = None,
    current_only: bool = False,
    exclude_incomplete: bool = False,
) -> dict[str, Any]:
    label = normalize_checkpoint_label(checkpoint)
    if label is not None:
        if checkpoint_returns is None or checkpoints is None:
            raise ValueError("checkpoint returns need checkpoint stores")
        return evaluate_checkpoint_returns(
            store,
            results,
            checkpoint_returns,
            checkpoints,
            label=label,
            pool=pool,
            date_id=date_id,
            date_from=date_from,
            date_to=date_to,
            fetch=fetch,
            force_fetch=force_fetch,
            current_only=current_only,
            exclude_incomplete=exclude_incomplete,
        )
    pool_code = pool if pool in POOLS else "WIN"
    start = date_from if isinstance(date_from, date) else parse_race_date(date_from)
    end = date_to if isinstance(date_to, date) else parse_race_date(date_to)
    date_ids = _history_date_ids(store, returns, date_id)
    buckets = {board["id"]: empty_bucket() for board in BOARD_DEFS}
    tally = _HitTally(BOARD_DEFS, pool_code, exclude_incomplete)
    meetings: list[dict[str, Any]] = []
    unsettled: list[dict[str, Any]] = []
    available_dates: list[str] = []
    legacy: list[dict[str, Any]] = []

    del fetch, force_fetch
    for did in date_ids:
        stored = read_stored_meeting_returns(store, results, returns, did)
        race_day = parse_race_date(stored.get("race_date"))
        if race_day is not None:
            available_dates.append(race_day.isoformat())
        if not race_date_in_range(race_day, start, end):
            continue
        races = stored.get("races") or {}
        official = (results.load(did) or {}).get("races") or {}
        meeting_unsettled = 0
        meeting_settled = 0
        meeting_legacy = 0
        for key in sorted(races, key=lambda item: int(item) if str(item).isdigit() else 0):
            record = races[key]
            scene = int(record.get("scene_num") or key)
            if not race_is_stored_settled(record):
                meeting_unsettled += 1
                unsettled.append(
                    {
                        "date_id": did,
                        "scene_num": scene,
                        "status_zh": "未結算",
                        "reason_zh": record.get("reason_zh") or "未結算",
                    }
                )
                for board in BOARD_DEFS:
                    buckets[board["id"]]["n_unsettled"] += 1
                continue
            version = record_scoring_version(record)
            if version != SCORING_VERSION:
                legacy.append(
                    {
                        "date_id": did,
                        "scene_num": scene,
                        "scoring_version": version,
                        "label_zh": LEGACY_SCORING_ZH,
                    }
                )
                if current_only:
                    continue
                meeting_legacy += 1
            if not tally.add(did, scene, record, official.get(str(scene))):
                continue
            meeting_settled += 1
            for board in BOARD_DEFS:
                board_row = (record.get("boards") or {}).get(board["id"]) or {}
                if int(board_row.get("n_valid") or 0) > 0:
                    buckets[board["id"]]["n_valid"] += 1
                pool_row = (board_row.get("pools") or {}).get(pool_code) or {}
                if pool_row.get("status") != "settled":
                    continue
                add_settle(buckets[board["id"]], pool_row)
        meetings.append(
            {
                "date_id": did,
                "race_date": stored.get("race_date"),
                "venue_zh": stored.get("venue_zh"),
                "status": stored.get("status") or ("ok" if meeting_settled else "unsettled"),
                "source_url": stored.get("source_url"),
                "fetched_at": stored.get("fetched_at"),
                "fetch_error": stored.get("fetch_error"),
                "stored_races": meeting_settled,
                "settled_races": meeting_settled,
                "unsettled_races": meeting_unsettled,
                "legacy_races": meeting_legacy,
            }
        )

    rows = []
    for board in BOARD_DEFS:
        bucket = finalize_bucket(buckets[board["id"]])
        rate = bucket["return_rate"]
        rows.append(
            {
                "board": board["id"],
                "board_zh": board["label_zh"],
                "positive_only": board["positive_only"],
                "n_races": bucket["n_races"],
                "cost": bucket["cost"],
                "payout": bucket["payout"],
                "net": bucket["net"],
                "return_rate": rate,
                "return_rate_pct": None if rate is None else round(rate * 100.0, 2),
                "hits": bucket["hits"],
                "refunds": bucket["refunds"],
                "n_valid": bucket["n_valid"],
                "n_unsettled": bucket["n_unsettled"],
                "n_bets": bucket["n_bets"],
            }
        )
    rows.sort(
        key=lambda row: (
            row["return_rate"] is None,
            -(row["return_rate"] or 0.0),
            -int(row["n_valid"]),
        )
    )
    return {
        "pool": pool_code,
        "pool_zh": POOL_ZH[pool_code],
        "pools": [{"id": code, "label_zh": POOL_ZH[code]} for code in POOLS],
        "unit_stake": UNIT_STAKE,
        "date_id": date_id,
        "date_ids": [m["date_id"] for m in meetings],
        "date_from": None if start is None else start.isoformat(),
        "date_to": None if end is None else end.isoformat(),
        "available_dates": sorted(set(available_dates)),
        "meetings": meetings,
        "rows": rows,
        "unsettled": unsettled,
        "n_unsettled": len(unsettled),
        "scoring_version": SCORING_VERSION,
        "current_only": bool(current_only),
        "legacy_scoring": legacy,
        "n_legacy_scoring": len(legacy),
        **tally.finish(rows),
        "hint_zh": HINT_ZH + HIT_HINT_ZH,
        "pick_rule_zh": "封盤凍結排名；獨贏／位置頭兩位；連贏／位置Q頭三位組合",
        "source": "stored_returns",
        "checkpoint": None,
        "checkpoint_zh": FROZEN_RETURN_ZH,
        "checkpoints": [
            {"id": "", "label_zh": FROZEN_RETURN_ZH},
            *[{"id": item, "label_zh": checkpoint_return_zh(item)} for item in CHECKPOINT_LABELS],
        ],
    }
