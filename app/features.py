"""Keyword table (Rule Language §2): built-in facts and history features.

FEATURES is the single source of truth: it drives both the computation and the
keyword list given to the rule compiler.
"""
from datetime import datetime, timedelta, date

from .validation import MONEY_OUT

OUT = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")

KEYS = {
    "account": ("account_id",),
    "customer": ("customer", "id"),
    "card": ("card_id",),
    "device": ("device_id",),
    "payee": ("counterparty", "account_id"),
}
KEY_WORDS = {
    "account": "same account (account_id)",
    "customer": "same customer (customer.id)",
    "card": "same card (card_id)",
    "device": "same device (device_id)",
    "payee": "same payee account (counterparty.account_id)",
}
TYPE_WORDS = {
    "TRANSFER": "transfers", "MFS_CASHOUT": "MFS cash-outs", "CARD_TXN": "card payments",
    "BILL_PAY": "bill payments", "LOGIN": "logins", "DEVICE_CHANGE": "device changes",
    "PASSWORD_RESET": "password resets", "SIM_SWAP": "SIM swaps",
}

MISSING = object()


def get_path(obj, path):
    cur = obj
    for p in path:
        if not isinstance(cur, dict) or p not in cur:
            return MISSING
        cur = cur[p]
    return MISSING if cur is None else cur


def F(agg, types, key, window=None, inc=False, field=None, filt=None, filt_desc=None):
    return dict(agg=agg, types=tuple(types), key=key, window=window, inc=inc,
                field=field, filt=filt, filt_desc=filt_desc)


def _failed(e):
    return e.get("success") is False


def _succeeded(e):
    return e.get("success") is True


FEATURES = {
    "f.agents_90m": F("distinct", ["MFS_CASHOUT"], "account", 90, True, field=("agent_id",)),
    "f.bills_20m": F("count", ["BILL_PAY"], "account", 20),
    "f.card_30m": F("count", ["CARD_TXN"], "card", 30),
    "f.card_cnt_5m": F("count", ["CARD_TXN"], "card", 5),
    "f.card_count_10m": F("count", ["CARD_TXN"], "card", 10),
    "f.card_max_120m": F("max", ["CARD_TXN"], "card", 120, True),
    "f.card_max_30m": F("max", ["CARD_TXN"], "card", 30),
    "f.card_txn_15m": F("count", ["CARD_TXN"], "card", 15),
    "f.cash_count_60m": F("count", ["MFS_CASHOUT"], "customer", 60),
    "f.cash_max_45m": F("max", ["MFS_CASHOUT"], "account", 45),
    "f.cashouts_10m": F("count", ["MFS_CASHOUT"], "account", 10),
    "f.cp_senders_30m": F("distinct", ["TRANSFER"], "payee", 30, True, field=("account_id",)),
    "f.cust_amt_60m": F("sum", ["TRANSFER", "LOGIN"], "customer", 60),
    "f.dev_big_60m": F("count", ["TRANSFER", "MFS_CASHOUT"], "device", 60,
                       filt=lambda e: isinstance(e.get("amount"), int) and e["amount"] >= 10000,
                       filt_desc="whose event.amount is at least 10000"),
    "f.dev_fail_30m": F("count", ["LOGIN"], "device", 30, filt=_failed,
                        filt_desc="whose event.success equals false"),
    "f.dev_people_60m": F("distinct", ["LOGIN", "TRANSFER"], "device", 60, field=("customer", "id")),
    "f.devices_60m": F("distinct", ["LOGIN"], "customer", 60, field=("device_id",)),
    "f.failed_25m": F("count", ["LOGIN"], "customer", 25, filt=_failed,
                      filt_desc="whose event.success equals false"),
    "f.last_memo": F("last", ["TRANSFER"], "account", field=("memo",)),
    "f.last_out_memo": F("last", ["TRANSFER", "MFS_CASHOUT"], "account", field=("memo",)),
    "f.last_reset_method": F("last", ["PASSWORD_RESET"], "customer", field=("method",)),
    "f.mins_since_device_change": F("mins_since", ["DEVICE_CHANGE"], "customer"),
    "f.mins_since_fail": F("mins_since", ["LOGIN"], "customer", filt=_failed,
                           filt_desc="whose event.success equals false"),
    "f.mins_since_login": F("mins_since", ["LOGIN"], "customer", filt=_succeeded,
                            filt_desc="whose event.success equals true"),
    "f.mins_since_out": F("mins_since", OUT, "account"),
    "f.mins_since_reset": F("mins_since", ["PASSWORD_RESET"], "customer"),
    "f.mins_since_sim_swap": F("mins_since", ["SIM_SWAP"], "customer"),
    "f.new_device": F("last", ["DEVICE_CHANGE"], "customer", field=("new_device_id",)),
    "f.out_cnt_60m": F("count", OUT, "account", 60),
    "f.out_new_sum_90m": F("sum", ["TRANSFER"], "account", 90,
                           filt=lambda e: get_path(e, ("counterparty", "first_seen")) is MISSING,
                           filt_desc="whose event.counterparty.first_seen is missing or null"),
    "f.out_sum_30m_inc": F("sum", OUT, "account", 30, True),
    "f.payers_60m": F("distinct", ["TRANSFER"], "payee", 60, field=("account_id",)),
    "f.senders_15m": F("distinct", ["TRANSFER"], "payee", 15, True, field=("account_id",)),
    "f.senders_to_cp_60m": F("distinct", ["TRANSFER"], "payee", 60, True, field=("account_id",)),
    "f.small_card_10m": F("count", ["CARD_TXN"], "card", 10,
                          filt=lambda e: isinstance(e.get("amount"), int) and e["amount"] <= 100,
                          filt_desc="whose event.amount is at most 100"),
    "f.tr_max_60m": F("max", ["TRANSFER"], "account", 60),
}
for _n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_n}m"] = F("count", ["LOGIN"], "customer", _n, filt=_failed,
                                            filt_desc="whose event.success equals false")
for _n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_n}m"] = F("count", OUT, "account", _n)
for _n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_n}m"] = F("sum", OUT, "account", _n)

BUILTINS = {
    "account.balance": "integer. What the customer could still spend from account_id just before this event (available balance).",
    "txn.hour": "integer 0-23. The hour a clock in Dhaka showed when the event happened.",
    "txn.geo_is_home": "boolean. Whether the event's geo is exactly customer.home_geo.",
    "txn.amount_pct_of_monthly_avg": "integer. floor(amount x 100 / max(1, avg_monthly_out)): the amount as a percentage of the customer's average monthly outgoing amount.",
    "counterparty.is_new": "boolean. Whether this is a transfer to a payee this customer has never paid before (first_seen is null).",
    "counterparty.first_seen_days": "integer. How many days ago, counted on a calendar in Dhaka, the customer first paid this payee. Missing if first_seen is null.",
    "counterparty.confirmed_fraud": "boolean. Whether the bank's analysts have confirmed this payee as a fraudster (a FRAUD verdict on an earlier transfer to it).",
    "counterparty.mins_since_beneficiary_add": "integer. Full minutes since this customer last added this payee as a beneficiary. Missing if never.",
}

EVENT_FIELDS = {
    "event.type": "The event type (LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY, SALARY_CREDIT, REMITTANCE_IN, ANALYST_VERDICT).",
    "event.amount": "The amount in whole Taka.",
    "event.account_id": "The customer's own account at the bank.",
    "event.customer.id": "The customer.",
    "event.customer.segment": "STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY or GENERAL.",
    "event.customer.age_band": "18-25, 26-35, 36-45, 46-59 or 60+ (strings).",
    "event.customer.account_age_days": "Days since the customer's account was opened.",
    "event.customer.last_active_days": "Days since the customer was last active before tonight.",
    "event.customer.avg_monthly_out": "The customer's average monthly outgoing amount in Taka.",
    "event.customer.home_geo": "The customer's usual city or district.",
    "event.geo": "Where this event was made (transfer, MFS cash-out, login).",
    "event.device_id": "The device used (transfer, login, password reset).",
    "event.rail": "The transfer rail: NPSB, BEFTN, RTGS or INTERNAL.",
    "event.memo": "Free text the customer wrote on a transfer or MFS cash-out; may be absent or null.",
    "event.counterparty.account_id": "The payee's account (transfer).",
    "event.counterparty.bank": "The payee's bank (transfer).",
    "event.counterparty.name": "The payee's name (transfer).",
    "event.counterparty.first_seen": "The date this customer first paid this payee, or null if never (transfer).",
    "event.agent_id": "The MFS agent who paid the cash out.",
    "event.card_id": "The card used (card payment).",
    "event.merchant.id": "The merchant (card payment).",
    "event.merchant.category": "What the merchant sells, e.g. GROCERY (card payment).",
    "event.merchant.country": "The merchant's country, e.g. BD (card payment).",
    "event.entry_mode": "How the card was used: ONLINE or POS.",
    "event.biller_category": "What kind of bill, e.g. ELECTRICITY (bill payment).",
    "event.source": "Who paid the salary (salary credit).",
    "event.source_country": "Where the remittance came from (incoming remittance).",
    "event.success": "Whether the login worked (login).",
    "event.old_device_id": "The device before the change (device change).",
    "event.new_device_id": "The device after the change (device change).",
    "event.method": "How the password was reset, e.g. SMS_OTP or CALL_CENTER (password reset).",
    "event.beneficiary.account_id": "The account saved as a payee (beneficiary add).",
    "event.beneficiary.bank": "The saved payee's bank (beneficiary add).",
    "event.beneficiary.name": "The saved payee's name (beneficiary add).",
    "event.ref_seq": "The seq of the earlier event the verdict is about (analyst verdict).",
    "event.verdict": "FRAUD or LEGIT (analyst verdict).",
}

KNOWN_FACTS = set(FEATURES) | set(BUILTINS) | set(EVENT_FIELDS)


def describe_feature(name):
    s = FEATURES[name]
    types = ", ".join(TYPE_WORDS[t] for t in s["types"])
    tcodes = ", ".join(s["types"])
    filt = f" {s['filt_desc']}" if s["filt_desc"] else ""
    win = (f", whose time is in the {s['window']} minutes before this event (both ends included)"
           if s["window"] else "")
    cur = "The current event also counts if it qualifies." if s["inc"] else "The current event does not count."
    agg = s["agg"]
    if agg == "count":
        return f"Number of earlier {types} ({tcodes}) of the {KEY_WORDS[s['key']]}{filt}{win}. {cur} 0 if none."
    if agg == "sum":
        return f"Sum of event.amount over the earlier {types} ({tcodes}) of the {KEY_WORDS[s['key']]}{filt}{win}. {cur} 0 if none."
    if agg == "max":
        return f"Largest event.amount among the earlier {types} ({tcodes}) of the {KEY_WORDS[s['key']]}{filt}{win}. {cur} Missing if none."
    if agg == "distinct":
        fld = "event." + ".".join(s["field"])
        return f"Number of different values of {fld} among the earlier {types} ({tcodes}) of the {KEY_WORDS[s['key']]}{filt}{win}. {cur} 0 if none."
    if agg == "last":
        fld = "event." + ".".join(s["field"])
        return f"The {fld} of the latest earlier event among the {types} ({tcodes}) of the {KEY_WORDS[s['key']]}{filt}. Missing if none."
    if agg == "mins_since":
        return f"Whole minutes, rounded down, from the latest earlier event among the {types} ({tcodes}) of the {KEY_WORDS[s['key']]}{filt} to this event. Missing if there is none."
    return ""


# ----------------------------------------------------------------------------
# Computation

def _typed(v):
    """Distinct-value key: values of different types differ."""
    return (type(v).__name__, v)


def compute_feature(name, ev, t, history):
    """history: list of (event_dict, ts_datetime) in seq order, excluding the current event."""
    s = FEATURES[name]
    kp = KEYS[s["key"]]
    key = get_path(ev, kp)
    if key is MISSING:
        return None
    types = s["types"]
    filt = s["filt"]
    agg = s["agg"]
    win = s["window"]
    lo = t - timedelta(minutes=win) if win else None

    def qualifies(e, et):
        if e.get("type") not in types:
            return False
        k = get_path(e, kp)
        if k is MISSING or _typed(k) != _typed(key):
            return False
        if filt is not None and not filt(e):
            return False
        if lo is not None and not (lo <= et <= t):
            return False
        return True

    if agg in ("last", "mins_since"):
        for e, et in reversed(history):
            if qualifies(e, et):
                if agg == "mins_since":
                    return int((t - et).total_seconds() // 60)
                v = get_path(e, s["field"])
                return None if v is MISSING else v
        return None

    items = [(e, et) for e, et in history if qualifies(e, et)]
    if s["inc"] and qualifies(ev, t):
        items.append((ev, t))
    if agg == "count":
        return len(items)
    if agg == "sum":
        return sum(e["amount"] for e, _ in items
                   if isinstance(e.get("amount"), int) and not isinstance(e.get("amount"), bool))
    if agg == "max":
        vals = [e["amount"] for e, _ in items
                if isinstance(e.get("amount"), int) and not isinstance(e.get("amount"), bool)]
        return max(vals) if vals else None
    if agg == "distinct":
        vals = set()
        for e, _ in items:
            v = get_path(e, s["field"])
            if v is not MISSING:
                vals.add(_typed(v))
        return len(vals)
    return None


def compute_builtin(name, ev, t, session):
    etype = ev.get("type")
    if etype not in MONEY_OUT:
        return None
    if name == "account.balance":
        return session.balances.get(ev["account_id"])
    if name == "txn.hour":
        return t.hour
    if name == "txn.geo_is_home":
        geo = ev.get("geo")
        if geo is None:
            return None
        home = get_path(ev, ("customer", "home_geo"))
        return geo == (None if home is MISSING else home)
    if name == "txn.amount_pct_of_monthly_avg":
        avg = get_path(ev, ("customer", "avg_monthly_out"))
        avg = avg if isinstance(avg, int) else 0
        return (ev["amount"] * 100) // max(1, avg)
    if etype != "TRANSFER":
        return None
    cp = ev.get("counterparty") or {}
    if name == "counterparty.is_new":
        return cp.get("first_seen") is None
    if name == "counterparty.first_seen_days":
        fs = cp.get("first_seen")
        if fs is None:
            return None
        return (t.date() - date.fromisoformat(fs)).days
    if name == "counterparty.confirmed_fraud":
        return cp.get("account_id") in session.confirmed_fraud
    if name == "counterparty.mins_since_beneficiary_add":
        cid = get_path(ev, ("customer", "id"))
        payee = cp.get("account_id")
        for e, et in reversed(session.history):
            if (e.get("type") == "BENEFICIARY_ADD"
                    and get_path(e, ("customer", "id")) == cid
                    and get_path(e, ("beneficiary", "account_id")) == payee):
                return int((t - et).total_seconds() // 60)
        return None
    return None


def compute_fact(name, ev, t, session):
    """Value of any fact keyword for the current event; None means missing."""
    if name in FEATURES:
        return compute_feature(name, ev, t, session.history)
    if name in BUILTINS:
        return compute_builtin(name, ev, t, session)
    if name.startswith("event."):
        if name not in EVENT_FIELDS:
            return None
        v = get_path(ev, tuple(name[6:].split(".")))
        return None if v is MISSING else v
    return None
