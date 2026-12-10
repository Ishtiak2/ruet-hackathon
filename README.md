# Night Watch — Byte City Bank real-time rule engine

RUET CSE Fest 2K27 · BYTE CITY AI Hackathon · Mission 01 (online preliminary).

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
  A failed check gets one retry with feedback; a failing model falls back to the next model.
* Translations are cached by rule text, so each text costs at most one LLM call per process,
  and the whole compile stays within a 7 s budget (the request limit is 8 s). If nothing works the
  answer is `422 COMPILATION_FAILED` and the previous ruleset stays in force.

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
```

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
  Every team member has reviewed the code and can explain it.
