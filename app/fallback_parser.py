"""Best-effort deterministic parser for the desk's English (Rule Language §1.7).

Used only when the LLM cannot be reached in time. It understands the fixed conventions
(boundary words, grouping words, lists, quoted values) and a phrase table for keywords.
Raises ValueError when unsure; the caller then falls back further.
"""
import re

from .compiler_outcome import parse_outcome

ENUMS = {
    "event.rail": {"RTGS": r"\brtgs\b", "NPSB": r"\bnpsb\b", "BEFTN": r"\bbeftn\b", "INTERNAL": r"\binternal\b"},
    "event.customer.segment": {"STUDENT": r"\bstudents?\b", "SALARIED": r"\bsalaried\b",
                               "BUSINESS": r"\bbusiness\b", "ELDERLY": r"\belderly\b",
                               "EXPAT_FAMILY": r"\bexpat", "GENERAL": r"\bgeneral\b"},
    "event.entry_mode": {"ONLINE": r"\bonline\b", "POS": r"point of sale|\bpos\b|in person"},
}
TYPES = [("TRANSFER", r"\btransfer\b"), ("MFS_CASHOUT", r"cash[- ]?out"), ("CARD_TXN", r"card payment"),
         ("BILL_PAY", r"bill payment")]

MASK_RE = re.compile(r'"[^"]*"|\([^()]*\)')


def _mask(s):
    store = []

    def rep(m):
        store.append(m.group(0))
        return f"\x00{len(store) - 1}\x00"
    s = MASK_RE.sub(rep, s)
    for w in ("or more", "or less", "or null"):
        s = re.sub(w, w.replace(" ", "\x01"), s, flags=re.I)
    return s, store


def _unmask(s, store):
    s = s.replace("\x01", " ")
    return re.sub(r"\x00(\d+)\x00", lambda m: store[int(m.group(1))], s)


def _window(s):
    m = re.search(r"(\d+)\s*minutes?\s+before", s)
    return int(m.group(1)) if m else None


def _num_op(s):
    """Return (op, number) from boundary words."""
    pats = [
        (r"(-?\d+)\s*(?:taka|minutes?|percent|%|days?|times?|payments?|logins?|cash-outs?)?(?:\s+ago)?\s+or\x01?\s*more", "gte"),
        (r"at least\s+(-?\d+)", "gte"),
        (r"(-?\d+)\s*(?:taka|minutes?|percent|%|days?|times?)?(?:\s+ago)?\s+or\x01?\s*less", "lte"),
        (r"no more than\s+(-?\d+)", "lte"),
        (r"more than\s+(-?\d+)", "gt"),
        (r"less than\s+(-?\d+)", "lt"),
        (r"fewer than\s+(-?\d+)", "lt"),
        (r"(?:not equal to|something other than)\s+(?:the number\s+)?(-?\d+)", "neq"),
        (r"(?:equal to|equals|exactly|is)\s+(?:the number\s+)?(-?\d+)", "eq"),
    ]
    for p, op in pats:
        m = re.search(p, s, re.I)
        if m:
            return op, int(m.group(1))
    return None


def _quoted(s):
    return re.findall(r'"([^"]*)"', s)


FEATURE_PHRASES = [
    # (regex, keyword or callable(s)->keyword)
    (r"sim\b.*swap|swapped", "f.mins_since_sim_swap"),
    (r"password.*reset.*(method|how|by)|reset method|method.*reset", "f.last_reset_method"),
    (r"password.*reset", "f.mins_since_reset"),
    (r"device change|changed (?:their|the) device|moved the account.*device", None),  # resolved below
    (r"beneficiar|saved (?:this|the) payee|added (?:this|the) payee", "counterparty.mins_since_beneficiary_add"),
    (r"confirmed.*fraud|fraudster", "counterparty.confirmed_fraud"),
    (r"never paid|new payee|first time.*pa(y|id)", "counterparty.is_new"),
    (r"first paid.*days|days ago.*first paid|days since.*first paid", "counterparty.first_seen_days"),
]


def _leaf_fact(s):
    l = s.lower()
    w = _window(l)
    cur = bool(re.search(r"including this one|counting this one|this one too|also counts|including the current|counting this", l))
    if re.search(r"not counting|does not count|doesn't count|excluding this|not including", l):
        cur = False
    out_kinds = bool(re.search(r"outgoing payment", l))
    if re.search(r"never paid|had not paid", l) and re.search(r"total|sum|add up", l):
        return "f.out_new_sum_90m"
    if re.search(r"logins?", l) and re.search(r"total|sum|add up", l) and "transfer" in l:
        return "f.cust_amt_60m"
    if "device" in l and "10000" in l:
        return "f.dev_big_60m"
    if re.search(r"sim\b", l):
        return "f.mins_since_sim_swap"
    if "beneficiar" in l or re.search(r"(saved|added) (this|the) payee", l):
        return "counterparty.mins_since_beneficiary_add"
    if "fraudster" in l or "confirmed" in l:
        return "counterparty.confirmed_fraud"
    if re.search(r"never paid|has paid (?:this payee )?before|paid before", l):
        return "counterparty.is_new"
    if re.search(r"first paid", l):
        return "counterparty.first_seen_days"
    if "password" in l or "reset" in l:
        if "method" in l or re.search(r"\bby\b|\bvia\b|how", l):
            return "f.last_reset_method"
        return "f.mins_since_reset"
    if "device change" in l or "changed device" in l or "new device" in l:
        if "minutes" in l and ("since" in l or "ago" in l):
            return "f.mins_since_device_change"
        return "f.new_device"
    if re.search(r"fail", l) and "log" in l:
        if "device" in l:
            return "f.dev_fail_30m"
        if re.search(r"since|ago", l) and w is None:
            return "f.mins_since_fail"
        if w == 25:
            return "f.failed_25m"
        return f"f.failed_logins_{w}m"
    if re.search(r"logged in|successful login|last login", l) and not re.search(r"different|distinct", l):
        return "f.mins_since_login"
    if out_kinds:
        if re.search(r"since|ago", l) and w is None:
            return "f.mins_since_out"
        if re.search(r"total|sum|add up|altogether|amounts", l):
            if cur and w == 30:
                return "f.out_sum_30m_inc"
            return f"f.out_sum_{w}m"
        if w == 60:
            return "f.out_cnt_60m"
        return f"f.out_count_{w}m"
    if "never" in l and "payee" in l and "sum" in l:
        return "f.out_new_sum_90m"
    if "card" in l and re.search(r"card payments?", l) and w:
        if re.search(r"largest|biggest|highest|maximum", l):
            return f"f.card_max_{w}m"
        if re.search(r"\b100\b", l) and w == 10:
            return "f.small_card_10m"
        return {5: "f.card_cnt_5m", 10: "f.card_count_10m", 15: "f.card_txn_15m", 30: "f.card_30m"}.get(w)
    if "cash-out" in l or "cash out" in l or "cashout" in l:
        if "agent" in l:
            return "f.agents_90m"
        if re.search(r"largest|biggest|highest", l):
            return "f.cash_max_45m"
        if "customer" in l and w == 60:
            return "f.cash_count_60m"
        return "f.cashouts_10m"
    if "bill payment" in l and w:
        return "f.bills_20m"
    if "payee" in l and re.search(r"different|distinct", l):
        if w == 60:
            return "f.senders_to_cp_60m" if cur else "f.payers_60m"
        if w == 30:
            return "f.cp_senders_30m"
        return "f.senders_15m"
    if "device" in l and re.search(r"different|distinct", l) and re.search(r"logins?|logged in|log in", l):
        after = re.split(r"different|distinct", l, 1)[1]
        if re.match(r"\s*(customers|people|users)", after):
            return "f.dev_people_60m"
        return "f.devices_60m"
    if "device" in l and "10000" in l:
        return "f.dev_big_60m"
    if re.search(r"largest|biggest|highest", l) and "transfer" in l:
        return "f.tr_max_60m"
    if "memo" in l and re.search(r"last|latest|previous", l):
        return "f.last_out_memo" if "cash" in l else "f.last_memo"
    if "memo" in l:
        return "event.memo"
    if re.search(r"percent|% of", l):
        return "txn.amount_pct_of_monthly_avg"
    if re.search(r"\bhour\b|o'clock", l):
        return "txn.hour"
    if re.search(r"home|usual (city|district|place)", l) and re.search(r"geo|city|district|place|from", l):
        return "txn.geo_is_home"
    if re.search(r"balance|could still spend|available", l):
        return "account.balance"
    if re.search(r"last active|inactive|dormant for|been active", l):
        return "event.customer.last_active_days"
    if re.search(r"account (was )?opened|account age|old is the account|days old", l):
        return "event.customer.account_age_days"
    if re.search(r"average monthly", l):
        return "event.customer.avg_monthly_out"
    if re.search(r"merchant.*country|country of the merchant", l):
        return "event.merchant.country"
    if re.search(r"merchant.*(category|sells)|kind of merchant", l):
        return "event.merchant.category"
    if re.search(r"biller|kind of bill|bill category", l):
        return "event.biller_category"
    if re.search(r"remittance.*from|source country|came from", l):
        return "event.source_country"
    if re.search(r"\bagent\b", l):
        return "event.agent_id"
    if re.search(r"payee'?s? bank|bank of the payee", l):
        return "event.counterparty.bank"
    if re.search(r"payee'?s? name|name of the payee", l):
        return "event.counterparty.name"
    if re.search(r"\bamount\b", l):
        return "event.amount"
    if re.search(r"\brail\b|sent by|over (rtgs|npsb|beftn|internal)", l):
        return "event.rail"
    if re.search(r"segment|elderly|students?|salaried|expat|business customer", l):
        return "event.customer.segment"
    if re.search(r"aged|age band|years old", l):
        return "event.customer.age_band"
    if re.search(r"online|point of sale|entry mode", l):
        return "event.entry_mode"
    if re.search(r"\bwhere\b|\bmade (in|from)\b|\bgeo\b|city|district", l):
        return "event.geo"
    return None


def parse_leaf(s):
    raw = s
    l = s.lower().strip()
    neg_group = False
    m = re.match(r"it is not the case that\s+(.*)$", l)
    if m:
        neg_group = True
    fact = _leaf_fact(l)
    if fact is None:
        raise ValueError(f"no keyword for: {raw}")
    if fact.endswith("_Nonem") or "None" in fact:
        raise ValueError("no window")
    q = _quoted(raw)
    if "is missing or null" in l or re.search(r"missing or null", l):
        return {"fact": fact, "op": "is_missing", "value": None}
    if "contains any of these" in l:
        return {"fact": fact, "op": "contains_any", "value": q}
    if re.search(r"is none of|is not one of", l):
        return {"fact": fact, "op": "not_in", "value": q}
    if re.search(r"is one of|is any of", l) and "empty list" not in l:
        return {"fact": fact, "op": "in", "value": q}
    if "empty list" in l:
        return {"fact": fact, "op": "in", "value": []}
    mn = re.search(r"(not equal to|something other than|equals?|equal to|is)\s+the number\s+(-?\d+)", l)
    if mn:
        neg = mn.group(1) in ("not equal to", "something other than")
        return {"fact": fact, "op": "neq" if neg else "eq", "value": int(mn.group(2))}
    mb = re.search(r"\b(?:is|equals?|equal to)\s+(true|false)\b", l)
    if mb and fact in ("counterparty.is_new", "counterparty.confirmed_fraud", "txn.geo_is_home", "event.success"):
        neg = re.search(r"not equal|other than", l)
        return {"fact": fact, "op": "neq" if neg else "eq", "value": mb.group(1) == "true"}
    if fact == "counterparty.is_new":
        val = not re.search(r"has paid (this payee )?before|already paid", l) or "never" in l
        return {"fact": fact, "op": "eq", "value": bool(val)}
    if fact == "counterparty.confirmed_fraud":
        neg = re.search(r"\bnot\b|\bno\b|never", l)
        return {"fact": fact, "op": "eq", "value": not neg}
    if fact == "txn.geo_is_home":
        neg = re.search(r"\bnot\b|outside|away|other than|differs", l)
        return {"fact": fact, "op": "eq", "value": not neg}
    for f, vals in ENUMS.items():
        if fact == f:
            hits = [v for v, rx in vals.items() if re.search(rx, l)]
            if len(hits) == 1:
                op = "neq" if re.search(r"not equal|other than|\bnot\b", l) else "eq"
                return {"fact": fact, "op": op, "value": hits[0]}
    if fact == "event.customer.age_band":
        for band in ("18-25", "26-35", "36-45", "46-59"):
            if band in l:
                return {"fact": fact, "op": "eq", "value": band}
        if re.search(r"60 or more|60\+|over 60|60 and (over|above)", l):
            return {"fact": fact, "op": "eq", "value": "60+"}
    if q and fact.startswith(("event.", "f.last", "f.new")):
        op = "neq" if re.search(r"not equal|other than", l) else "eq"
        return {"fact": fact, "op": op, "value": q[0]}
    # typed literals
    m = re.search(r'the string\s+"([^"]*)"', raw)
    if m:
        op = "neq" if re.search(r"not equal|other than", l) else "eq"
        return {"fact": fact, "op": op, "value": m.group(1)}
    if re.search(r"\b(is|equals?|equal to)\s+true\b", l):
        return {"fact": fact, "op": "neq" if "not" in l else "eq", "value": True}
    if re.search(r"\b(is|equals?|equal to)\s+false\b", l):
        return {"fact": fact, "op": "neq" if "not" in l else "eq", "value": False}
    # thresholds that belong to a feature's own definition, not to the comparison
    l = re.sub(r"\b(?:of|whose amount (?:is|was))\s+\d+\s*(?:taka\s+)?or\s+(?:less|more)\b", " ", l)
    l = re.sub(r"\b(?:of|whose amount (?:is|was))\s+(?:at least|at most|no more than)\s+\d+\s*(?:taka)?", " ", l)
    no = _num_op(_mask(l)[0].replace("\x01", " ") if False else l)
    if no:
        op, n = no
        if fact.startswith(("f.mins_since", "counterparty.mins_since")) and re.search(r"ago or less|within", l):
            op = "lte"
        return {"fact": fact, "op": op, "value": n}
    raise ValueError(f"no operator for: {raw}")


def _strip_lead(s):
    s = s.strip().strip(",;.:").strip()
    s = re.sub(r"^(and|or|also|then|plus)\s+", "", s, flags=re.I)
    s = re.sub(r"^(on top of (both|all|each) of (those|these|that),?\s*)", "", s, flags=re.I)
    s = re.sub(r"^(that\s+)", "", s, flags=re.I)
    return s.strip()


def _split_top(s, word):
    """Split masked text on a top-level connective ('and'/'or'), also on commas/semicolons."""
    parts = re.split(rf",?\s*;\s*|,\s+{word}\s+|\s+{word}\s+|,\s+", s)
    return [p for p in (x.strip() for x in parts) if p]


GROUP_START = r"(?:both|either|all of|any one of|any of|at least one of|(?:two|three|four|five|\d+) things)\b"
TOP_SPLIT = re.compile(r",\s+and\s+|\s+and\s+(?=(?:on top|either|both|it is not|the|their|this|it'?s|its|that|a|an)\b)", re.I)


def parse_cond(s, store):
    s = _strip_lead(s)
    l = s.lower()
    m = re.match(r"it is not the case that\s+(.*)$", s, re.I | re.S)
    if m:
        rest = m.group(1)
        if re.match(GROUP_START, rest, re.I):
            return {"not": parse_cond(rest, store)}
        parts = TOP_SPLIT.split(rest)
        if len(parts) > 1:
            return {"all": [{"not": parse_cond(parts[0], store)}] + [parse_cond(p, store) for p in parts[1:]]}
        return {"not": parse_cond(rest, store)}
    if not re.match(GROUP_START, s, re.I):
        parts = TOP_SPLIT.split(s)
        if len(parts) > 1:
            return {"all": [parse_cond(p, store) for p in parts]}
    m = re.match(r"both\s+(.*?)\s+and\s+(.*)$", s, re.I | re.S)
    if m:
        return {"all": [parse_cond(m.group(1), store), parse_cond(m.group(2), store)]}
    m = re.match(r"either\s+(.*?)\s+or\s+(.*)$", s, re.I | re.S)
    if m:
        return {"any": [parse_cond(m.group(1), store), parse_cond(m.group(2), store)]}
    m = re.match(r"(?:all of these|all of the following|(?:two|three|four|five|\d+) things(?: come together| hold| are true)?)\s*(?:are true|hold)?\s*:\s*(.*)$", s, re.I | re.S)
    if m:
        return {"all": [parse_cond(p, store) for p in _split_top(m.group(1), "and")]}
    m = re.match(r"(?:any one of these|any of these|any one of the following|at least one of these)\s*(?:is true|holds)?\s*:\s*(.*)$", s, re.I | re.S)
    if m:
        return {"any": [parse_cond(p, store) for p in _split_top(m.group(1), "or")]}
    if re.search(r"all of an empty list", l):
        return {"all": []}
    if re.search(r"any (one )?of an empty list", l):
        return {"any": []}
    return parse_leaf(_unmask(s, store))


_OUT_PATTERNS = [
    r"\b(then\s+)?(approve|hold|decline) it\b.*$",
]


def parse_rule(text):
    oc = parse_outcome(text)
    if not (oc["decision"] and oc["reason"] and oc["stop"] is not None):
        raise ValueError("outcome unclear")
    t = text.replace("’", "'").replace("“", '"').replace("”", '"')
    masked, store = _mask(t)
    # drop trailing stop sentences
    masked = re.sub(r"(?:^|(?<=\.))\s*(once that matches|after that|if it matches|when it matches)[^.]*\.?\s*$", "", masked, flags=re.I)
    masked = re.sub(r"\s*(and\s+)?(don't|do not) check any further rules\.?|\s*(and\s+)?keep checking the rest\.?", "", masked, flags=re.I)
    masked = re.sub(r",?\s*(and\s+)?freeze the account", "", masked, flags=re.I)
    masked = re.sub(r"(\s*,\s*){2,}", ", ", masked)
    masked = masked.strip().rstrip(".,").strip()
    dec = r"(?:approve|hold|decline) it(?: for (?:the )?analysts?)?(?: (?:as (?:an? )?[a-z -]+?|with no fraud reason))?"
    m = re.match(rf"^(?:if|when)\s+(.*?),?\s+(?:then\s+)?{dec}\s*[,.]?\s*$", masked, re.I | re.S)
    if m:
        cond = m.group(1)
    else:
        m = re.match(rf"^{dec}\s*,?\s*(?:when|if|whenever)\s+(.*)$", masked, re.I | re.S)
        if not m:
            raise ValueError("cannot split condition and outcome")
        cond = m.group(1)
    cond = re.sub(r"^(?:all|both|these)?\s*(two|three|four|five) things come together\s*:", r"\1 things:", cond.strip(), flags=re.I)
    when = parse_cond(cond, store)
    return {"when": when,
            "then": {"decision": oc["decision"], "reason": oc["reason"],
                     "freeze": oc["freeze"] and oc["decision"] == "DECLINE"},
            "stop": oc["stop"]}
