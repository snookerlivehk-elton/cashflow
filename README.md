# cashflow — 臨場大額資金流入排行 (MVP)

Estimates late-money WIN inflow per horse from j18 `pool.WIN` + win odds (implied-share attribution), with lifecycle-aware polling. Output is a moneyflow007-style leaderboard with confidence flags (`odds_lag`, `field_changed`, `at_post`, `sealed`).

> Estimates only — not official per-horse investment.

## Requirements

- Python 3.10+
- No runtime dependencies (stdlib only). Tests need `pytest`.

## Install

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Run tests (no live race-day / no live API)

Fixtures under `tests/fixtures/` are copied from recorded j18 samples and synthetics.

```bash
pytest -q
```

## CLI

### Live poller → JSONL snapshots

Polls `delay/timely.txt`, `rank_position/list_v1`, and `calculate/v1/odds` with lifecycle cadences:

| Lifecycle | Cadence |
| --- | --- |
| OPEN (status 0) | 15–30s |
| LATE / NEAR (1–2 / time_bar) | 5–10s |
| AT_POST (status ≥5, not yet sealed) | 2–5s |
| SEALED / CLOSED | skip attribution (sealed = ΔWIN≈0 for ≥3 frames after at_post; **not** type=5 alone) |

```bash
cashflow poll --store data/snapshots.jsonl --scenes 5,6,7 --max-polls 20
# or dry-run without writing:
cashflow poll --dry-run --max-polls 3 -v
```

### Leaderboard from store

```bash
# rolling 60s window (default)
cashflow rank --store data/snapshots.jsonl --scene 5

# last adjacent pair only
cashflow rank --store data/snapshots.jsonl --scene 5 --window 0 --json
```

### Replay a snapshots JSONL

```bash
cashflow replay data/snapshots.jsonl --scene 5 --window 60
```

## Package layout

```
src/cashflow/
  client.py        # j18 HTTP (urllib)
  poller.py        # lifecycle-aware cadence
  store.py         # JSONL snapshot store
  parse.py         # odds / timely / rank parsers
  lifecycle.py     # OPEN→…→SEALED→CLOSED
  attribution.py   # WIN implied share → ΔI
  leaderboard.py   # ranking + text/JSON
  cli.py
```

## Notes

- Step 1 attributes **WIN only** (`pool.WIN`); do not use `raceTotal*` as WIN delta.
- Unit tests never call the live API.
- Informal j18 endpoints; throttle ≥2s globally; single process.
