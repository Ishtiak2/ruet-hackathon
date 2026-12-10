"""Offline edge-case checks (no LLM): ordering, idempotency, ledger, holds, freeze, validation, burst."""
import asyncio
import copy
import sys
import time

import httpx

sys.path.insert(0, ".")
from app import compiler  # noqa: E402
from app.main import app  # noqa: E402

CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 100,
        "last_active_days": 1, "avg_monthly_out": 1000, "home_geo": "Dhaka"}
CUST2 = dict(CUST, id="C-2")

T_HOLD = "TEST hold big"
T_FREEZE = "TEST decline confirmed"
compiler._cache[T_HOLD] = {"when": {"fact": "event.amount", "op": "gte", "value": 1000},
                           "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
                           "stop": False}
compiler._cache[T_FREEZE] = {"when": {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True},
                             "then": {"decision": "DECLINE", "reason": "SOCIAL_ENGINEERING_SCAM",
                                      "freeze": True}, "stop": True}

fails = 0


def check(name, cond, info=""):
    global fails
    if not cond:
        fails += 1
    print(("OK   " if cond else "FAIL ") + name + ("" if cond else f"  {info}"))


def ts(m, s=0):
    h = 22 + (m // 60)
    return f"2026-12-10T{h:02d}:{m % 60:02d}:{s:02d}+06:00"


def ev(sid, seq, typ, m, **kw):
    e = {"session_id": sid, "seq": seq, "type": typ, "ts": ts(m), "received_at": ts(m)}
    e.update(kw)
    return e


def start(sid, cap=1, gap=300):
    return ev(sid, 1, "SESSION_START", 0, config={
        "night_start": ts(0), "night_end": ts(100), "hold_capacity_per_hour": cap,
        "gap_timeout_ms": gap,
        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 5000},
                     {"account_id": "A-2", "customer_id": "C-2", "balance": 0}],
        "rules": {"version": "T", "default": {"decision": "APPROVE", "reason": "NONE"},
                  "rules": [{"id": "R-F", "priority": 1, "enabled": True, "text": T_FREEZE},
                            {"id": "R-H", "priority": 5, "enabled": True, "text": T_HOLD}]}})


def tr(sid, seq, m, amount, to="A-2", rail="INTERNAL"):
    return ev(sid, seq, "TRANSFER", m, customer=CUST, account_id="A-1", amount=amount, rail=rail,
              device_id="D-1", geo="Dhaka",
              counterparty={"account_id": to, "bank": "BCB", "name": "x", "first_seen": None})


async def main():
    tp = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=tp, base_url="http://t") as c:
        async def post(e):
            r = await c.post("/decide", json=e)
            return r.status_code, r.json()

        # --- validation
        r = await c.post("/decide", content=b"{not json")
        check("malformed json", (r.status_code, r.json()) == (400, {"error": "MALFORMED_JSON"}))
        r = await c.post("/decide", content=b"[1,2]")
        check("non-object json", r.json() == {"error": "MALFORMED_JSON"})
        check("unknown session", (await post(ev("nope", 2, "SIM_SWAP", 1, customer=CUST)))[1]
              == {"error": "UNKNOWN_SESSION"})
        check("unknown type", (await post(ev("nope", 2, "FOO", 1)))[1] == {"error": "UNKNOWN_TYPE"})

        sid = "S-A"
        check("start ack", (await post(start(sid)))[0] == 200)
        bad = tr(sid, 2, 1, 10)
        bad["amount"] = 10.5
        check("non-integer amount", (await post(bad))[1] == {"error": "INVALID_FIELD"})
        bad = tr(sid, 2, 1, 10)
        bad["amount"] = True
        check("bool amount", (await post(bad))[1] == {"error": "INVALID_FIELD"})
        bad = tr(sid, 2, 1, 10)
        del bad["rail"]
        check("missing rail", (await post(bad))[1] == {"error": "MISSING_FIELD"})
        bad = tr(sid, 2, 1, 10)
        bad["memo"] = None
        bad["ts"] = "2026-12-10 22:01:00"
        check("bad ts", (await post(bad))[1] == {"error": "INVALID_FIELD"})
        bad = tr(sid, 2, 1, 10)
        del bad["counterparty"]["first_seen"]
        check("missing first_seen key", (await post(bad))[1] == {"error": "MISSING_FIELD"})
        check("unknown account", (await post(tr(sid, 2, 1, 10, to="A-9")))[1] == {"error": "UNKNOWN_ACCOUNT"})

        # --- ledger & holds: balance 5000, capacity 1/hour
        s, b = await post(tr(sid, 2, 1, 500))
        check("small approve", b["decision"] == "APPROVE" and b["balance_after"] == 4500, b)
        s, b = await post(tr(sid, 3, 2, 1000))
        check("hold reserves", b["decision"] == "HOLD" and b["balance_after"] == 3500, b)
        s, b = await post(tr(sid, 4, 3, 1000))
        check("capacity exceeded", b["decision"] == "APPROVE"
              and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"] and b["matched_rules"] == ["R-H"], b)
        s, b = await post(tr(sid, 5, 4, 999999))
        check("insufficient", b["reason_codes"] == ["INSUFFICIENT_FUNDS"] and b["balance_after"] == 2500, b)
        # duplicate of seq 3 after state changed
        s, b = await post(tr(sid, 3, 2, 1000))
        check("duplicate same answer", b["decision"] == "HOLD" and b["balance_after"] == 3500, b)
        s, b = await post(tr(sid, 3, 2, 1001))
        check("payload mismatch", (s, b) == (409, {"error": "PAYLOAD_MISMATCH"}), (s, b))
        # LEGIT verdict on hold 3 -> credits A-2 (internal)
        await post(ev(sid, 6, "ANALYST_VERDICT", 5, ref_seq=3, verdict="LEGIT"))
        # FRAUD verdict on transfer 2 -> payee A-2 confirmed fraud
        await post(ev(sid, 7, "ANALYST_VERDICT", 6, ref_seq=2, verdict="FRAUD"))
        s, b = await post(tr(sid, 8, 7, 10))
        check("confirmed fraud -> decline+freeze", b["decision"] == "DECLINE"
              and b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
              and b["facts"].get("counterparty.confirmed_fraud") is True, b)
        s, b = await post(tr(sid, 9, 8, 10))
        check("frozen", b["reason_codes"] == ["ACCOUNT_FROZEN"], b)
        s, b = await post(ev(sid, 10, "SALARY_CREDIT", 9, customer=CUST, account_id="A-1",
                             amount=100, source="X"))
        check("credit into frozen", b["decision"] == "APPROVE" and b["balance_after"] == 2600, b)

        # --- ordering: out of order + gap timeout + stale
        sid = "S-B"
        await post(start(sid, cap=5, gap=300))
        t0 = time.monotonic()
        res = await asyncio.gather(post(tr(sid, 4, 4, 10)), post(tr(sid, 3, 3, 10)))
        check("ooo wave waits for gap seq 2", all(r[0] == 200 for r in res)
              and time.monotonic() - t0 >= 0.25, res)
        check("ooo balances in seq order", res[1][1]["balance_after"] == 4990 and
              res[0][1]["balance_after"] == 4980, res)
        s, b = await post(tr(sid, 2, 2, 10))
        check("late copy -> STALE_SEQ", (s, b) == (409, {"error": "STALE_SEQ"}), (s, b))
        s, b = await post(tr(sid, 5, 5, 10))
        check("continues after gap", b["balance_after"] == 4970, b)

        # --- burst: 30 concurrent, shuffled, 2 sessions
        for sid in ("S-C", "S-D"):
            await post(start(sid, cap=0, gap=1500))
        import random
        reqs = [tr(sid, k, k, 200) for sid in ("S-C", "S-D") for k in range(2, 32)]
        random.shuffle(reqs)
        res = await asyncio.gather(*(post(e) for e in reqs))
        for sid in ("S-C", "S-D"):
            got = sorted((e["seq"], r[1]) for e, r in zip(reqs, res) if e["session_id"] == sid)
            approved = [g for g in got if g[1]["decision"] == "APPROVE"]
            final = got[-1][1]
            check(f"burst {sid}: no overspend", final["balance_after"] >= 0 and
                  sum(200 for _ in approved) <= 5000, final)
            check(f"burst {sid}: seq order", [g[1]["balance_after"] for g in got] ==
                  sorted([g[1]["balance_after"] for g in got], reverse=True))

    print("\nFAILURES:", fails)
    return fails


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
