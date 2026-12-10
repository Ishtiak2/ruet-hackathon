# Night Watch — Byte City Bank real-time rule engine

RUET CSE Fest 2K27 · BYTE CITY AI Hackathon · Mission 01 (online preliminary).

**Team SUST Coders** · Shahjalal University of Science & Technology
Members: Ishtiak Rahman, Md. Shahmat Hossain Mahin, Omor Sultan, Estiak Khan

Live service: https://night-watch-7epc.onrender.com

A single HTTP service that receives the events of simulated banking nights, puts each
night back in order, keeps every balance, hold and freeze right, turns the risk desk's
spoken English rules into exact rules, and answers every event synchronously.

## Endpoints

| Method | Path      | Purpose |
|--------|-----------|---------|
| GET    | `/health` | `{"status":"ok"}` |
| POST   | `/decide` | one event in, one decision out (Problem Statement §7–8) |

## How it works

```
POST /decide
  └─ validation.py   400 errors (MALFORMED_JSON, MISSING_FIELD, INVALID_FIELD,
  │                  UNKNOWN_TYPE, UNKNOWN_SESSION, UNKNOWN_ACCOUNT) — no state change
  └─ session.py      per-night state
       ├─ reorder buffer: events wait for their seq; a missing seq is given up after
       │  gap_timeout_ms (then a late copy gets 409 STALE_SEQ)
       ├─ idempotency: same seq + same payload → the stored answer; different → 409 PAYLOAD_MISMATCH
       ├─ one drainer per night processes events strictly in seq order (no double spend in a rush)
       └─ pipeline (§10.2): money in → frozen → funds → rules → hold capacity → freeze → apply
  └─ features.py     keyword table: built-in facts + every f.* feature, computed from the night's history
  └─ engine.py       exact condition semantics (strict types, missing ⇒ false, NFC + lower-case contains_any)
  └─ compiler.py     English rule text → compiled rule
```

### Rule compilation

* The **outcome** (decision, reason, freeze, stop) is always said with fixed words
  (Rule Language §1.7), so it is parsed deterministically with regular expressions.
* The **condition** is translated by Google Gemini (AI Studio API) with the full keyword
  table, the desk's conventions and the official example in the prompt, JSON output, temperature 0.
* Every translation is **checked**: all numbers and quoted strings of the text must appear in the
  compiled condition, and every fact must be a real keyword (or `unknown.*`, which reads as missing).
  Numbers that belong to a feature's own definition (e.g. "transfers of 10000 Taka or more") are
  accepted. A failed check is retried with feedback while time allows; a failing model falls back
  to the next model.
* If the model cannot produce a checked translation in time, a deterministic parser of the desk's
  fixed phrasing (`fallback_parser.py`, no AI) is tried, then the unchecked model output, then the
  previous ruleset's rule with the same id; a rule that still cannot be compiled never matches.
* Translations are cached by rule text, so each text costs at most one LLM call per process.
  The compile budget (7 s) is counted from when the event arrived, including time spent waiting
  for a missing seq, so the answer stays inside the 8 s limit. The Gemini SDK is loaded at
  startup so the first compile does not stall other nights. If nothing compiles the answer is
  `422 COMPILATION_FAILED` and the previous ruleset stays in force.

## Run locally

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
export GEMINI_API_KEY=...            # Google AI Studio key
uvicorn app.main:app --port 8000 --workers 1
```

Environment variables:

| Variable | Default | Meaning |
|----------|---------|---------|
| `GEMINI_API_KEY` / `GEMINI_API_KEYS` | – | one key, or several comma-separated (rotated on rate limits) |
| `GEMINI_MODELS` | `gemini-3.8-flash,gemini-3.5-flash-lite,gemini-2.5-flash` | primary model, then fallbacks |
| `GEMINI_THINKING_LEVEL` | `LOW` | thinking level for Gemini 3.x models (empty = model default) |
| `COMPILE_BUDGET_S` | `7.0` | time budget for compiling one ruleset |

Must run as **one process / one worker**: all state is in memory.

## Tests

```bash
# offline edge cases (ordering, idempotency, ledger, holds, freeze, validation, 30-request burst)
python tests/edge_test.py

# replay the official practice night against a running service
python tests/replay.py http://127.0.0.1:8000 tests/data/Night_Watch_Night_0.json

# run Night files (one night, a list, or {"nights": [...]}) and write a pass/fail report
# showing, for each failure, the expected and actual fields, the rules and how they compiled
python tests/check.py http://127.0.0.1:8000 tests/data/test_nights.json tests/data/test_nights_2.json --parallel

# compile 16 rule wordings on a running service (uses POST /debug/compile; DEBUG_COMPILE=0 disables it)
python tests/compile_check.py http://127.0.0.1:8000
```

`tests/data/test_nights.json` and `tests/data/test_nights_2.json` are our own test nights
(191 events: ledger, holds, freezes, ordering, duplicates, every 400 code, features, operators,
nested logic, a 30-request rush), with expected answers worked out from the spec.

For an offline replay without an API key, start the server with
`COMPILER_SEED_FILE=tests/data/night0_seed.json` (the published Rule Language §1.7 translation of
the Night 0 rules); in production the rules are always translated live.

## Deployment (Render free tier)

`render.yaml` is included: Python web service, `uvicorn app.main:app --workers 1`, health check
`/health`. Set `GEMINI_API_KEY` in the Render dashboard. A free instance sleeps after 15 minutes
without traffic, so an external uptime monitor pings `/health` every 5 minutes during evaluation.

## Tech stack and credits

* Python 3.12, [FastAPI](https://fastapi.tiangolo.com/), [Uvicorn](https://www.uvicorn.org/)
* [Google Gen AI SDK](https://github.com/googleapis/python-genai) with Gemini models (Google AI Studio)
* [HTTPX](https://www.python-httpx.org/) for the test scripts
* Hosting: [Render](https://render.com/)

## AI tools used

As required by the rulebook (§4.1), we disclose the AI tools used:

* **Gemini (Google AI Studio API)** — used at runtime to translate the rule texts.
* **Claude Code (Anthropic)** — AI coding assistant used during the event to help write and test the code.
