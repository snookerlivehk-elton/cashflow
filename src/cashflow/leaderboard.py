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

DISCLAIMER = "estimated from pool + odds; not official per-horse investment"

DEFAULT_MIN_DELTA_P = 1_000.0
DEFAULT_MIN_ABS_DELTA_I = 500.0
DEFAULT_LARGE_ABS_DELTA_I = 10_000.0


def confidence_for(flags: list[str], delta_i: float) -> str:
    if "field_changed" in flags or "odds_lag" in flags:
        return "low"
    if "sealed" in flags:
        return "stale"
    if "at_post" in flags:
        return "caution"
    if abs(delta_i) >= DEFAULT_LARGE_ABS_DELTA_I:
        return "ok"
    return "ok"


def build_leaderboard_from_delta(
    delta: WinAttributionDelta,
    *,
    min_abs_delta_i: float = DEFAULT_MIN_ABS_DELTA_I,
    min_delta_p: float = DEFAULT_MIN_DELTA_P,
    top_n: int = 12,
    include_negative: bool = False,
) -> Leaderboard:
    flags = list(delta.flags)
    entries_src = delta.horses

    if abs(delta.delta_pool) < min_delta_p:
        flags.append("small_delta_pool")

    ranked = []
    for h in entries_src:
        if abs(h.delta_investment_est) < min_abs_delta_i:
            continue
        if not include_negative and h.delta_investment_est <= 0:
            continue
        ranked.append(h)

    ranked.sort(key=lambda h: h.delta_investment_est, reverse=True)
    board: list[LeaderboardEntry] = []
    for i, h in enumerate(ranked[:top_n], start=1):
        board.append(
            LeaderboardEntry(
                rank=i,
                horse=h.horse,
                delta_investment_est=h.delta_investment_est,
                share_of_delta_pool=h.share_of_delta_pool,
                odds_t1=h.odds_t1,
                odds_t2=h.odds_t2,
                confidence=confidence_for(flags, h.delta_investment_est),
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

    When skip_sealed=True, only SEALED/CLOSED frames are dropped (SKIP/OPEN/… still
    rank — older code used should_attribute() and wrongly skipped SKIP).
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
    """Accumulate ΔI over the last `window_seconds` ending at the latest snapshot."""
    if len(snapshots) < 2:
        return None

    snaps = sorted(snapshots, key=lambda s: s.fetched_at)
    end = parse_fetched_at(snaps[-1].fetched_at)
    start = end - timedelta(seconds=window_seconds)
    windowed = [s for s in snaps if parse_fetched_at(s.fetched_at) >= start]
    if len(windowed) < 2:
        windowed = snaps[-2:]

    deltas = deltas_from_snapshots(windowed, skip_sealed=True)
    if not deltas:
        return None

    totals = accumulate_deltas(deltas, drop_flagged=True)
    # Reconstruct odds from first/last in window for display
    t1, t2 = windowed[0], windowed[-1]
    delta_pool = t2.pool_win - t1.pool_win
    flags: list[str] = []
    for d in deltas:
        for f in d.flags:
            if f not in flags:
                flags.append(f)

    if abs(delta_pool) < min_delta_p:
        flags.append("small_delta_pool")

    items = [
        (horse, di)
        for horse, di in totals.items()
        if abs(di) >= min_abs_delta_i and di > 0
    ]
    items.sort(key=lambda x: x[1], reverse=True)

    board: list[LeaderboardEntry] = []
    for i, (horse, di) in enumerate(items[:top_n], start=1):
        share = (di / delta_pool) if abs(delta_pool) >= 1e-9 else None
        board.append(
            LeaderboardEntry(
                rank=i,
                horse=horse,
                delta_investment_est=di,
                share_of_delta_pool=share,
                odds_t1=t1.win.get(horse),
                odds_t2=t2.win.get(horse),
                confidence=confidence_for(flags, di),
            )
        )

    return Leaderboard(
        scene_num=t2.scene_num,
        lifecycle=t2.lifecycle,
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
    )


def format_leaderboard_text(board: Leaderboard) -> str:
    lines = [
        f"臨場大額流入  scene={board.scene_num}  lifecycle={board.lifecycle}",
        f"window={board.window.get('kind')}  {board.window.get('t1')} → {board.window.get('t2')}",
        f"Δ pool.WIN = {board.delta_pool:,.0f}",
    ]
    if board.flags:
        lines.append("flags: " + ", ".join(board.flags))
    lines.append("-" * 60)
    lines.append(
        f"{'#':>3}  {'馬':>4}  {'估計流入':>14}  {'佔ΔP':>8}  {'賠率':>12}  conf"
    )
    for e in board.leaderboard:
        share = "—" if e.share_of_delta_pool is None else f"{e.share_of_delta_pool:.1%}"
        odds = "—"
        if e.odds_t1 is not None and e.odds_t2 is not None:
            odds = f"{e.odds_t1:g}→{e.odds_t2:g}"
        lines.append(
            f"{e.rank:>3}  {e.horse:>4}  {e.delta_investment_est:>14,.0f}  {share:>8}  {odds:>12}  {e.confidence}"
        )
    if not board.leaderboard:
        lines.append("(no horses above threshold)")
    lines.append("-" * 60)
    lines.append(board.disclaimer)
    return "\n".join(lines)
