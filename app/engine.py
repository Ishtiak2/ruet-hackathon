"""Condition evaluation (Rule Language §1.3-1.4) and ruleset evaluation."""
import unicodedata

SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def _kind(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "str"
    if isinstance(v, list):
        return "list"
    if isinstance(v, dict):
        return "dict"
    return "other"


def _is_num(v):
    return _kind(v) in ("int", "float")


def _same(a, b):
    ka, kb = _kind(a), _kind(b)
    if ka in ("int", "float") and kb in ("int", "float"):
        return a == b
    return ka == kb and a == b


def _norm(s):
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(op, fv, value):
    if op == "is_missing":
        return fv is None
    if fv is None:
        return False
    if op == "eq":
        return _same(fv, value)
    if op == "neq":
        ka, kb = _kind(fv), _kind(value)
        if not ((ka == kb) or (ka in ("int", "float") and kb in ("int", "float"))):
            return False
        return fv != value
    if op in ("gt", "gte", "lt", "lte"):
        if not (_is_num(fv) and _is_num(value)):
            return False
        return {"gt": fv > value, "gte": fv >= value, "lt": fv < value, "lte": fv <= value}[op]
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        hit = any(_same(fv, x) for x in value)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(fv, str) or not isinstance(value, list):
            return False
        f = _norm(fv)
        return any(isinstance(x, str) and _norm(x) in f for x in value)
    return False


def eval_cond(cond, facts):
    if "all" in cond:
        return all(eval_cond(c, facts) for c in cond["all"])
    if "any" in cond:
        return any(eval_cond(c, facts) for c in cond["any"])
    if "not" in cond:
        return not eval_cond(cond["not"], facts)
    if cond.get("const") is not None:
        return bool(cond["const"])
    return eval_leaf(cond["op"], facts.get(cond["fact"]), cond.get("value"))


def cond_facts(cond, out):
    """Collect fact names read by a condition, in order of first appearance."""
    if "all" in cond or "any" in cond:
        for c in cond.get("all", cond.get("any")):
            cond_facts(c, out)
    elif "not" in cond:
        cond_facts(cond["not"], out)
    elif "fact" in cond:
        if cond["fact"] not in out:
            out.append(cond["fact"])
    return out


def ordered_rules(ruleset):
    rules = [r for r in ruleset["rules"] if r["enabled"]]
    return sorted(rules, key=lambda r: (r["priority"], r["id"]))


def evaluate(ruleset, facts):
    """Returns (decision, reason_codes, matched_ids, freeze)."""
    matched = []
    for r in ordered_rules(ruleset):
        if eval_cond(r["when"], facts):
            matched.append(r)
            if r["stop"]:
                break
    if not matched:
        d = ruleset["default"]
        return d["decision"], [d["reason"]], [], False
    decision = max((r["then"]["decision"] for r in matched), key=lambda d: SEVERITY[d])
    reasons = []
    for r in matched:
        rc = r["then"]["reason"]
        if rc != "NONE" and rc not in reasons:
            reasons.append(rc)
    if not reasons:
        reasons = ["NONE"]
    freeze = decision == "DECLINE" and any(
        r["then"]["decision"] == "DECLINE" and r["then"].get("freeze") for r in matched)
    return decision, reasons, [r["id"] for r in matched], freeze
