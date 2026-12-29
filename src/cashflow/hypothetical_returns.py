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
from datetime import date, datetime
from functools import wraps
from itertools import combinations
from typing import Any, Iterable, Mapping

from .anomalies import build_anomaly_boards
from .consensus import consensus_from_boards
from .checkpoint_stats import (
    CHECKPOINT_LABELS,
    checkpoint_return_zh,
    label_zh,
    normalize_checkpoint_label,
    pick_list_from_stat_boards,
)
from .checkpoint_store import CheckpointBoardStore, ensure_checkpoints_for_scene
from .checkpoints import SEALED_LABEL, build_checkpoint_board, frame_by_label
from .hkjc_results import combo_key, fetch_and_parse_meeting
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
from .seal import is_legacy_tail, mark_recording_ended, resolve_seal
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
        "label_zh": "賠率縮短指數",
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
        "label_zh": "賠率縮短指數",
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
    "正分才入選的榜只取正分馬。"
    "獨贏、位置：頭兩位各 $10。連贏、位置Q：頭三位兩兩組合，每注 $10。"
    "不足則按實際注數。派彩用馬會官方 WIN、PLACE、QUINELLA、QUINELLA PLACE，"
    "金額已是 $10 一注。未中該注派彩 0，成本照計。"
    "沒有命中的已結算場次也計入成本與場次，不只統計有中的場次。"
    "該池沒有派彩則該場該池跳過。"
    "期間累計回報＝期間內淨回報合計。累計回報率＝期間內淨回報合計／成本合計。"
    "未中成本照扣，累計回報和累計回報率可以是負數。"
    "取不到賽果或派彩的場次標成未結算，不編造。"
    "每場、每榜、每個彩池結算後寫入已存結果，歷史列表讀這份紀錄。"
    "已結算的場次重新整理後仍保留。"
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
    for ticket in tickets:
        key = combo_key(ticket)
        if key is None:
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
        "return_rate": None,
    }


def add_settle(bucket: dict[str, Any], settled: Mapping[str, Any]) -> None:
    bucket["n_races"] += 1
    bucket["n_bets"] += int(settled["n_bets"])
    bucket["cost"] += float(settled["cost"])
    bucket["payout"] += float(settled["payout"])
    bucket["hits"] += int(settled["hits"])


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


@_serialized
def ensure_meeting_results(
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
        scene: mark_recording_ended(snaps)
        if snaps and is_legacy_tail(snaps[-1]) and not resolve_seal(snaps).sealed
        else snaps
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
    settled = settle_pool_bet(ranked, pool, indexed)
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
        "return_rate": settled["return_rate"],
    }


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
) -> dict[str, Any]:
    """Settle newly ready races and keep previously stored settlements."""
    stored = returns.load(date_id) or {
        "date_id": int(date_id),
        "races": {},
    }
    stored_races = dict(stored.get("races") or {})
    meeting = ensure_meeting_results(
        store, results, date_id, fetch=fetch, force=force_fetch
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


def parse_race_date(raw: Any) -> date | None:
    if raw is None:
        return None
    text = str(raw).strip().replace("/", "-")
    if not text:
        return None
    try:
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
            race_is_stored_settled(existing) and not _missing_checkpoint_return_boards(existing)
        ):
            board = checkpoints.load(scene, date_id=date_id)
            sealed = bool(board and board.sealed)
        locked = bool(board and board.sealed and board.stat_boards_locked)
        frame = frame_by_label(board, label) if board is not None else None
        ranks = None
        if sealed and locked and frame is not None and race_result_ready(race):
            ranks = checkpoint_board_ranks(
                frame.stat_boards,
                interval_leaderboard=frame.leaderboard,
            )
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
) -> dict[str, Any]:
    pool_code = pool if pool in POOLS else "WIN"
    start = date_from if isinstance(date_from, date) else parse_race_date(date_from)
    end = date_to if isinstance(date_to, date) else parse_race_date(date_to)
    date_ids = _history_date_ids(store, checkpoint_returns, date_id)
    if date_id is None:
        date_ids = sorted(set(date_ids) | set(checkpoints.index()))
    buckets = {board["id"]: empty_bucket() for board in CHECKPOINT_BOARD_DEFS}
    meetings: list[dict[str, Any]] = []
    unsettled: list[dict[str, Any]] = []
    available_dates: list[str] = []
    legacy: list[dict[str, Any]] = []

    for did in date_ids:
        stored = settle_and_store_checkpoint_meeting(
            store,
            results,
            checkpoint_returns,
            checkpoints,
            did,
            label,
            fetch=fetch,
            force_fetch=force_fetch,
        )
        race_day = parse_race_date(stored.get("race_date"))
        if race_day is not None:
            available_dates.append(race_day.isoformat())
        if not race_date_in_range(race_day, start, end):
            continue
        races = stored.get("races") or {}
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
            "檢查點回報另外保存，不會覆寫封盤回報。"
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
        )
    pool_code = pool if pool in POOLS else "WIN"
    start = date_from if isinstance(date_from, date) else parse_race_date(date_from)
    end = date_to if isinstance(date_to, date) else parse_race_date(date_to)
    date_ids = _history_date_ids(store, returns, date_id)
    buckets = {board["id"]: empty_bucket() for board in BOARD_DEFS}
    meetings: list[dict[str, Any]] = []
    unsettled: list[dict[str, Any]] = []
    available_dates: list[str] = []
    legacy: list[dict[str, Any]] = []

    for did in date_ids:
        stored = settle_and_store_meeting(
            store,
            results,
            returns,
            did,
            fetch=fetch,
            force_fetch=force_fetch,
        )
        race_day = parse_race_date(stored.get("race_date"))
        if race_day is not None:
            available_dates.append(race_day.isoformat())
        if not race_date_in_range(race_day, start, end):
            continue
        races = stored.get("races") or {}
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
        "hint_zh": HINT_ZH,
        "pick_rule_zh": "封盤凍結排名；獨贏／位置頭兩位；連贏／位置Q頭三位組合",
        "source": "stored_returns",
        "checkpoint": None,
        "checkpoint_zh": "封盤",
        "checkpoints": [
            {"id": "", "label_zh": "封盤"},
            *[{"id": item, "label_zh": checkpoint_return_zh(item)} for item in CHECKPOINT_LABELS],
        ],
    }
