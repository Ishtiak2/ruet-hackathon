"""Turn the desk's spoken English rules into exact rules (Rule Language §1).

Strategy
- The outcome (decision, reason, freeze, stop) is said with fixed words (§1.7), so it is
  parsed deterministically and overrides whatever the model says.
- The condition is translated by Gemini with the full keyword table in the prompt,
  then checked: every number and quoted string of the text must appear in the
  compiled condition. On a failed check we retry once if time allows.
- Results are cached by rule text, so a text is translated at most once per process.
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import time

from .features import FEATURES, BUILTINS, EVENT_FIELDS, KNOWN_FACTS, describe_feature
from .engine import cond_facts

log = logging.getLogger("nightwatch.compiler")

OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
           "CARD_TESTING", "DORMANT_REACTIVATION", "NONE"}

COMPILE_BUDGET_S = float(os.environ.get("COMPILE_BUDGET_S", "7.0"))
MODELS = [m.strip() for m in os.environ.get(
    "GEMINI_MODELS", "gemini-3.8-flash,gemini-3.5-flash-lite,gemini-2.5-flash").split(",") if m.strip()]
THINKING_LEVEL = os.environ.get("GEMINI_THINKING_LEVEL", "LOW")

_cache = {}           # text -> compiled {"when","then","stop"}
_clients = []
_key_idx = 0


def _keys():
    raw = os.environ.get("GEMINI_API_KEYS") or os.environ.get("GEMINI_API_KEY") or ""
    return [k.strip() for k in raw.split(",") if k.strip()]


def _client():
    global _clients, _key_idx
    if not _clients:
        from google import genai
        _clients = [genai.Client(api_key=k) for k in _keys()]
    if not _clients:
        raise RuntimeError("no GEMINI_API_KEY configured")
    c = _clients[_key_idx % len(_clients)]
    return c


def _rotate():
    global _key_idx
    _key_idx += 1


from .compiler_outcome import parse_outcome  # noqa: E402


# --------------------------------------------------------------------------- prompt
def _keyword_block():
    lines = ["EVENT FIELDS (read from the current event; missing if the event has no such field):"]
    for k, v in EVENT_FIELDS.items():
        lines.append(f"- {k}: {v}")
    lines.append("\nBUILT-IN FACTS (money-out events: transfers, MFS cash-outs, card payments, bill payments):")
    for k, v in BUILTINS.items():
        lines.append(f"- {k}: {v}")
    lines.append("\nFEATURES (computed from the night's history; 'earlier' = already happened tonight):")
    for k in sorted(FEATURES):
        lines.append(f"- {k}: {describe_feature(k)}")
    return "\n".join(lines)


SYSTEM_PROMPT = """You compile a bank risk desk's spoken English fraud rules into an exact JSON rule language.

CONDITION LANGUAGE
condition := {"fact": <keyword>, "op": <operator>, "value": <value>}
           | {"all": [condition, ...]} | {"any": [condition, ...]} | {"not": condition}
Operators: eq, neq, gt, gte, lt, lte, in, not_in, contains_any, is_missing.
- "X or more" / "at least X" = gte. "X or less" / "no more than X" = lte. "more than X" = gt. "less than X" = lt.
- "is not equal to" / "is something other than" = neq. "it is not the case that ..." = {"not": ...} over exactly the group it covers.
- "is missing or null" = is_missing (value null).
- "is one of" = in, "is none of" = not_in (value is the full list in the given order, even a list of one).
- "contains any of these, ignoring case" = contains_any (list of strings).
- "one of an empty list of values, which is never true" = in with []. "all of an empty list of conditions" = {"all": []}; "any of an empty list" = {"any": []}.
- "both A and B", "all of these", "three things: ..." = all. "either A or B", "any one of these" = any.
- Numbers are integers written exactly as in the text (may be negative). Quoted text values are copied exactly (case, spaces, Bangla kept), without the quotes.
- Booleans: true/false; null is null. If the text names a different type ("the number 1", "the string \\"7000\\""), use exactly that JSON type: the number 1 -> 1, the string "7000" -> "7000".
- Published enums said in words map to their exact value: "sent by RTGS" -> event.rail eq "RTGS"; "elderly customers" -> event.customer.segment eq "ELDERLY"; "aged 60 or more" -> event.customer.age_band eq "60+"; "expat family" -> "EXPAT_FAMILY"; online -> "ONLINE"; point of sale -> "POS".
- "it's a transfer" / "a card payment" etc. -> event.type eq "TRANSFER" / "CARD_TXN" / "MFS_CASHOUT" / "BILL_PAY" ONLY when the text states the event kind as a condition. "a transfer to a payee they have never paid before" -> counterparty.is_new eq true (the transfer part is implied by the fact; do not add event.type unless the text separately requires it). "a payee the analysts confirmed as a fraudster" -> counterparty.confirmed_fraud eq true.
- "the SIM was swapped N minutes ago or less" -> f.mins_since_sim_swap lte N. Similar "minutes since" phrasings map to f.mins_since_* features.
- Pick the ONE keyword whose definition matches every detail said: event types counted, the key (same account / customer / card / device / payee), filter, window length, and whether the current event counts ("including this one" -> a feature where the current event also counts).
- If the text refers to something no keyword defines (e.g. a risk score, a window that no feature has), use the fact name "unknown.<short_snake_case>" for it; never substitute a near keyword and never compute it yourself.
- Add nothing that is not said; drop nothing that is said.

OUTCOME
then.decision: APPROVE | HOLD | DECLINE ("approve it", "hold it", "decline it").
then.reason: ACCOUNT_TAKEOVER | MULE_ACTIVITY | SOCIAL_ENGINEERING_SCAM | CARD_TESTING | DORMANT_REACTIVATION | NONE ("with no fraud reason").
then.freeze: true only if it says to freeze the account.
stop: true for "don't check any further rules", false for "keep checking the rest".

KEYWORD TABLE
""" + _keyword_block() + """

EXAMPLE
Text: "Decline it as an account takeover and freeze the account when three things come together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules."
Output: {"when": {"all": [{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}, {"fact": "counterparty.is_new", "op": "eq", "value": true}, {"any": [{"fact": "event.amount", "op": "gte", "value": 50000}, {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]}, "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": true}, "stop": true}

Text: "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."
Output: {"when": {"all": [{"fact": "f.failed_logins_45m", "op": "gte", "value": 2}, {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]}, "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": false}, "stop": false}

Answer with JSON only: {"rules": [{"id": <id>, "when": <condition>, "then": {"decision", "reason", "freeze"}, "stop": <bool>}, ...]} with one entry per input rule, same ids.
"""


# --------------------------------------------------------------------------- checking
def _normalize_cond(c, depth=0):
    if depth > 12 or not isinstance(c, dict):
        raise ValueError("bad condition")
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        if not isinstance(c[k], list):
            raise ValueError("bad group")
        return {k: [_normalize_cond(x, depth + 1) for x in c[k]]}
    if "not" in c:
        return {"not": _normalize_cond(c["not"], depth + 1)}
    fact, op = c.get("fact"), c.get("op")
    if not isinstance(fact, str) or op not in OPS:
        raise ValueError(f"bad leaf {c}")
    value = c.get("value")
    if op in ("in", "not_in", "contains_any") and not isinstance(value, list):
        value = [value]
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return {"fact": fact, "op": op, "value": value}


_NUM_RE = re.compile(r"(?<![\w.])-?\d+(?![\w])")
_QUOTE_RE = re.compile(r'"([^"]*)"|“([^”]*)”')


def check_against_text(text, when):
    """Every number and quoted string in the text must appear in the compiled condition."""
    dump = json.dumps(when, ensure_ascii=False)
    values = []

    def walk(c):
        if "all" in c or "any" in c:
            for x in c.get("all", c.get("any")):
                walk(x)
        elif "not" in c:
            walk(c["not"])
        else:
            values.append(c["fact"])
            v = c["value"]
            values.extend(v if isinstance(v, list) else [v])

    walk(when)
    strs = {v for v in values if isinstance(v, str)}
    problems = []
    for m in _QUOTE_RE.finditer(text):
        q = m.group(1) if m.group(1) is not None else m.group(2)
        if q not in strs and json.dumps(q, ensure_ascii=False) not in dump:
            problems.append(f'quoted text "{q}" is not a value in the condition')
    plain = _QUOTE_RE.sub(" ", text)
    implied = set()
    for v in values:
        if isinstance(v, str) and v in FEATURES and FEATURES[v]["filt_desc"]:
            implied.update(re.findall(r"\d+", FEATURES[v]["filt_desc"]))
    for m in _NUM_RE.finditer(plain):
        n = m.group(0)
        if n.lstrip("-") in ("18", "25", "26", "35", "36", "45", "46", "59", "60") and re.search(
                r"\d+-\d+|60\+", plain[max(0, m.start() - 3): m.end() + 3]):
            continue  # part of an age band like 26-35
        if n in implied:
            continue  # a number that is part of a used feature's own definition (e.g. 100, 10000)
        if not re.search(rf"(?<![\d]){re.escape(n)}(?![\d])", dump):
            problems.append(f"number {n} does not appear in the condition")
    for v in values:
        if isinstance(v, str) and v.startswith(("f.", "txn.", "counterparty.", "account.", "event.")):
            if v not in KNOWN_FACTS:
                problems.append(f"fact {v} is not a keyword (use unknown.* if the table lacks it)")
    return problems


# --------------------------------------------------------------------------- LLM call
async def _ask(model, rules, feedback, timeout):
    from google.genai import types
    payload = [{"id": r["id"], "text": r["text"]} for r in rules]
    user = "Compile these rules:\n" + json.dumps(payload, ensure_ascii=False, indent=1)
    if feedback:
        user += "\n\nA previous attempt had these problems; fix them:\n" + "\n".join(feedback)
    cfg = dict(system_instruction=SYSTEM_PROMPT, response_mime_type="application/json",
               temperature=0)
    if model.startswith("gemini-2.5"):
        if "lite" not in model:
            cfg["thinking_config"] = types.ThinkingConfig(thinking_budget=512)
    elif THINKING_LEVEL:
        cfg["thinking_config"] = types.ThinkingConfig(thinking_level=THINKING_LEVEL)
    resp = await asyncio.wait_for(
        _client().aio.models.generate_content(
            model=model, contents=user, config=types.GenerateContentConfig(**cfg)),
        timeout=timeout)
    data = json.loads(resp.text)
    if isinstance(data, list):
        data = {"rules": data}
    return {r["id"]: r for r in data["rules"] if isinstance(r, dict) and "id" in r}


def _finish(rule_text, raw):
    """Merge LLM output with the deterministic outcome; normalize."""
    when = _normalize_cond(raw["when"])
    then = raw.get("then") or {}
    oc = parse_outcome(rule_text)
    decision = oc["decision"] or then.get("decision")
    reason = oc["reason"] or then.get("reason")
    stop = oc["stop"] if oc["stop"] is not None else bool(raw.get("stop"))
    if decision not in DECISIONS or reason not in REASONS:
        raise ValueError("bad outcome")
    freeze = bool(oc["freeze"]) and decision == "DECLINE"
    return {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze},
            "stop": stop}


RULES_PER_CALL = int(os.environ.get("RULES_PER_CALL", "2"))


async def _translate_chunk(rules, deadline, out, fallback):
    """Translate a few rules with retries; fills out[text] (checked) or fallback[text] (unchecked)."""
    todo = list(rules)
    feedback = {}
    attempt = 0
    model_idx = 0
    models = MODELS or ["gemini-3.8-flash"]
    while todo and attempt < 5:
        remaining = deadline - time.monotonic()
        if remaining < 0.8:
            break
        model = models[min(model_idx, len(models) - 1)]
        fb = [f"rule {r['id']}: {p}" for r in todo for p in feedback.get(r["id"], [])]
        attempt += 1
        try:
            got = await _ask(model, todo, fb, remaining - 0.3)
        except Exception as exc:
            msg = str(exc)
            log.warning("gemini %s failed: %r", model, exc)
            if ("429" in msg or "RESOURCE_EXHAUSTED" in msg) and len(_keys()) > 1:
                _rotate()          # same model, next key
            else:
                model_idx += 1     # next model
            continue
        nxt = []
        for r in todo:
            raw = got.get(r["id"])
            try:
                comp = _finish(r["text"], raw)
            except Exception as exc:
                feedback[r["id"]] = [f"invalid output: {exc}"]
                nxt.append(r)
                continue
            probs = check_against_text(r["text"], comp["when"])
            if probs:
                log.warning("rule %s check problems: %s", r["id"], probs)
                feedback[r["id"]] = probs
                fallback[r["text"]] = comp
                if deadline - time.monotonic() > 2.0:
                    nxt.append(r)
                    continue
            out[r["text"]] = comp
        todo = nxt


async def _translate(rules, deadline):
    """Translate rules (list of {id,text}); returns ({text: compiled}, {text: unchecked})."""
    out, fallback = {}, {}
    chunks = [rules[i:i + RULES_PER_CALL] for i in range(0, len(rules), max(1, RULES_PER_CALL))]
    await asyncio.gather(*(_translate_chunk(c, deadline, out, fallback) for c in chunks))
    return out, fallback


FALSE_RULE = {"when": {"any": []}, "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
              "stop": False}


async def compile_ruleset(rs, prev=None, budget=None):
    """Compile a ruleset. Rules the model could not translate fall back to: an unchecked
    translation, else the previous ruleset's rule with the same id if the new text's numbers
    and quotes all fit it, else a rule that never matches. Raises only if nothing compiled."""
    if budget is None:
        budget = COMPILE_BUDGET_S
    deadline = time.monotonic() + max(0.0, min(budget, COMPILE_BUDGET_S))
    rules = rs["rules"]
    todo, seen = [], set()
    for r in rules:
        if r["text"] not in _cache and r["text"] not in seen:
            todo.append(r)
            seen.add(r["text"])
    got, unchecked = ({}, {})
    if todo and _keys():
        try:
            got, unchecked = await _translate(todo, deadline)
        except Exception as exc:
            log.warning("translate failed: %r", exc)
        _cache.update(got)
    prev_by_id = {r["id"]: r for r in (prev or {}).get("rules", [])}
    compiled, failed = [], []
    for r in rules:
        c = _cache.get(r["text"])
        if c is None:
            try:
                from .fallback_parser import parse_rule
                fb = parse_rule(r["text"])
                if not check_against_text(r["text"], fb["when"]):
                    c = fb
                    log.warning("rule %s compiled by the fallback parser", r["id"])
            except Exception as exc:
                log.info("fallback parser could not parse %s: %s", r["id"], exc)
        if c is None:
            c = unchecked.get(r["text"])
        if c is None:
            p = prev_by_id.get(r["id"])
            if p is not None and not check_against_text(r["text"], p["when"]):
                c = {"when": p["when"], "then": p["then"], "stop": p["stop"]}
                oc = parse_outcome(r["text"])
                if oc["decision"] and oc["reason"] and oc["stop"] is not None:
                    c = {"when": p["when"], "stop": oc["stop"],
                         "then": {"decision": oc["decision"], "reason": oc["reason"],
                                  "freeze": oc["freeze"] and oc["decision"] == "DECLINE"}}
        if c is None:
            failed.append(r["id"])
            c = FALSE_RULE
        compiled.append({"id": r["id"], "priority": r["priority"], "enabled": r["enabled"],
                         "when": c["when"], "then": c["then"], "stop": c["stop"]})
    if failed:
        log.error("rules not compiled (never match): %s", failed)
        if len(failed) == len(rules) and rules:
            raise RuntimeError("nothing compiled")
    return _assemble(rs, compiled)


def _assemble(rs, compiled):
    names = []
    for r in sorted([r for r in compiled if r["enabled"]], key=lambda r: (r["priority"], r["id"])):
        cond_facts(r["when"], names)
    return {"version": rs.get("version"), "default": rs["default"], "rules": compiled, "facts": names}


def empty_ruleset(rs):
    return {"version": rs.get("version"), "default": rs["default"], "rules": [], "facts": []}


def cache_stats():
    return {"cached_texts": len(_cache)}


def _load_seed():
    """Test hook only: preload known translations (used by the offline test suite)."""
    path = os.environ.get("COMPILER_SEED_FILE")
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for text, comp in json.load(f).items():
                _cache[text] = {"when": _normalize_cond(comp["when"]), "then": comp["then"],
                                "stop": comp["stop"]}


_load_seed()
