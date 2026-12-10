"""Replay a Night file against a running service, the way the grader does, and diff answers.

usage: python tests/replay.py BASE_URL tests/data/Night_Watch_Night_0.json [--session-suffix X]
"""
import asyncio
import json
import sys
import uuid

import httpx

GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts")


def diff(expected_status, expected, status, body):
    errs = []
    if status != expected_status:
        errs.append(f"status {status} != {expected_status}")
    if "error" in expected:
        if body.get("error") != expected["error"]:
            errs.append(f"error {body.get('error')} != {expected['error']}")
        return errs
    for k in GRADED:
        if k == "facts":
            for fk, fv in (expected.get("facts") or {}).items():
                got = (body.get("facts") or {}).get(fk, "<absent>")
                if got != fv or type(got) is not type(fv):
                    errs.append(f"facts.{fk}: {got!r} != {fv!r}")
            continue
        if k not in expected:
            continue
        if body.get(k) != expected[k]:
            errs.append(f"{k}: {body.get(k)!r} != {expected[k]!r}")
    return errs


async def main(base, path, suffix):
    night = json.load(open(path, encoding="utf-8"))
    sid_map = {}
    fails = 0
    total = 0
    async with httpx.AsyncClient(base_url=base, timeout=10) as c:
        deliveries = night["deliveries"]
        i = 0
        while i < len(deliveries):
            d = deliveries[i]
            if d["wave"] == "seq":
                batch = [d]
                i += 1
            else:
                batch = [d]
                i += 1
                while i < len(deliveries) and deliveries[i]["wave"] != "seq" and \
                        deliveries[i].get("block") == d.get("block"):
                    batch.append(deliveries[i])
                    i += 1
                wave = next((w for w in night["waves"] if w["kind"] == d["wave"]), None)
                if wave and "order" in wave:
                    order = wave["order"]
                    batch.sort(key=lambda x: order.index(x["event"]["seq"])
                               if x["event"]["seq"] in order else 999)

            async def send(dd, delay):
                await asyncio.sleep(delay)
                ev = dict(dd["event"])
                sid = ev.get("session_id")
                if sid is not None:
                    ev["session_id"] = sid_map.setdefault(sid, f"{sid}-{suffix}")
                r = await c.post("/decide", json=ev)
                try:
                    body = r.json()
                except Exception:
                    body = {"_raw": r.text}
                return dd, r.status_code, body

            results = await asyncio.gather(*(send(dd, k * 0.05) for k, dd in enumerate(batch)))
            for dd, st, body in results:
                total += 1
                errs = diff(dd["status"], dd["body"], st, body)
                tag = "OK  " if not errs else "FAIL"
                if errs:
                    fails += 1
                print(f"{tag} seq={dd['event'].get('seq')} {dd['event'].get('type')} -> {st} "
                      f"{json.dumps(body)[:160]}")
                for e in errs:
                    print("      ", e)
    print(f"\n{total - fails}/{total} deliveries match")
    return fails


if __name__ == "__main__":
    base = sys.argv[1]
    path = sys.argv[2]
    suffix = sys.argv[3] if len(sys.argv) > 3 else uuid.uuid4().hex[:6]
    sys.exit(1 if asyncio.run(main(base, path, suffix)) else 0)
