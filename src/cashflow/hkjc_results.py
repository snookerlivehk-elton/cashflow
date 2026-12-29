"""Fetch and parse HKJC public race-result pages.

Cashflow snapshots have no finish order or official dividends. Settled
hypothetical returns read 名次 and WIN / PLACE / QUINELLA / QUINELLA PLACE
from the public Results All page, then store the parsed meeting for replay.
Missing races stay missing; nothing is invented.
"""

from __future__ import annotations

import html as html_lib
import re
from datetime import date, datetime
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .parse import HKT

RESULTS_ALL_URL = (
    "https://racing.hkjc.com/zh-hk/local/information/resultsall?RaceDate={race_date}"
)
USER_AGENT = "Mozilla/5.0 (compatible; cashflow-results/1.0)"
FETCH_TIMEOUT_SEC = 25.0

POOL_ZH_TO_CODE = {
    "獨贏": "WIN",
    "位置": "PLACE",
    "連贏": "QUINELLA",
    "位置Q": "QUINELLA PLACE",
}
KEEP_POOLS = frozenset(POOL_ZH_TO_CODE.values())

_RACE_SPLIT_RE = re.compile(
    r'<div class="bg_blue color_w f_fs13 font_wb">第\s*(\d+)\s*場</div>'
)
_TAG_RE = re.compile(r"<[^>]+>")
_DATE_RE = re.compile(r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
_PLACE_RE = re.compile(r"^(\d+)")
_HORSE_RE = re.compile(r"^(\d+)")
_DIV_TABLE_RE = re.compile(
    r"派彩\s*\(HK\$\).*?<tbody>(.*?)</tbody>",
    re.S,
)
_RESULT_TABLE_RE = re.compile(
    r'<table[^>]*class="[^"]*\bresult\b[^"]*"[^>]*>(.*?)</table>',
    re.S,
)
_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
_CELL_RE = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.S)


def results_all_url(race_date: date | str) -> str:
    if isinstance(race_date, date):
        stamp = race_date.strftime("%Y/%m/%d")
    else:
        stamp = str(race_date).replace("-", "/")
    return RESULTS_ALL_URL.format(race_date=stamp)


def fetch_results_html(race_date: date | str, *, timeout: float = FETCH_TIMEOUT_SEC) -> str:
    """Download the public Results All HTML for one local race date."""
    url = results_all_url(race_date)
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            charset = resp.headers.get_content_charset() or "utf-8"
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"HKJC results fetch failed for {race_date}: {exc}") from exc
    return raw.decode(charset, errors="replace")


def _text(fragment: str) -> str:
    text = _TAG_RE.sub("", fragment)
    return html_lib.unescape(text).replace("\xa0", " ").strip()


def _parse_amount(raw: str) -> float | None:
    text = (raw or "").replace(",", "").replace("$", "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def combo_key(raw: str) -> str | None:
    """Normalize a horse or unordered pair. ``7,13`` and ``13,7`` match."""
    parts = [
        p.strip()
        for p in str(raw).replace("，", ",").replace(" ", "").split(",")
        if p.strip()
    ]
    if not parts:
        return None
    horses: list[str] = []
    for part in parts:
        m = _HORSE_RE.match(part)
        if not m:
            return None
        horses.append(m.group(1))
    if len(horses) == 1:
        return horses[0]
    horses.sort(key=lambda h: (int(h), h))
    return ",".join(horses)


def parse_meeting_meta(html: str) -> dict[str, Any]:
    venue = None
    if "沙田" in html:
        venue = "沙田"
    elif "跑馬地" in html:
        venue = "跑馬地"
    race_date = None
    m = _DATE_RE.search(html)
    if m:
        try:
            race_date = date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            race_date = None
    return {"race_date": race_date, "venue_zh": venue}


def _parse_finish(chunk: str) -> list[dict[str, Any]]:
    table = _RESULT_TABLE_RE.search(chunk)
    if not table:
        return []
    finishes: list[dict[str, Any]] = []
    for row in _ROW_RE.findall(table.group(1)):
        cells = [_text(c) for c in _CELL_RE.findall(row)]
        if len(cells) < 2:
            continue
        if cells[0] in {"名次", ""}:
            continue
        place_m = _PLACE_RE.match(cells[0].replace(" ", ""))
        horse_m = _HORSE_RE.match(cells[1].replace(" ", ""))
        if not place_m or not horse_m:
            continue
        finishes.append(
            {
                "place": int(place_m.group(1)),
                "horse": horse_m.group(1),
                "place_zh": cells[0],
            }
        )
    return finishes


def _parse_dividends(chunk: str) -> dict[str, list[dict[str, Any]]]:
    table = _DIV_TABLE_RE.search(chunk)
    if not table:
        return {}
    pools: dict[str, list[dict[str, Any]]] = {}
    current: str | None = None
    for row in _ROW_RE.findall(table.group(1)):
        cells = [_text(c) for c in _CELL_RE.findall(row)]
        cells = [c for c in cells if c]
        if not cells:
            continue
        if cells[0] in POOL_ZH_TO_CODE or cells[0] in {
            "二重彩",
            "三重彩",
            "單T",
            "四連環",
            "四重彩",
            "孖寶",
            "三寶",
        }:
            zh = cells[0]
            current = POOL_ZH_TO_CODE.get(zh)
            combo_raw = cells[1] if len(cells) > 1 else ""
            amount_raw = cells[2] if len(cells) > 2 else ""
        else:
            combo_raw = cells[0]
            amount_raw = cells[1] if len(cells) > 1 else ""
        if current not in KEEP_POOLS:
            continue
        combo = combo_key(combo_raw)
        amount = _parse_amount(amount_raw)
        if combo is None or amount is None:
            continue
        pools.setdefault(current, []).append(
            {"combo": combo, "amount": amount, "pool_zh": next(
                zh for zh, code in POOL_ZH_TO_CODE.items() if code == current
            )}
        )
    return pools


def parse_results_all(html: str) -> dict[str, Any]:
    """Parse one Results All HTML page into per-race finish + four-pool dividends."""
    meta = parse_meeting_meta(html)
    races: dict[str, Any] = {}
    parts = _RACE_SPLIT_RE.split(html)
    # parts: preamble, scene, chunk, scene, chunk, ...
    for i in range(1, len(parts), 2):
        try:
            scene_num = int(parts[i])
        except (TypeError, ValueError):
            continue
        chunk = parts[i + 1] if i + 1 < len(parts) else ""
        finish = _parse_finish(chunk)
        payouts = _parse_dividends(chunk)
        if not finish and not payouts:
            continue
        races[str(scene_num)] = {
            "scene_num": scene_num,
            "finish": finish,
            "payouts": payouts,
            "settled": bool(finish) and bool(payouts),
        }
    return {
        "race_date": meta.get("race_date"),
        "venue_zh": meta.get("venue_zh"),
        "races": races,
        "race_count": len(races),
    }


def fetch_and_parse_meeting(race_date: date | str) -> dict[str, Any]:
    html = fetch_results_html(race_date)
    parsed = parse_results_all(html)
    parsed["source_url"] = results_all_url(race_date)
    parsed["fetched_at"] = datetime.now(tz=HKT).isoformat(timespec="seconds")
    if parsed.get("race_date") is None:
        if isinstance(race_date, date):
            parsed["race_date"] = race_date.isoformat()
        else:
            parsed["race_date"] = str(race_date).replace("/", "-")
    return parsed


LOCAL_RESULTS_URL = (
    "https://racing.hkjc.com/zh-hk/local/information/localresults"
    "?racedate={race_date}&Racecourse={course}&RaceNo={scene}"
)
COURSE_CODES = {"沙田": "ST", "跑馬地": "HV"}
WITHDRAWN_CODES = frozenset({"WV", "WV-A", "WX", "WX-A", "WXNR"})
_TABLE_RE = re.compile(r"<table[^>]*>(.*?)</table>", re.S)


def local_results_url(race_date: date | str, venue_zh: str | None, scene: int) -> str | None:
    course = COURSE_CODES.get(venue_zh or "")
    if course is None:
        return None
    stamp = race_date.strftime("%Y/%m/%d") if isinstance(race_date, date) else str(race_date).replace("-", "/")
    return LOCAL_RESULTS_URL.format(race_date=stamp, course=course, scene=int(scene))


def parse_local_results(html: str) -> list[dict[str, Any]]:
    """Runners of one race page: finish text, official WIN odds and form fields."""
    for table in _TABLE_RE.findall(html):
        rows = _ROW_RE.findall(table)
        if not rows:
            continue
        header = [re.sub(r"\s+", "", _text(c)) for c in _CELL_RE.findall(rows[0])]
        if "名次" not in header or "馬號" not in header or "獨贏賠率" not in header:
            continue
        col = {name: i for i, name in enumerate(header)}
        runners: list[dict[str, Any]] = []
        for row in rows[1:]:
            cells = [re.sub(r"\s+", " ", _text(c)) for c in _CELL_RE.findall(row)]
            if len(cells) < len(header):
                continue

            def cell(name: str) -> str:
                i = col.get(name)
                return "" if i is None else cells[i]

            horse = _HORSE_RE.match(cell("馬號"))
            if not horse:
                continue
            runners.append(
                {
                    "horse": horse.group(1),
                    "place_zh": cell("名次"),
                    "odds_win": _parse_amount(cell("獨贏賠率")),
                    "jockey": cell("騎師"),
                    "trainer": cell("練馬師"),
                    "draw": cell("檔位"),
                    "weight": cell("實際負磅"),
                }
            )
        return runners
    return []


def withdrawn_horses(runners: list[dict[str, Any]]) -> list[str]:
    return [
        str(r["horse"])
        for r in runners
        if str(r.get("place_zh") or "").strip().upper() in WITHDRAWN_CODES
    ]


def fetch_race_runners(race_date: date | str, venue_zh: str | None, scene: int) -> list[dict[str, Any]]:
    url = local_results_url(race_date, venue_zh, scene)
    if url is None:
        return []
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html"})
    try:
        with urlopen(req, timeout=FETCH_TIMEOUT_SEC) as resp:
            raw = resp.read()
            charset = resp.headers.get_content_charset() or "utf-8"
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"HKJC race results fetch failed for {url}: {exc}") from exc
    return parse_local_results(raw.decode(charset, errors="replace"))
