"""Minimal j18 HTTP client (stdlib urllib). Live use only — tests mock / use fixtures."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

DEFAULT_BASE = "https://api.j18.hk"
DEFAULT_TIMEOUT = 15.0
USER_AGENT = "cashflow-mvp/0.1 (+research; respectful throttle)"


class RateLimited(RuntimeError):
    """HTTP 429. ``retry_after`` is in seconds, or None when not given."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, (when - datetime.now(tz=timezone.utc)).total_seconds())
    except (TypeError, ValueError, IndexError):
        return None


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
        self._local = threading.local()
        self._opener = opener

    def set_timeout(self, seconds: float | None) -> None:
        """Limit for the next requests made from this thread."""
        self._local.timeout = seconds

    def _get_json(self, path: str, timeout: float | None = None) -> dict[str, Any]:
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json,text/plain"},
        )
        limit = timeout or getattr(self._local, "timeout", None) or self.timeout
        deadline = time.monotonic() + limit
        open_fn = self._opener.open if self._opener else urllib.request.urlopen
        try:
            with open_fn(req, timeout=limit) as resp:
                # urllib's timeout covers each read; also bound the whole body.
                chunks = []
                while True:
                    chunk = resp.read1(65536)
                    if not chunk:
                        break
                    chunks.append(chunk)
                    if time.monotonic() > deadline:
                        raise TimeoutError(f"timed out after {limit:g}s for {url}")
                if getattr(resp, "length", None):
                    raise ConnectionError(f"incomplete response from {url}")
                body = b"".join(chunks)
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                header = exc.headers.get("Retry-After") if exc.headers else None
                raise RateLimited(f"HTTP 429 for {url}", parse_retry_after(header)) from exc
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
        return self._get_json(f"/calculate/v1/tool/helper?{q}", self.timeout)
