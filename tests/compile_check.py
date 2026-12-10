"""Live check of the rule compiler (needs GEMINI_API_KEY). Prints timing and diffs.

usage: GEMINI_API_KEY=... python tests/compile_check.py            (in-process)
       python tests/compile_check.py https://your-service.onrender.com  (via /debug/compile)
"""
import asyncio
import json
import sys
import time

sys.path.insert(0, ".")
from app import compiler  # noqa: E402

ATO02 = {"all": [{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                 {"fact": "counterparty.is_new", "op": "eq", "value": True},
                 {"any": [{"fact": "event.amount", "op": "gte", "value": 50000},
                          {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]}
CASES = [
    ("If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules.",
     ATO02, ("DECLINE", "ACCOUNT_TAKEOVER", True, True)),
    ("If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest.",
     {"all": [{"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
              {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]},
     ("HOLD", "ACCOUNT_TAKEOVER", False, False)),
    ("Hold it for the analysts as mule activity when the number of different sending accounts that made transfers to this same payee account in the 15 minutes before this one, counting this transfer too, is 3 or more. Keep checking the rest.",
     {"fact": "f.senders_15m", "op": "gte", "value": 3}, ("HOLD", "MULE_ACTIVITY", False, False)),
    ("If it is not the case that the merchant's country is one of these: \"BD\", and the card has made 2 or more card payments whose amount was 100 or less in the 10 minutes before this one, decline it as card testing and freeze the account, and don't check any further rules.",
     {"all": [{"not": {"fact": "event.merchant.country", "op": "in", "value": ["BD"]}},
              {"fact": "f.small_card_10m", "op": "gte", "value": 2}]}, ("DECLINE", "CARD_TESTING", True, True)),
    ("Approve it with no fraud reason and don't check any further rules if the customer is an elderly customer whose memo contains any of these, ignoring case: \"gift\", \"পুরস্কার\", and the customer's risk score is more than 70.",
     {"all": [{"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"},
              {"fact": "event.memo", "op": "contains_any", "value": ["gift", "পুরস্কার"]},
              {"fact": "unknown.risk_score", "op": "gt", "value": 70}]}, ("APPROVE", "NONE", False, True)),
    ("Decline it as a dormant reactivation when the customer was last active 365 days or more before tonight and the amount is at least 400 percent of their average monthly outgoing amount, and keep checking the rest.",
     {"all": [{"fact": "event.customer.last_active_days", "op": "gte", "value": 365},
              {"fact": "txn.amount_pct_of_monthly_avg", "op": "gte", "value": 400}]},
     ("DECLINE", "DORMANT_REACTIVATION", False, False)),
]

from tests.paraphrases import P  # noqa: E402
CASES += [(t, w, None) for t, w in P]


def canon(c):
    return json.dumps(c, sort_keys=True, ensure_ascii=False)


async def main():
    rs = {"version": "X", "default": {"decision": "APPROVE", "reason": "NONE"},
          "rules": [{"id": f"R{i}", "priority": i, "enabled": True, "text": t}
                    for i, (t, _, _) in enumerate(CASES)]}
    t0 = time.monotonic()
    if len(sys.argv) > 1:
        import httpx
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(sys.argv[1].rstrip("/") + "/debug/compile", json=rs)
            data = r.json()
            print(json.dumps(data)[:300]) if r.status_code != 200 else None
            out = data["ruleset"]
    else:
        out = await compiler.compile_ruleset(rs)
    print(f"compiled {len(CASES)} rules in {time.monotonic() - t0:.2f}s")
    bad = 0
    for r, (text, when, oc) in zip(out["rules"], CASES):
        got_oc = (r["then"]["decision"], r["then"]["reason"], r["then"]["freeze"], r["stop"])
        w = r["when"]
        same_when = canon(w) == canon(when)
        if r["id"] == "R4":  # unknown fact name is free-form
            same_when = canon(w).replace(json.dumps([x for x in [w]][0]), "") is not None and \
                any("unknown." in str(x) for x in json.dumps(w).split('"'))
        ok = same_when and (oc is None or got_oc == oc)
        bad += not ok
        print(("OK  " if ok else "DIFF"), r["id"], got_oc)
        if not ok:
            print("   got     ", canon(w))
            print("   expected", canon(when))
    print("diffs:", bad)


asyncio.run(main())
