"""Request validation: turns a raw body into a clean event or an ApiError."""
import json
import re
from datetime import date, datetime


class ApiError(Exception):
    def __init__(self, status, code, detail=""):
        super().__init__(f"{status} {code} {detail}")
        self.status, self.code, self.detail = status, code, detail


def missing(path):
    return ApiError(400, "MISSING_FIELD", path)


def invalid(path):
    return ApiError(400, "INVALID_FIELD", path)


TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00", re.ASCII)
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _text(v):
    return isinstance(v, str)


def _ident(v):
    return isinstance(v, str) and v != ""


def _pos(v):
    return is_int(v) and v > 0


def _nonneg(v):
    return is_int(v) and v >= 0


def _bool(v):
    return isinstance(v, bool)


def _ts(v):
    if not isinstance(v, str) or not TS_RE.fullmatch(v):
        return False
    try:
        datetime.fromisoformat(v)
        return True
    except ValueError:
        return False


def _date(v):
    if not isinstance(v, str) or not DATE_RE.fullmatch(v):
        return False
    try:
        date.fromisoformat(v)
        return True
    except ValueError:
        return False


def _enum(*values):
    return lambda v: isinstance(v, str) and v in values


class Opt:
    """Field that may be null; `required` says whether the key itself must exist."""

    def __init__(self, check, required=False):
        self.check, self.required = check, required


CUSTOMER = {
    "id": _ident,
    "segment": _enum("STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"),
    "age_band": _enum("18-25", "26-35", "36-45", "46-59", "60+"),
    "account_age_days": _nonneg,
    "last_active_days": _nonneg,
    "avg_monthly_out": _nonneg,
    "home_geo": _text,
}
COUNTERPARTY = {
    "account_id": _ident,
    "bank": _text,
    "name": _text,
    "first_seen": Opt(_date, required=True),
}
MONEY = {"customer": CUSTOMER, "account_id": _text, "amount": _pos}

SCHEMAS = {
    "ANALYST_VERDICT": {"ref_seq": _pos, "verdict": _enum("FRAUD", "LEGIT")},
    "BENEFICIARY_ADD": {
        "customer": CUSTOMER,
        "beneficiary": {"account_id": _ident, "bank": _text, "name": _text},
    },
    "BILL_PAY": {**MONEY, "biller_category": _text},
    "CARD_TXN": {
        **MONEY,
        "card_id": _ident,
        "merchant": {"id": _text, "category": _text, "country": _text},
        "entry_mode": _enum("ONLINE", "POS"),
    },
    "DEVICE_CHANGE": {"customer": CUSTOMER, "old_device_id": _text, "new_device_id": _text},
    "LOGIN": {"customer": CUSTOMER, "device_id": _ident, "geo": _text, "success": _bool},
    "MFS_CASHOUT": {**MONEY, "agent_id": _ident, "geo": _text, "memo": Opt(_text)},
    "PASSWORD_RESET": {"customer": CUSTOMER, "device_id": _ident, "method": _text},
    "REMITTANCE_IN": {**MONEY, "source_country": _text},
    "RULES_UPDATE": {"rules": None},
    "SALARY_CREDIT": {**MONEY, "source": _text},
    "SESSION_END": {},
    "SESSION_START": {"config": None},
    "SIM_SWAP": {"customer": CUSTOMER},
    "TRANSFER": {
        **MONEY,
        "rail": _enum("NPSB", "BEFTN", "RTGS", "INTERNAL"),
        "device_id": _ident,
        "geo": _text,
        "counterparty": COUNTERPARTY,
        "memo": Opt(_text),
    },
}
CONFIG = {
    "night_start": _ts,
    "night_end": _ts,
    "hold_capacity_per_hour": _nonneg,
    "gap_timeout_ms": _nonneg,
}
ACCOUNT = {"account_id": _ident, "customer_id": _ident, "balance": _nonneg}
DECISION = _enum("APPROVE", "HOLD", "DECLINE")
RULE = {"id": _text, "priority": is_int, "enabled": _bool, "text": _text}

MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}


def _no_constant(name):
    raise ValueError(f"{name} is not JSON")


def parse_body(raw):
    try:
        body = json.loads(raw.decode("utf-8"), parse_constant=_no_constant)
    except (ValueError, RecursionError):
        raise ApiError(400, "MALFORMED_JSON") from None
    if not isinstance(body, dict):
        raise ApiError(400, "MALFORMED_JSON")
    return body


def _clean(obj, schema, path=""):
    """Check obj against schema. Returns only the listed fields: the rest is ignored."""
    if not isinstance(obj, dict):
        raise invalid(path)
    out = {}
    for name, check in schema.items():
        here = f"{path}.{name}" if path else name
        value = obj.get(name)
        if isinstance(check, Opt):
            if check.required and name not in obj:
                raise missing(here)
            if value is None:
                out[name] = None
                continue
            check = check.check
        elif value is None:
            raise missing(here)
        if isinstance(check, dict):
            out[name] = _clean(value, check, here)
        elif not check(value):
            raise invalid(here)
        else:
            out[name] = value
    return out


def _clean_ruleset(rules, path):
    out = _clean(rules, {"version": _text, "default": {"decision": DECISION, "reason": _text}}, path)
    items = rules.get("rules")
    if items is None:
        raise missing(path + ".rules")
    if not isinstance(items, list):
        raise invalid(path + ".rules")
    out["rules"] = [_clean(r, RULE, f"{path}.rules[{i}]") for i, r in enumerate(items)]
    return out


def validate(body):
    """Everything that can be checked without knowing the session."""
    head = _clean(body, {"session_id": _text, "seq": _pos, "type": _text, "ts": _ts, "received_at": _ts})
    if head["received_at"] < head["ts"]:  # PS 7.2: never earlier than ts; same format, so string order
        raise invalid("received_at")
    kind = head["type"]
    if kind not in SCHEMAS:
        raise ApiError(400, "UNKNOWN_TYPE", kind)
    if kind == "RULES_UPDATE":
        if body.get("rules") is None:
            raise missing("rules")
        return {**head, "rules": _clean_ruleset(body["rules"], "rules")}
    if kind == "SESSION_START":
        config = body.get("config")
        if config is None:
            raise missing("config")
        clean = _clean(config, CONFIG, "config")
        accounts = config.get("accounts")
        if accounts is None:
            raise missing("config.accounts")
        if not isinstance(accounts, list):
            raise invalid("config.accounts")
        clean["accounts"] = [_clean(a, ACCOUNT, f"config.accounts[{i}]") for i, a in enumerate(accounts)]
        if config.get("rules") is None:
            raise missing("config.rules")
        clean["rules"] = _clean_ruleset(config["rules"], "config.rules")
        if head["seq"] != 1:
            raise invalid("seq")
        return {**head, "config": clean}
    return {**head, **_clean(body, SCHEMAS[kind])}


def check_accounts(event, accounts):
    kind = event["type"]
    if kind not in MONEY_IN and kind not in MONEY_OUT:
        return
    if event["account_id"] not in accounts:
        raise ApiError(400, "UNKNOWN_ACCOUNT", event["account_id"])
    if kind == "TRANSFER" and event["rail"] == "INTERNAL":
        if event["counterparty"]["account_id"] not in accounts:
            raise ApiError(400, "UNKNOWN_ACCOUNT", event["counterparty"]["account_id"])
