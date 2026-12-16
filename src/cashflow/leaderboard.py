"""Late-money inflow leaderboard (moneyflow007-style ranking)."""

from __future__ import annotations

from datetime import timedelta

from .attribution import accumulate_deltas, attribute_win_delta
from .models import (
    Leaderboard,
    LeaderboardEntry,
    OddsSnapshot,
    WinAttributionDelta,
    parse_fetched_at,
)
from .ranking import score_horse
from .ranking import window_seconds as span_seconds

DISCLAIMER = "estimated from pool + odds; not official per-horse investment"

DEFAULT_MIN_DELTA_P = 1_000.0
DEFAULT_MIN_ABS_DELTA_I = 500.0
DEFAULT_LARGE_ABS_DELTA_I = 10_000.0
SEALED_STAGNANT_FRAMES = 3
SEALED_WIN_EPS = 1.0


def looks_sealed(snapshots: list[OddsSnapshot], *, n: int = SEALED_STAGNANT_FRAMES) -> bool:
    """True when ever AT_POST/type≥5 and last n consecutive ΔWIN≈0."""
    if len(snapshots) < n + 1:
        return False
    ever_post = any(
        (s.scene_status is not None and s.scene_status >= 5)
        or s.lifecycle in {"AT_POST", "SEALED"}
        for s in snapshots
    )
    if not ever_post:
        return False
    recent = snapshots[-(n + 1) :]
    for a, b in zip(recent, recent[1:]):
        if abs(b.pool_win - a.pool_win) >= SEALED_WIN_EPS:
            return False
    return True


def race_state_for(lifecycle: str | None, snapshots: list[OddsSnapshot]) -> tuple[str, str | None]:
    if lifecycle == "CLOSED" or (snapshots and snapshots[-1].lifecycle == "CLOSED"):
        return "finished", "已完賽"
    if lifecycle == "SEALED" or looks_sealed(snapshots):
        return "sealed", "已開賽／已封盤（彩池已靜止）"
    return "open", None


def build_leaderboard_from_delta(
    delta: WinAttributionDelta,
    *,
    min_abs_delta_i: float = DEFAULT_MIN_ABS_DELTA_I,
    min_delta_p: float = DEFAULT_MIN_DELTA_P,
    top_n: int = 12,
    include_negative: bool = False,
) -> Leaderboard:
    flags = [f for f in delta.flags if f != "at_post"]
    # Keep at_post as board-level context only
    if "at_post" in delta.flags:
        flags.append("at_post")

    if abs(delta.delta_pool) < min_delta_p:
        flags.append("small_delta_pool")

    duration = span_seconds(delta.t1, delta.t2, fallback=5.0)
    scored = []
    for h in delta.horses:
        if abs(h.delta_investment_est) < min_abs_delta_i:
            continue
        if not include_negative and h.delta_investment_est <= 0:
            continue
        sig = score_horse(
            delta_i=h.delta_investment_est,
            share=h.share_of_delta_pool,
            odds_t1=h.odds_t1,
            odds_t2=h.odds_t2,
            lifecycle=delta.lifecycle,
            duration_sec=duration,
            board_flags=flags,
        )
        scored.append((h, sig))

    scored.sort(key=lambda x: x[1].score, reverse=True)
    board: list[LeaderboardEntry] = []
    for i, (h, sig) in enumerate(scored[:top_n], start=1):
        board.append(
            LeaderboardEntry(
                rank=i,
                horse=h.horse,
                delta_investment_est=h.delta_investment_est,
                share_of_delta_pool=h.share_of_delta_pool,
                odds_t1=h.odds_t1,
                odds_t2=h.odds_t2,
                confidence=sig.confidence,
                rate_per_sec=sig.rate_per_sec,
                odds_change_pct=sig.odds_change_pct,
                shortened=sig.shortened,
                score=sig.score,
            )
        )

    return Leaderboard(
        scene_num=delta.scene_num,
        lifecycle=delta.lifecycle,
        window={"t1": delta.t1, "t2": delta.t2, "kind": "adjacent"},
        pool=delta.pool,
        delta_pool=delta.delta_pool,
        leaderboard=board,
        flags=flags,
        disclaimer=DISCLAIMER,
    )


def pair_snapshots(snapshots: list[OddsSnapshot]) -> list[tuple[OddsSnapshot, OddsSnapshot]]:
    pairs: list[tuple[OddsSnapshot, OddsSnapshot]] = []
    for a, b in zip(snapshots, snapshots[1:]):
        pairs.append((a, b))
    return pairs


def deltas_from_snapshots(
    snapshots: list[OddsSnapshot],
    *,
    skip_sealed: bool = True,
) -> list[WinAttributionDelta]:
    """Pair adjacent snapshots into ΔI frames.

    When skip_sealed=True, only SEALED/CLOSED frames are dropped.
    """
    out: list[WinAttributionDelta] = []
    for t1, t2 in pair_snapshots(snapshots):
        if skip_sealed and t2.lifecycle in {"SEALED", "CLOSED"}:
            continue
        d = attribute_win_delta(t1, t2)
        if d is not None:
            out.append(d)
    return out


def build_rolling_leaderboard(
    snapshots: list[OddsSnapshot],
    *,
    window_seconds: float = 60.0,
    min_abs_delta_i: float = DEFAULT_MIN_ABS_DELTA_I,
    min_delta_p: float = DEFAULT_MIN_DELTA_P,
    top_n: int = 12,
) -> Leaderboard | None:
    """Accumulate ΔI over the last `window_seconds`, score like moneyflow007."""
    if len(snapshots) < 2:
        return None

    snaps = sorted(snapshots, key=lambda s: s.fetched_at)
    # Promote sealed detection onto the view lifecycle
    life = snaps[-1].lifecycle
    if looks_sealed(snaps) and life not in {"CLOSED"}:
        life = "SEALED"

    end = parse_fetched_at(snaps[-1].fetched_at)
    start = end - timedelta(seconds=window_seconds)
    windowed = [s for s in snaps if parse_fetched_at(s.fetched_at) >= start]
    if len(windowed) < 2:
        windowed = snaps[-2:]

    # Include AT_POST frames; only skip sealed/closed for attribution pairs
    rank_snaps = [
        s
        for s in windowed
        if s.lifecycle not in {"SEALED", "CLOSED"} or s is windowed[-1]
    ]
    if len(rank_snaps) < 2:
        rank_snaps = windowed

    deltas = deltas_from_snapshots(rank_snaps, skip_sealed=True)
    if not deltas:
        return None

    # Keep at_post frames in the sum (drop only bad data)
    totals = accumulate_deltas(deltas, drop_flagged=True)
    t1, t2 = windowed[0], windowed[-1]
    delta_pool = t2.pool_win - t1.pool_win
    duration = span_seconds(
        t1.fetched_at, t2.fetched_at, fallback=float(window_seconds)
    )

    flags: list[str] = []
    for d in deltas:
        for f in d.flags:
            if f == "at_post":
                if "at_post" not in flags:
                    flags.append("at_post")
                continue
            if f not in flags:
                flags.append(f)

    if abs(delta_pool) < min_delta_p:
        flags.append("small_delta_pool")

    scored = []
    for horse, di in totals.items():
        if abs(di) < min_abs_delta_i or di <= 0:
            continue
        share = (di / delta_pool) if abs(delta_pool) >= 1e-9 else None
        sig = score_horse(
            delta_i=di,
            share=share,
            odds_t1=t1.win.get(horse),
            odds_t2=t2.win.get(horse),
            lifecycle=life,
            duration_sec=duration,
            board_flags=flags,
        )
        scored.append((horse, di, share, sig))

    scored.sort(key=lambda x: x[3].score, reverse=True)

    board: list[LeaderboardEntry] = []
    for i, (horse, di, share, sig) in enumerate(scored[:top_n], start=1):
        board.append(
            LeaderboardEntry(
                rank=i,
                horse=horse,
                delta_investment_est=di,
                share_of_delta_pool=share,
                odds_t1=t1.win.get(horse),
                odds_t2=t2.win.get(horse),
                confidence=sig.confidence,
                rate_per_sec=sig.rate_per_sec,
                odds_change_pct=sig.odds_change_pct,
                shortened=sig.shortened,
                score=sig.score,
            )
        )

    state, message = race_state_for(life, snaps)
    return Leaderboard(
        scene_num=t2.scene_num,
        lifecycle=life,
        window={
            "t1": t1.fetched_at,
            "t2": t2.fetched_at,
            "kind": f"rolling_{int(window_seconds)}s",
        },
        pool="WIN",
        delta_pool=delta_pool,
        leaderboard=board,
        flags=flags,
        disclaimer=DISCLAIMER,
        race_state=state,
        message=message,
    )


def format_leaderboard_text(board: Leaderboard) -> str:
    lines = [
        f"臨場大額流入  scene={board.scene_num}  lifecycle={board.lifecycle}",
        f"window={board.window.get('kind')}  {board.window.get('t1')} → {board.window.get('t2')}",
        f"Δ pool.WIN = {board.delta_pool:,.0f}",
    ]
    if board.message:
        lines.append(board.message)
    if board.flags:
        lines.append("flags: " + ", ".join(board.flags))
    lines.append("-" * 60)
    lines.append(
        f"{'#':>3}  {'馬':>4}  {'估計流入':>14}  {'$/s':>10}  {'佔ΔP':>8}  {'賠率':>12}  conf"
    )
    for e in board.leaderboard:
        share = "—" if e.share_of_delta_pool is None else f"{e.share_of_delta_pool:.1%}"
        odds = "—"
        if e.odds_t1 is not None and e.odds_t2 is not None:
            odds = f"{e.odds_t1:g}→{e.odds_t2:g}"
        rate = "—" if e.rate_per_sec is None else f"{e.rate_per_sec:,.0f}"
        lines.append(
            f"{e.rank:>3}  {e.horse:>4}  {e.delta_investment_est:>14,.0f}  {rate:>10}  {share:>8}  {odds:>12}  {e.confidence}"
        )
    if not board.leaderboard:
        lines.append("(no horses above threshold)")
    lines.append("-" * 60)
    lines.append(board.disclaimer)
    return "\n".join(lines)
