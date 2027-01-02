"""Late-money inflow leaderboard (ΔWIN + ΔPLA ranking)."""

from __future__ import annotations

from datetime import timedelta

from .attribution import (
    attribute_pla_delta,
    attribute_win_delta,
    span_inflow,
)
from .combo_inflow import ComboSpan, combo_changed, combo_ready
from .models import (
    Leaderboard,
    LeaderboardEntry,
    OddsSnapshot,
    WinAttributionDelta,
    parse_fetched_at,
)
from .ranking import (
    PLA_SCORE_WEIGHT,
    clip_ranked,
    combined_amount,
    field_horses_from_snapshots,
    horse_sort_key,
    ranking_sort_key,
    score_horse,
)
from .ranking import window_seconds as span_seconds
from .sampling import rolling_start_index, rolling_window_sec, scene_post_time
from .seal import effective_lifecycle, resolve_seal, sealed_view

DISCLAIMER = (
    "estimated from WIN+PLA (+QIN+QPL when stored) pool + odds; "
    "not official per-horse investment"
)

DEFAULT_MIN_DELTA_P = 1_000.0
DEFAULT_MIN_ABS_DELTA_I = 500.0
DEFAULT_LARGE_ABS_DELTA_I = 10_000.0
SEALED_STAGNANT_FRAMES = 3
SEALED_WIN_EPS = 1.0


def looks_sealed(snapshots: list[OddsSnapshot], *, n: int = SEALED_STAGNANT_FRAMES) -> bool:
    """True when ``resolve_seal`` confirms 封盤. ``n`` is kept for compatibility."""
    del n
    return resolve_seal(snapshots).sealed


def race_state_for(lifecycle: str | None, snapshots: list[OddsSnapshot]) -> tuple[str, str | None]:
    if lifecycle == "CLOSED" or (snapshots and snapshots[-1].lifecycle == "CLOSED"):
        return "finished", "已完賽"
    if looks_sealed(snapshots) if snapshots else lifecycle == "SEALED":
        return "sealed", "已開賽／已封盤（彩池已靜止）"
    return "open", None


def _merge_flags(*flag_lists: list[str]) -> list[str]:
    out: list[str] = []
    for flags in flag_lists:
        for f in flags:
            if f not in out:
                out.append(f)
    return out


def build_leaderboard_from_delta(
    delta: WinAttributionDelta,
    *,
    pla_delta: WinAttributionDelta | None = None,
    min_abs_delta_i: float = DEFAULT_MIN_ABS_DELTA_I,
    min_delta_p: float = DEFAULT_MIN_DELTA_P,
    top_n: int | None = None,
    include_negative: bool = True,
    pla_weight: float = PLA_SCORE_WEIGHT,
    field_horses: list[str] | None = None,
    combo: tuple[dict[str, float], float] | None = None,
    combo_used: bool = False,
) -> Leaderboard:
    """Rank from adjacent WIN (+ optional PLA) attribution frames.

    Lists every horse in ``field_horses`` (or every attributed horse), including
    zero and negative combined inflow. ``min_abs_delta_i`` / ``include_negative``
    are kept for call-site compatibility and no longer drop field horses.
    """
    del min_abs_delta_i, include_negative
    flags = [f for f in delta.flags if f != "at_post"]
    if "at_post" in delta.flags:
        flags.append("at_post")
    if pla_delta is not None:
        flags = _merge_flags(flags, pla_delta.flags)

    delta_pool_win = delta.delta_pool
    delta_pool_pla = pla_delta.delta_pool if pla_delta is not None else 0.0
    combo_by, delta_pool_combo = combo if combo is not None else ({}, 0.0)
    delta_pool = delta_pool_win + pla_weight * delta_pool_pla + delta_pool_combo

    if abs(delta_pool) < min_delta_p and abs(delta_pool_win) < min_delta_p:
        flags.append("small_delta_pool")

    duration = span_seconds(delta.t1, delta.t2, fallback=5.0)
    win_by = {h.horse: h for h in delta.horses}
    pla_by = {h.horse: h for h in (pla_delta.horses if pla_delta else [])}
    attributed = set(win_by) | set(pla_by) | set(combo_by)
    horses = list(field_horses) if field_horses else sorted(attributed, key=horse_sort_key)
    for horse in sorted(attributed, key=horse_sort_key):
        if horse not in horses:
            horses.append(horse)

    scored = []
    for horse in horses:
        has_amount = horse in attributed
        dw = win_by[horse].delta_investment_est if horse in win_by else (0.0 if has_amount else None)
        dp = pla_by[horse].delta_investment_est if horse in pla_by else (0.0 if has_amount else None)
        dc = combo_by.get(horse, 0.0) if combo_used else None
        combined = (
            combined_amount(
                dw or 0.0, dp or 0.0, pla_weight=pla_weight, delta_combo=dc or 0.0
            )
            if has_amount
            else None
        )
        wh = win_by.get(horse)
        share = (
            (combined / delta_pool)
            if combined is not None and abs(delta_pool) >= 1e-9
            else None
        )
        if combined is None:
            sig = None
        else:
            sig = score_horse(
                delta_i=combined,
                share=share,
                odds_t1=wh.odds_t1 if wh else None,
                odds_t2=wh.odds_t2 if wh else None,
                lifecycle=delta.lifecycle,
                duration_sec=duration,
                board_flags=flags,
            )
        scored.append((horse, combined, dw, dp, dc, share, sig, wh))

    scored.sort(key=lambda x: ranking_sort_key(x[0], x[1]))
    board: list[LeaderboardEntry] = []
    for i, (horse, combined, dw, dp, dc, share, sig, wh) in enumerate(
        clip_ranked(scored, top_n), start=1
    ):
        board.append(
            LeaderboardEntry(
                rank=i,
                horse=horse,
                delta_investment_est=combined,
                share_of_delta_pool=share,
                odds_t1=wh.odds_t1 if wh else None,
                odds_t2=wh.odds_t2 if wh else None,
                confidence=sig.confidence if sig else "ok",
                rate_per_sec=(
                    None if combined is None else combined / max(duration, 1.0)
                ),
                odds_change_pct=sig.odds_change_pct if sig else None,
                shortened=bool(sig.shortened) if sig else False,
                score=combined,
                delta_win=dw,
                delta_pla=dp,
                delta_combo=dc,
            )
        )

    return Leaderboard(
        scene_num=delta.scene_num,
        lifecycle=delta.lifecycle,
        window={"t1": delta.t1, "t2": delta.t2, "kind": "adjacent"},
        pool="WIN+PLA+QIN+QPL" if combo_used else "WIN+PLA",
        delta_pool=delta_pool,
        leaderboard=board,
        flags=flags,
        disclaimer=DISCLAIMER,
        delta_pool_win=delta_pool_win,
        delta_pool_pla=delta_pool_pla,
        delta_pool_combo=delta_pool_combo if combo_used else None,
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
    pool: str = "WIN",
) -> list[WinAttributionDelta]:
    """Pair adjacent snapshots into ΔI frames for WIN or PLA."""
    out: list[WinAttributionDelta] = []
    key = pool.upper()
    if key == "PLA":
        attr = attribute_pla_delta
    elif key == "WIN":
        attr = attribute_win_delta
    else:
        raise ValueError(f"unsupported pool {pool!r}")
    snaps = list(snapshots)
    if skip_sealed:
        snaps, state = sealed_view(snaps)
        anchor = state.anchor_index
        if anchor is not None:
            snaps = snaps[: anchor + 1]
    for t1, t2 in pair_snapshots(snaps):
        d = attr(t1, t2)
        if d is not None:
            out.append(d)
    return out


def _snapshot_pair_changed(t1: OddsSnapshot, t2: OddsSnapshot) -> bool:
    if (
        abs(t2.pool_win - t1.pool_win) >= 1e-9
        or abs(t2.pool_pla - t1.pool_pla) >= 1e-9
    ):
        return True
    return t1.win != t2.win or t1.pla != t2.pla or combo_changed(t1, t2)


def _live_interval(snapshots: list[OddsSnapshot]):
    snaps, state = sealed_view(snapshots)
    if len(snaps) < 2:
        return None
    anchor = state.anchor_index
    end_i = len(snaps) - 1 if anchor is None else anchor
    for i in range(end_i, 0, -1):
        if _snapshot_pair_changed(snaps[i - 1], snaps[i]):
            seconds = rolling_window_sec(snaps[i], scene_post_time(snaps))
            return snaps[rolling_start_index(snaps, i, seconds): i + 1], seconds
    return None


def live_interval_pair(
    snapshots: list[OddsSnapshot],
) -> tuple[OddsSnapshot, OddsSnapshot] | None:
    """Start and end frames of the rolling window behind the live board.

    The window ends at the latest frame whose pools or odds changed, so a newer
    unchanged frame keeps the same ranking. Its length depends on the time to
    post. After 封盤, the search stops at the 封盤 anchor. Returns None when no
    interval has changed yet.
    """
    found = _live_interval(snapshots)
    return None if found is None else (found[0][0], found[0][-1])


def build_live_leaderboard(
    snapshots: list[OddsSnapshot],
    *,
    min_abs_delta_i: float = DEFAULT_MIN_ABS_DELTA_I,
    min_delta_p: float = DEFAULT_MIN_DELTA_P,
    top_n: int | None = None,
    pla_weight: float = PLA_SCORE_WEIGHT,
) -> Leaderboard | None:
    """Rank the full field by inflow across the rolling window."""
    found = _live_interval(snapshots)
    if found is None:
        return None
    window, seconds = found
    t1, t2 = window[0], window[-1]
    combo = ComboSpan()
    for snap in window:
        combo.add(snap)
    combo_used = combo_ready(t1, t2) or combo.used
    win_delta = attribute_win_delta(t1, t2, skip_unchanged=False)
    pla_delta = attribute_pla_delta(t1, t2, skip_unchanged=False)
    if win_delta is None:
        return None
    board = build_leaderboard_from_delta(
        win_delta,
        pla_delta=pla_delta,
        min_abs_delta_i=min_abs_delta_i,
        min_delta_p=min_delta_p,
        top_n=top_n,
        pla_weight=pla_weight,
        field_horses=field_horses_from_snapshots(snapshots),
        combo=(combo.inflow(), combo.pool),
        combo_used=combo_used,
    )
    board.window = {"t1": t1.fetched_at, "t2": t2.fetched_at, "kind": f"rolling_{seconds}s"}
    snaps = sorted(snapshots, key=lambda s: s.fetched_at)
    life = effective_lifecycle(snaps)
    state, message = race_state_for(life, snaps)
    board.lifecycle = life
    board.race_state = state
    board.message = message
    return board


def build_rolling_leaderboard(
    snapshots: list[OddsSnapshot],
    *,
    window_seconds: float = 60.0,
    min_abs_delta_i: float = DEFAULT_MIN_ABS_DELTA_I,
    min_delta_p: float = DEFAULT_MIN_DELTA_P,
    top_n: int | None = None,
    pla_weight: float = PLA_SCORE_WEIGHT,
) -> Leaderboard | None:
    """Accumulate ΔWIN+ΔPLA over the last `window_seconds`; sort by combined amount.

    Lists every horse with usable odds on the latest snapshot, including zero
    and negative combined inflow. ``min_abs_delta_i`` is unused for inclusion.
    """
    del min_abs_delta_i
    if len(snapshots) < 2:
        return None

    snaps, seal = sealed_view(snapshots)
    life = effective_lifecycle(snaps, seal)
    scored_snaps = snaps if seal.anchor_index is None else snaps[: seal.anchor_index + 1]
    if len(scored_snaps) < 2:
        return None

    end = parse_fetched_at(scored_snaps[-1].fetched_at)
    start = end - timedelta(seconds=window_seconds)
    windowed = [s for s in scored_snaps if parse_fetched_at(s.fetched_at) >= start]
    if len(windowed) < 2:
        windowed = scored_snaps[-2:]

    win_deltas = deltas_from_snapshots(windowed, skip_sealed=False, pool="WIN")
    pla_deltas = deltas_from_snapshots(windowed, skip_sealed=False, pool="PLA")
    combo = ComboSpan()
    for snap in windowed:
        combo.add(snap)
    combo_by, delta_pool_combo = combo.inflow(), combo.pool
    combo_used = combo.used
    if not win_deltas and not pla_deltas and not combo_by:
        return None

    win_totals = span_inflow(win_deltas)
    pla_totals = span_inflow(pla_deltas)
    t1, t2 = windowed[0], windowed[-1]
    delta_pool_win = t2.pool_win - t1.pool_win
    delta_pool_pla = t2.pool_pla - t1.pool_pla
    delta_pool = delta_pool_win + pla_weight * delta_pool_pla + delta_pool_combo
    duration = span_seconds(
        t1.fetched_at, t2.fetched_at, fallback=float(window_seconds)
    )

    flags: list[str] = []
    for d in list(win_deltas) + list(pla_deltas):
        for f in d.flags:
            if f == "at_post":
                if "at_post" not in flags:
                    flags.append("at_post")
                continue
            if f not in flags:
                flags.append(f)

    if abs(delta_pool) < min_delta_p and abs(delta_pool_win) < min_delta_p:
        flags.append("small_delta_pool")

    attributed = set(win_totals) | set(pla_totals) | set(combo_by)
    horses = field_horses_from_snapshots(snaps)
    for horse in sorted(attributed, key=horse_sort_key):
        if horse not in horses:
            horses.append(horse)

    scored = []
    for horse in horses:
        has_amount = horse in attributed
        dw = float(win_totals[horse]) if horse in win_totals else (0.0 if has_amount else None)
        dp = float(pla_totals[horse]) if horse in pla_totals else (0.0 if has_amount else None)
        dc = combo_by.get(horse, 0.0) if combo_used else None
        combined = (
            combined_amount(
                dw or 0.0, dp or 0.0, pla_weight=pla_weight, delta_combo=dc or 0.0
            )
            if has_amount
            else None
        )
        share = (
            (combined / delta_pool)
            if combined is not None and abs(delta_pool) >= 1e-9
            else None
        )
        sig = (
            None
            if combined is None
            else score_horse(
                delta_i=combined,
                share=share,
                odds_t1=t1.win.get(horse),
                odds_t2=t2.win.get(horse),
                lifecycle=life,
                duration_sec=duration,
                board_flags=flags,
            )
        )
        scored.append((horse, combined, dw, dp, dc, share, sig))

    scored.sort(key=lambda x: ranking_sort_key(x[0], x[1]))

    board: list[LeaderboardEntry] = []
    for i, (horse, combined, dw, dp, dc, share, sig) in enumerate(
        clip_ranked(scored, top_n), start=1
    ):
        board.append(
            LeaderboardEntry(
                rank=i,
                horse=horse,
                delta_investment_est=combined,
                share_of_delta_pool=share,
                odds_t1=t1.win.get(horse),
                odds_t2=t2.win.get(horse),
                confidence=sig.confidence if sig else "ok",
                rate_per_sec=(
                    None if combined is None else combined / max(duration, 1.0)
                ),
                odds_change_pct=sig.odds_change_pct if sig else None,
                shortened=bool(sig.shortened) if sig else False,
                score=combined,
                delta_win=dw,
                delta_pla=dp,
                delta_combo=dc,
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
        pool="WIN+PLA+QIN+QPL" if combo_used else "WIN+PLA",
        delta_pool=delta_pool,
        leaderboard=board,
        flags=flags,
        disclaimer=DISCLAIMER,
        race_state=state,
        message=message,
        delta_pool_win=delta_pool_win,
        delta_pool_pla=delta_pool_pla,
        delta_pool_combo=delta_pool_combo if combo_used else None,
    )


def format_leaderboard_text(board: Leaderboard) -> str:
    lines = [
        f"臨場大額流入  scene={board.scene_num}  lifecycle={board.lifecycle}",
        f"window={board.window.get('kind')}  {board.window.get('t1')} → {board.window.get('t2')}",
        f"Δ pool = {board.delta_pool:,.0f}  "
        f"(WIN {(board.delta_pool_win if board.delta_pool_win is not None else board.delta_pool):,.0f}"
        f" + PLA {(board.delta_pool_pla if board.delta_pool_pla is not None else 0):,.0f})",
    ]
    if board.message:
        lines.append(board.message)
    if board.flags:
        lines.append("flags: " + ", ".join(board.flags))
    lines.append("-" * 72)
    lines.append(
        f"{'#':>3}  {'馬':>4}  {'合計':>12}  {'ΔWIN':>12}  {'ΔPLA':>12}  "
        f"{'$/s':>10}  {'賠率':>12}  conf"
    )
    for e in board.leaderboard:
        odds = "—"
        if e.odds_t1 is not None and e.odds_t2 is not None:
            odds = f"{e.odds_t1:g}→{e.odds_t2:g}"
        rate = "—" if e.rate_per_sec is None else f"{e.rate_per_sec:,.0f}"
        dw = "—" if e.delta_win is None else f"{e.delta_win:,.0f}"
        dp = "—" if e.delta_pla is None else f"{e.delta_pla:,.0f}"
        total = "—" if e.delta_investment_est is None else f"{e.delta_investment_est:,.0f}"
        lines.append(
            f"{e.rank:>3}  {e.horse:>4}  {total:>12}  "
            f"{dw:>12}  {dp:>12}  {rate:>10}  {odds:>12}  {e.confidence}"
        )
    if not board.leaderboard:
        lines.append("(no horses with usable odds)")
    lines.append("-" * 72)
    lines.append(board.disclaimer)
    return "\n".join(lines)
