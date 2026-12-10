"""Run Night test cases against the service and report what passes and what fails.

usage:
  python tests/check.py BASE_URL FILE.json [FILE2.json ...] [--out report.txt] [--parallel]

FILE.json may hold one night (like tests/data/Night_Watch_Night_0.json), a list of nights,
or an object with a "nights" list. Each night runs in its own fresh session ids.

For every failing delivery the report shows the sent event, the expected and actual
answers field by field, the latency, the active rule texts, and (if /debug/compile is on)
how the service compiled those rules. A short summary goes to the screen and the full
report to --out (default check_report.txt). Send that file back for diagnosis.
"""
import argparse
import asyncio
import json
import sys
import time
import uuid
from collections import Counter

import httpx

GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts")
TIME_LIMIT_S = 8.0


def load_nights(paths):
    nights = []
    for p in paths:
        data = json.load(open(p, encoding="utf-8"))
        if isinstance(data, dict) and "deliveries" in data:
            items = [data]
        elif isinstance(data, dict) and isinstance(data.get("nights"), list):
            items = data["nights"]
        elif isinstance(data, list):
            items = data
        else:
            sys.exit(f"{p}: no 'deliveries' found, and not a list of nights")
        for k, n in enumerate(items):
            n = dict(n)
            n.setdefault("night", f"{p}#{k}")
            n["_file"] = p
            nights.append(n)
    return nights


def compare(exp_status, exp, status, body):
    """Return a list of (field, got, expected) mismatches."""
    errs = []
    if status != exp_status:
        errs.append(("status", status, exp_status))
    if not isinstance(body, dict):
        errs.append(("body", body, exp))
        return errs
    if "error" in exp:
        if body.get("error") != exp["error"]:
            errs.append(("error", body.get("error"), exp["error"]))
        return errs
    for k in GRADED:
        if k not in exp:
            continue
        if k == "facts":
            got_f = body.get("facts")
            if not isinstance(got_f, dict):
                errs.append(("facts", got_f, exp["facts"]))
                continue
            for fk, fv in (exp["facts"] or {}).items():
                gv = got_f.get(fk, "<absent>")
                if gv != fv or type(gv) is not type(fv):
                    errs.append((f"facts.{fk}", gv, fv))
            extra = [fk for fk in got_f if fk not in (exp["facts"] or {})]
            if extra:
                errs.append(("facts(extra keys)", extra, []))
            continue
        if body.get(k, "<absent>") != exp[k]:
            errs.append((k, body.get(k, "<absent>"), exp[k]))
    return errs


def batches(night):
    """Group deliveries the way the grader sends them: 'seq' alone, other waves together."""
    dels = night["deliveries"]
    waves = {w.get("kind"): w for w in night.get("waves", []) if isinstance(w, dict)}
    i = 0
    while i < len(dels):
        d = dels[i]
        batch = [d]
        i += 1
        if d.get("wave", "seq") != "seq":
            while i < len(dels) and dels[i].get("wave", "seq") == d["wave"] and \
                    dels[i].get("block") == d.get("block"):
                batch.append(dels[i])
                i += 1
            order = (waves.get(d["wave"]) or {}).get("order")
            if order:
                batch.sort(key=lambda x: order.index(x["event"].get("seq"))
                           if x["event"].get("seq") in order else 999)
        yield batch


async def run_night(client, night, suffix):
    sid_map = {}
    results = []
    rulesets = {}  # session_id -> latest rules object sent (as given in the test file)

    async def send(d, delay):
        await asyncio.sleep(delay)
        ev = json.loads(json.dumps(d["event"]))
        sid = ev.get("session_id")
        if isinstance(sid, str):
            ev["session_id"] = sid_map.setdefault(sid, f"{sid}-{suffix}")
        t0 = time.monotonic()
        try:
            r = await client.post("/decide", json=ev)
            status = r.status_code
            try:
                body = r.json()
            except Exception:
                body = {"_raw": r.text[:500]}
        except Exception as exc:
            status, body = None, {"_exception": repr(exc)}
        return d, status, body, time.monotonic() - t0

    for batch in batches(night):
        for d in batch:  # remember which rules were in force when this batch was sent
            ev = d["event"]
            if ev.get("type") == "SESSION_START" and isinstance(ev.get("config"), dict):
                rulesets[ev.get("session_id")] = ev["config"].get("rules")
        snap = dict(rulesets)
        out = await asyncio.gather(*(send(d, d.get("delay_ms", k * 50) / 1000.0)
                                     for k, d in enumerate(batch)))
        for d, status, body, dt in out:
            ev = d["event"]
            errs = compare(d.get("status", 200), d.get("body", {}), status, body)
            if dt >= TIME_LIMIT_S:
                errs.append(("latency", f"{dt:.2f}s", f"< {TIME_LIMIT_S}s"))
            results.append({"d": d, "status": status, "body": body, "dt": dt, "errs": errs,
                            "rules": snap.get(ev.get("session_id"))})
        for d in batch:
            ev = d["event"]
            if ev.get("type") == "RULES_UPDATE" and d.get("status", 200) == 200:
                rulesets[ev.get("session_id")] = ev.get("rules")
    return results


async def compiled_view(client, rules):
    """Ask /debug/compile how the service compiles a ruleset (cached server-side)."""
    try:
        r = await client.post("/debug/compile", json=rules, timeout=30)
        if r.status_code != 200:
            return f"/debug/compile -> {r.status_code} {r.text[:300]}"
        return r.json().get("ruleset")
    except Exception as exc:
        return f"/debug/compile failed: {exc!r}"


def short(v, n=300):
    s = json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v
    return s if len(s) <= n else s[:n] + "..."


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--out", default="check_report.txt")
    ap.add_argument("--parallel", action="store_true", help="run nights concurrently")
    ap.add_argument("--no-compile-view", action="store_true")
    a = ap.parse_args()

    nights = load_nights(a.files)
    suffix = uuid.uuid4().hex[:6]
    async with httpx.AsyncClient(base_url=a.base.rstrip("/"), timeout=15) as client:
        try:
            h = await client.get("/health", timeout=60)
            print(f"health: {h.status_code} {h.text.strip()}")
        except Exception as exc:
            sys.exit(f"service not reachable: {exc!r}")

        if a.parallel:
            all_res = await asyncio.gather(*(run_night(client, n, f"{suffix}{k}")
                                             for k, n in enumerate(nights)))
        else:
            all_res = []
            for k, n in enumerate(nights):
                all_res.append(await run_night(client, n, f"{suffix}{k}"))

        compiled_cache = {}
        lines = [f"base: {a.base}", f"files: {', '.join(a.files)}", ""]
        total = passed = 0
        field_counts = Counter()
        type_counts = Counter()
        night_rows = []
        max_dt = 0.0
        for night, res in zip(nights, all_res):
            n_ok = sum(1 for r in res if not r["errs"])
            total += len(res)
            passed += n_ok
            night_rows.append((night["night"], n_ok, len(res)))
            lines.append("=" * 78)
            lines.append(f"NIGHT {night['night']}  ({night['_file']})  path={night.get('path')}  "
                         f"{n_ok}/{len(res)} pass")
            lines.append("=" * 78)
            for r in res:
                ev = r["d"]["event"]
                max_dt = max(max_dt, r["dt"])
                tag = "OK  " if not r["errs"] else "FAIL"
                lines.append(f"{tag} seq={ev.get('seq')} {ev.get('type')} wave={r['d'].get('wave')} "
                             f"-> {r['status']} ({r['dt']:.2f}s) {short(r['body'], 200)}")
                if not r["errs"]:
                    continue
                type_counts[ev.get("type")] += 1
                for f, got, exp in r["errs"]:
                    field_counts[f.split(".")[0]] += 1
                    lines.append(f"     {f}: got {short(got)}  expected {short(exp)}")
                lines.append(f"     sent: {short({k: v for k, v in ev.items() if k not in ('config', 'rules')}, 800)}")
                lines.append(f"     expected body: {short(r['d'].get('body'), 800)}")
                rules = r["rules"]
                if rules and ev.get("type") not in ("SESSION_START", "RULES_UPDATE"):
                    lines.append(f"     rules in force (version {rules.get('version')}):")
                    for rr in rules.get("rules", []):
                        lines.append(f"       [{rr.get('id')} p={rr.get('priority')} "
                                     f"enabled={rr.get('enabled')}] {rr.get('text')}")
                    if not a.no_compile_view:
                        key = json.dumps(rules, sort_keys=True)
                        if key not in compiled_cache:
                            compiled_cache[key] = await compiled_view(client, rules)
                        cv = compiled_cache[key]
                        lines.append("     compiled by service:")
                        if isinstance(cv, dict):
                            for cr in cv.get("rules", []):
                                lines.append(f"       {cr['id']}: when={json.dumps(cr['when'], ensure_ascii=False)} "
                                             f"then={json.dumps(cr['then'])} stop={cr['stop']}")
                        else:
                            lines.append(f"       {cv}")
            lines.append("")

        summary = ["SUMMARY", f"  deliveries: {passed}/{total} pass, {total - passed} fail",
                   f"  slowest answer: {max_dt:.2f}s"]
        for name, ok, n in night_rows:
            summary.append(f"  {'OK  ' if ok == n else 'FAIL'} night {name}: {ok}/{n}")
        if field_counts:
            summary.append("  failing fields: " + ", ".join(f"{k}={v}" for k, v in field_counts.most_common()))
            summary.append("  failing event types: " + ", ".join(f"{k}={v}" for k, v in type_counts.most_common()))
        report = "\n".join(summary + [""] + lines)
        with open(a.out, "w", encoding="utf-8") as fh:
            fh.write(report + "\n")
        print("\n".join(summary))
        print(f"\nfull report written to {a.out}")
        return passed == total


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
