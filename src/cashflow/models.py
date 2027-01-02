"""Core snapshot and leaderboard data models."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from enum import Enum
from functools import lru_cache
from typing import Any


class Lifecycle(str, Enum):
    OPEN = "OPEN"
    LATE = "LATE"
    NEAR = "NEAR"
    AT_POST = "AT_POST"
    SEALED = "SEALED"
    CLOSED = "CLOSED"
    SKIP = "SKIP"


@dataclass(frozen=True)
class ComboMoney:
    """Per-horse 連贏 and 位置Q money for one frame. Never written to snapshots."""

    money: dict[str, dict[str, float]]
    pools: dict[str, float]

    @property
    def total(self) -> float:
        return sum(self.pools.values())


@dataclass(frozen=True)
class OddsSnapshot:
    """Immutable odds + pool + lifecycle snapshot for one scene."""

    fetched_at: str
    date_id: int | None
    scene_num: int
    win: dict[str, float]
    pla: dict[str, float]
    pool: dict[str, float]
    scene_status: int | None = None
    focus_type: int | None = None
    time_bar: dict[str, int] = field(default_factory=dict)
    lifecycle: str = Lifecycle.SKIP.value
    stagnant_win_frames: int = 0
    raw_meta: dict[str, Any] = field(default_factory=dict)
    combo: ComboMoney | None = field(default=None, compare=False, repr=False)

    @property
    def pool_win(self) -> float:
        return float(self.pool.get("WIN", 0.0))

    @property
    def pool_pla(self) -> float:
        return float(self.pool.get("PLA", 0.0))

    @property
    def pool_dbl(self) -> float:
        """Saved 孖寶 pool. Missing or unusable values count as 0."""
        raw = self.pool.get("DBL")
        if raw is None or raw == "":
            return 0.0
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return 0.0
        return value if value > 0 else 0.0

    @property
    def pool_win_side(self) -> float:
        """Win-side pool used by money-flow indexes: 獨贏 + 孖寶."""
        return self.pool_win + self.pool_dbl

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self) if self.combo is None else asdict(replace(self, combo=None))
        out.pop("combo", None)
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OddsSnapshot:
        return cls(
            fetched_at=str(data["fetched_at"]),
            date_id=data.get("date_id"),
            scene_num=int(data["scene_num"]),
            win={str(k): float(v) for k, v in (data.get("win") or {}).items()},
            pla={str(k): float(v) for k, v in (data.get("pla") or {}).items()},
            pool={str(k): float(v) for k, v in (data.get("pool") or {}).items()},
            scene_status=data.get("scene_status"),
            focus_type=data.get("focus_type"),
            time_bar={str(k): int(v) for k, v in (data.get("time_bar") or {}).items()},
            lifecycle=str(data.get("lifecycle") or Lifecycle.SKIP.value),
            stagnant_win_frames=int(data.get("stagnant_win_frames") or 0),
            raw_meta=dict(data.get("raw_meta") or {}),
        )


@dataclass
class HorseDelta:
    horse: str
    delta_investment_est: float
    share_of_delta_pool: float | None
    odds_t1: float
    odds_t2: float
    investment_t1: float
    investment_t2: float


@dataclass
class WinAttributionDelta:
    scene_num: int
    t1: str
    t2: str
    pool: str
    delta_pool: float
    lifecycle: str
    horses: list[HorseDelta]
    flags: list[str] = field(default_factory=list)
    consistency_error: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "scene_num": self.scene_num,
            "window": {"t1": self.t1, "t2": self.t2, "kind": "adjacent"},
            "pool": self.pool,
            "delta_pool": self.delta_pool,
            "lifecycle": self.lifecycle,
            "flags": list(self.flags),
            "consistency_error": self.consistency_error,
            "horses": [
                {
                    "horse": h.horse,
                    "delta_investment_est": h.delta_investment_est,
                    "share_of_delta_pool": h.share_of_delta_pool,
                    "odds_t1": h.odds_t1,
                    "odds_t2": h.odds_t2,
                    "investment_t1": h.investment_t1,
                    "investment_t2": h.investment_t2,
                }
                for h in self.horses
            ],
        }


@dataclass
class LeaderboardEntry:
    rank: int
    horse: str
    delta_investment_est: float | None  # combined ranking amount (ΔWIN + w·ΔPLA)
    share_of_delta_pool: float | None
    odds_t1: float | None
    odds_t2: float | None
    confidence: str
    rate_per_sec: float | None = None
    odds_change_pct: float | None = None
    shortened: bool = False
    score: float | None = None
    delta_win: float | None = None
    delta_pla: float | None = None
    delta_combo: float | None = None


@dataclass
class Leaderboard:
    scene_num: int
    lifecycle: str
    window: dict[str, str]
    pool: str
    delta_pool: float
    leaderboard: list[LeaderboardEntry]
    flags: list[str]
    disclaimer: str = (
        "estimated from pool + odds; not official per-horse investment"
    )
    race_state: str | None = None
    message: str | None = None
    delta_pool_win: float | None = None
    delta_pool_pla: float | None = None
    delta_pool_combo: float | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "scene_num": self.scene_num,
            "lifecycle": self.lifecycle,
            "window": self.window,
            "pool": self.pool,
            "delta_pool": self.delta_pool,
            "leaderboard": [
                {
                    "rank": e.rank,
                    "horse": e.horse,
                    "delta_investment_est": (
                        None
                        if e.delta_investment_est is None
                        else round(e.delta_investment_est, 2)
                    ),
                    "delta_win": (
                        None if e.delta_win is None else round(e.delta_win, 2)
                    ),
                    "delta_pla": (
                        None if e.delta_pla is None else round(e.delta_pla, 2)
                    ),
                    **(
                        {}
                        if e.delta_combo is None
                        else {"delta_combo": round(e.delta_combo, 2)}
                    ),
                    "share_of_delta_pool": (
                        None
                        if e.share_of_delta_pool is None
                        else round(e.share_of_delta_pool, 4)
                    ),
                    "odds_t1": e.odds_t1,
                    "odds_t2": e.odds_t2,
                    "confidence": e.confidence,
                    "rate_per_sec": (
                        None
                        if e.rate_per_sec is None
                        else round(e.rate_per_sec, 2)
                    ),
                    "odds_change_pct": (
                        None
                        if e.odds_change_pct is None
                        else round(e.odds_change_pct, 4)
                    ),
                    "shortened": e.shortened,
                    "score": None if e.score is None else round(e.score, 2),
                }
                for e in self.leaderboard
            ],
            "flags": list(self.flags),
            "disclaimer": self.disclaimer,
        }
        if self.delta_pool_win is not None:
            out["delta_pool_win"] = round(self.delta_pool_win, 2)
        if self.delta_pool_pla is not None:
            out["delta_pool_pla"] = round(self.delta_pool_pla, 2)
        if self.delta_pool_combo is not None:
            out["delta_pool_combo"] = round(self.delta_pool_combo, 2)
        if self.race_state:
            out["race_state"] = self.race_state
        if self.message:
            out["message"] = self.message
        return out


@lru_cache(maxsize=65536)
def parse_fetched_at(value: str) -> datetime:
    """Parse ISO-ish timestamps used in snapshots / monitor polls."""
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # Allow space separator
    text = text.replace(" ", "T", 1) if "T" not in text and " " in text else text
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        # Fallback: strip timezone label like " HKT"
        for suffix in (" HKT", " UTC"):
            if text.endswith(suffix):
                return datetime.fromisoformat(text[: -len(suffix)])
        raise
