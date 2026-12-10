"""Deterministic parse of a rule's outcome words (Rule Language §1.7)."""
import re

# --------------------------------------------------------------------------- outcome
_DEC_RE = {
    "DECLINE": re.compile(r"\bdecline\b", re.I),
    "HOLD": re.compile(r"\bhold\b", re.I),
    "APPROVE": re.compile(r"\bapprove\b", re.I),
}
_REASON_RE = [
    ("ACCOUNT_TAKEOVER", re.compile(r"account[\s-]+takeover", re.I)),
    ("MULE_ACTIVITY", re.compile(r"mule\s+activity", re.I)),
    ("SOCIAL_ENGINEERING_SCAM", re.compile(r"social[\s-]+engineering\s+scam", re.I)),
    ("CARD_TESTING", re.compile(r"card\s+testing", re.I)),
    ("DORMANT_REACTIVATION", re.compile(r"dormant\s+reactivation", re.I)),
    ("NONE", re.compile(r"no\s+fraud\s+reason", re.I)),
]
_STOP_RE = re.compile(r"(don['’`]?t|do\s+not|never)\s+(check|evaluate|look\s+at)\s+any\s+(further|more|other|later)", re.I)
_CONT_RE = re.compile(r"keep\s+checking|continue\s+checking|keep\s+going|check\s+the\s+rest", re.I)
_FREEZE_RE = re.compile(r"\bfreez(e|es|ing)\b", re.I)


def _strip_quoted(text):
    return re.sub(r'"[^"]*"|“[^”]*”', '""', text)


def parse_outcome(text):
    """Deterministic outcome parse. Returns dict with keys possibly None when unsure."""
    t = _strip_quoted(text)
    decs = [d for d, rx in _DEC_RE.items() if rx.search(t)]
    reasons = [r for r, rx in _REASON_RE if rx.search(t)]
    stop = None
    if _STOP_RE.search(t) and not _CONT_RE.search(t):
        stop = True
    elif _CONT_RE.search(t) and not _STOP_RE.search(t):
        stop = False
    return {
        "decision": decs[0] if len(decs) == 1 else None,
        "reason": reasons[0] if len(reasons) == 1 else None,
        "freeze": bool(_FREEZE_RE.search(t)),
        "stop": stop,
    }


