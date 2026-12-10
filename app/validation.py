"""Request validation: every 400 error code of Problem Statement §8.4."""
import re
from datetime import datetime

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

EVENT_TYPES = {
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE",
    "LOGIN", "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE",
    "SALARY_CREDIT", "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER",
}
MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY = MONEY_IN | MONEY_OUT

SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
           "CARD_TESTING", "DORMANT_REACTIVATION", "NONE"}


class ValidationError(Exception):
    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def parse_ts(v):
    if not isinstance(v, str) or not TS_RE.match(v):
        return None
    try:
        return datetime.fromisoformat(v)
    except ValueError:
        return None


# Field kinds -------------------------------------------------------------
def _str(v):
    return isinstance(v, str)


def _bool(v):
    return isinstance(v, bool)


def _int(v):
    return is_int(v)


def _nonneg_int(v):
    return is_int(v) and v >= 0


def _pos_int(v):
    return is_int(v) and v > 0


def _ts(v):
    return parse_ts(v) is not None


def _enum(values):
    return lambda v: isinstance(v, str) and v in values


def _date(v):
    if not isinstance(v, str) or not DATE_RE.match(v):
        return False
    try:
        datetime.strptime(v, "%Y-%m-%d")
        return True
    except ValueError:
        return False


CUSTOMER = {
    "id": _str, "segment": _enum(SEGMENTS), "age_band": _enum(AGE_BANDS),
    "account_age_days": _nonneg_int, "last_active_days": _nonneg_int,
    "avg_monthly_out": _nonneg_int, "home_geo": _str,
}
COUNTERPARTY = {"account_id": _str, "bank": _str, "name": _str}
BENEFICIARY = {"account_id": _str, "bank": _str, "name": _str}
MERCHANT = {"id": _str, "category": _str, "country": _str}

# type -> {field: checker or nested dict}
FIELDS = {
    "ANALYST_VERDICT": {"ref_seq": _pos_int, "verdict": _enum(VERDICTS)},
    "BENEFICIARY_ADD": {"customer": CUSTOMER, "beneficiary": BENEFICIARY},
    "BILL_PAY": {"customer": CUSTOMER, "account_id": _str, "amount": _pos_int, "biller_category": _str},
    "CARD_TXN": {"customer": CUSTOMER, "account_id": _str, "amount": _pos_int, "card_id": _str,
                 "merchant": MERCHANT, "entry_mode": _enum(ENTRY_MODES)},
    "DEVICE_CHANGE": {"customer": CUSTOMER, "old_device_id": _str, "new_device_id": _str},
    "LOGIN": {"customer": CUSTOMER, "device_id": _str, "geo": _str, "success": _bool},
    "MFS_CASHOUT": {"customer": CUSTOMER, "account_id": _str, "amount": _pos_int, "agent_id": _str, "geo": _str},
    "PASSWORD_RESET": {"customer": CUSTOMER, "device_id": _str, "method": _str},
    "REMITTANCE_IN": {"customer": CUSTOMER, "account_id": _str, "amount": _pos_int, "source_country": _str},
    "RULES_UPDATE": {},
    "SALARY_CREDIT": {"customer": CUSTOMER, "account_id": _str, "amount": _pos_int, "source": _str},
    "SESSION_END": {},
    "SESSION_START": {},
    "SIM_SWAP": {"customer": CUSTOMER},
    "TRANSFER": {"customer": CUSTOMER, "account_id": _str, "amount": _pos_int, "rail": _enum(RAILS),
                 "device_id": _str, "geo": _str, "counterparty": COUNTERPARTY},
}


def _check_fields(obj, spec):
    """Missing fields first (over the whole block), then types."""
    for name, chk in spec.items():
        if obj.get(name) is None:
            raise ValidationError("MISSING_FIELD")
        if isinstance(chk, dict) and isinstance(obj[name], dict):
            _check_missing_only(obj[name], chk)
    for name, chk in spec.items():
        v = obj[name]
        if isinstance(chk, dict):
            if not isinstance(v, dict):
                raise ValidationError("INVALID_FIELD")
            _check_fields(v, chk)
        elif not chk(v):
            raise ValidationError("INVALID_FIELD")


def _check_missing_only(obj, spec):
    for name, chk in spec.items():
        if obj.get(name) is None:
            raise ValidationError("MISSING_FIELD")
        if isinstance(chk, dict) and isinstance(obj[name], dict):
            _check_missing_only(obj[name], chk)


def _check_ruleset(rs):
    if rs is None:
        raise ValidationError("MISSING_FIELD")
    if not isinstance(rs, dict):
        raise ValidationError("INVALID_FIELD")
    for k in ("default", "rules"):
        if rs.get(k) is None:
            raise ValidationError("MISSING_FIELD")
    d = rs["default"]
    if not isinstance(d, dict):
        raise ValidationError("INVALID_FIELD")
    if d.get("decision") is None or d.get("reason") is None:
        raise ValidationError("MISSING_FIELD")
    if d["decision"] not in DECISIONS or d["reason"] not in REASONS:
        raise ValidationError("INVALID_FIELD")
    if not isinstance(rs["rules"], list):
        raise ValidationError("INVALID_FIELD")
    for r in rs["rules"]:
        if not isinstance(r, dict):
            raise ValidationError("INVALID_FIELD")
        for k in ("id", "priority", "enabled", "text"):
            if r.get(k) is None:
                raise ValidationError("MISSING_FIELD")
        if not (_str(r["id"]) and is_int(r["priority"]) and _bool(r["enabled"]) and _str(r["text"])):
            raise ValidationError("INVALID_FIELD")


def _check_config(cfg):
    if not isinstance(cfg, dict):
        raise ValidationError("INVALID_FIELD")
    for k in ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules"):
        if cfg.get(k) is None:
            raise ValidationError("MISSING_FIELD")
    if not (_ts(cfg["night_start"]) and _ts(cfg["night_end"])):
        raise ValidationError("INVALID_FIELD")
    if not _nonneg_int(cfg["hold_capacity_per_hour"]) or not _nonneg_int(cfg["gap_timeout_ms"]):
        raise ValidationError("INVALID_FIELD")
    if not isinstance(cfg["accounts"], list):
        raise ValidationError("INVALID_FIELD")
    for a in cfg["accounts"]:
        if not isinstance(a, dict):
            raise ValidationError("INVALID_FIELD")
        for k in ("account_id", "customer_id", "balance"):
            if a.get(k) is None:
                raise ValidationError("MISSING_FIELD")
        if not (_str(a["account_id"]) and _str(a["customer_id"]) and _nonneg_int(a["balance"])):
            raise ValidationError("INVALID_FIELD")
    _check_ruleset(cfg["rules"])


def validate_event(ev, sessions):
    """Raise ValidationError for an invalid event. `sessions` maps session_id -> Session."""
    if not isinstance(ev, dict):
        raise ValidationError("MALFORMED_JSON")
    for k in ("session_id", "seq", "type", "ts", "received_at"):
        if ev.get(k) is None:
            raise ValidationError("MISSING_FIELD")
    if not isinstance(ev["session_id"], str) or not isinstance(ev["type"], str):
        raise ValidationError("INVALID_FIELD")
    if not _pos_int(ev["seq"]):
        raise ValidationError("INVALID_FIELD")
    if not _ts(ev["ts"]) or not _ts(ev["received_at"]):
        raise ValidationError("INVALID_FIELD")
    etype = ev["type"]
    if etype not in EVENT_TYPES:
        raise ValidationError("UNKNOWN_TYPE")

    # type-specific required fields
    if etype == "SESSION_START":
        if ev.get("config") is None:
            raise ValidationError("MISSING_FIELD")
        _check_config(ev["config"])
    elif etype == "RULES_UPDATE":
        _check_ruleset(ev.get("rules"))
    else:
        _check_fields(ev, FIELDS[etype])
        if etype == "TRANSFER":
            cp = ev["counterparty"]
            if "first_seen" not in cp:
                raise ValidationError("MISSING_FIELD")
            if cp["first_seen"] is not None and not _date(cp["first_seen"]):
                raise ValidationError("INVALID_FIELD")
        if etype in ("TRANSFER", "MFS_CASHOUT"):
            memo = ev.get("memo")
            if memo is not None and not isinstance(memo, str):
                raise ValidationError("INVALID_FIELD")

    session = sessions.get(ev["session_id"])
    if etype != "SESSION_START" and session is None:
        raise ValidationError("UNKNOWN_SESSION")

    if etype in MONEY and session is not None:
        if ev["account_id"] not in session.accounts:
            raise ValidationError("UNKNOWN_ACCOUNT")
        if etype == "TRANSFER" and ev["rail"] == "INTERNAL":
            if ev["counterparty"]["account_id"] not in session.accounts:
                raise ValidationError("UNKNOWN_ACCOUNT")
