"""Minimal j18 HTTP client (stdlib urllib). Live use only — tests mock / use fixtures."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

DEFAULT_BASE = "https://api.j18.hk"
DEFAULT_TIMEOUT = 15.0
USER_AGENT = "cashflow-mvp/0.1 (+research; respectful throttle)"


class J18Client:
    def __init__(
        self,
        base_url: str = DEFAULT_BASE,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        opener: Any = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._opener = opener

    def _get_json(self, path: str) -> dict[str, Any]:
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json,text/plain"},
        )
        open_fn = self._opener.open if self._opener else urllib.request.urlopen
        try:
            with open_fn(req, timeout=self.timeout) as resp:
                body = resp.read()
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"HTTP {exc.code} for {url}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"network error for {url}: {exc}") from exc

        text = body.decode("utf-8", errors="replace")
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"non-JSON response from {url}") from exc

    def fetch_odds(self, scene_num: int) -> dict[str, Any]:
        return self._get_json(f"/calculate/v1/odds?scene_num={int(scene_num)}")

    def fetch_rank(self, scene_num: int) -> dict[str, Any]:
        return self._get_json(
            f"/api/v2/rank_position/list_v1?scene_num={int(scene_num)}"
        )

    def fetch_timely(self) -> dict[str, Any]:
        return self._get_json("/delay/timely.txt")

    def fetch_helper(self, *, all_races: bool = True) -> dict[str, Any]:
        """Race-day helper (titles include post times). Prefer all=1 for schedule."""
        q = "all=1" if all_races else "all=0"
        return self._get_json(f"/calculate/v1/tool/helper?{q}")
