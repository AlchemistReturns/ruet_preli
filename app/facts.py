"""Keyword table: every fact and feature a rule can read, and how to compute it."""
from datetime import date, datetime

from .validation import MONEY_OUT

OUT = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
ACCT, CUST, CARD, DEV, PAYEE = (
    "account_id", "customer.id", "card_id", "device_id", "counterparty.account_id",
)


def get_path(event, path):
    cur = event
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def epoch(event):
    return int(datetime.fromisoformat(event["ts"]).timestamp())


class Feature:
    """agg: count | sum | max | distinct (windowed), or since | last (latest earlier event)."""

    def __init__(self, agg, types, key, window=None, field=None, inc=False, where=None, where_text=""):
        self.agg = agg
        self.types = (types,) if isinstance(types, str) else types
        self.key, self.window, self.field = key, window, field
        self.inc, self.where, self.where_text = inc, where, where_text

    def qualifies(self, event):
        return event["type"] in self.types and (self.where is None or self.where(event))

    def compute(self, event, history):
        key = get_path(event, self.key)
        if key is None:
            return None
        now = epoch(event)
        if self.agg in ("since", "last"):
            for past in reversed(history):
                if self.qualifies(past) and get_path(past, self.key) == key:
                    return (now - epoch(past)) // 60 if self.agg == "since" else get_path(past, self.field)
            return None
        start = now - self.window * 60
        hits = [
            p for p in history
            if self.qualifies(p) and get_path(p, self.key) == key and start <= epoch(p) <= now
        ]
        if self.inc and self.qualifies(event):
            hits.append(event)
        if self.agg == "count":
            return len(hits)
        values = [v for v in (get_path(p, self.field) for p in hits) if v is not None]
        if self.agg == "sum":
            return sum(values)
        if self.agg == "max":
            return max(values) if values else None
        return len(set(values))


def _failed(e):
    return e["success"] is False


F = Feature
FEATURES = {
    "f.agents_90m": F("distinct", "MFS_CASHOUT", ACCT, 90, "agent_id", inc=True),
    "f.bills_20m": F("count", "BILL_PAY", ACCT, 20),
    "f.card_30m": F("count", "CARD_TXN", CARD, 30),
    "f.card_cnt_5m": F("count", "CARD_TXN", CARD, 5),
    "f.card_count_10m": F("count", "CARD_TXN", CARD, 10),
    "f.card_max_120m": F("max", "CARD_TXN", CARD, 120, "amount", inc=True),
    "f.card_max_30m": F("max", "CARD_TXN", CARD, 30, "amount"),
    "f.card_txn_15m": F("count", "CARD_TXN", CARD, 15),
    "f.cash_count_60m": F("count", "MFS_CASHOUT", CUST, 60),
    "f.cash_max_45m": F("max", "MFS_CASHOUT", ACCT, 45, "amount"),
    "f.cashouts_10m": F("count", "MFS_CASHOUT", ACCT, 10),
    "f.cp_senders_30m": F("distinct", "TRANSFER", PAYEE, 30, "account_id", inc=True),
    "f.cust_amt_60m": F("sum", ("TRANSFER", "LOGIN"), CUST, 60, "amount"),
    "f.dev_big_60m": F("count", ("TRANSFER", "MFS_CASHOUT"), DEV, 60,
                       where=lambda e: e["amount"] >= 10000, where_text="whose amount is at least 10000"),
    "f.dev_fail_30m": F("count", "LOGIN", DEV, 30, where=_failed, where_text="that failed"),
    "f.dev_people_60m": F("distinct", ("LOGIN", "TRANSFER"), DEV, 60, "customer.id"),
    "f.devices_60m": F("distinct", "LOGIN", CUST, 60, "device_id"),
    "f.failed_25m": F("count", "LOGIN", CUST, 25, where=_failed, where_text="that failed"),
    "f.last_memo": F("last", "TRANSFER", ACCT, field="memo"),
    "f.last_out_memo": F("last", ("TRANSFER", "MFS_CASHOUT"), ACCT, field="memo"),
    "f.last_reset_method": F("last", "PASSWORD_RESET", CUST, field="method"),
    "f.mins_since_device_change": F("since", "DEVICE_CHANGE", CUST),
    "f.mins_since_fail": F("since", "LOGIN", CUST, where=_failed, where_text="that failed"),
    "f.mins_since_login": F("since", "LOGIN", CUST, where=lambda e: e["success"] is True,
                            where_text="that succeeded"),
    "f.mins_since_out": F("since", OUT, ACCT),
    "f.mins_since_reset": F("since", "PASSWORD_RESET", CUST),
    "f.mins_since_sim_swap": F("since", "SIM_SWAP", CUST),
    "f.new_device": F("last", "DEVICE_CHANGE", CUST, field="new_device_id"),
    "f.out_cnt_60m": F("count", OUT, ACCT, 60),
    "f.out_new_sum_90m": F("sum", "TRANSFER", ACCT, 90, "amount",
                           where=lambda e: e["counterparty"]["first_seen"] is None,
                           where_text="to payees never paid before"),
    "f.out_sum_30m_inc": F("sum", OUT, ACCT, 30, "amount", inc=True),
    "f.payers_60m": F("distinct", "TRANSFER", PAYEE, 60, "account_id"),
    "f.senders_15m": F("distinct", "TRANSFER", PAYEE, 15, "account_id", inc=True),
    "f.senders_to_cp_60m": F("distinct", "TRANSFER", PAYEE, 60, "account_id", inc=True),
    "f.small_card_10m": F("count", "CARD_TXN", CARD, 10,
                          where=lambda e: e["amount"] <= 100, where_text="whose amount is at most 100"),
    "f.tr_max_60m": F("max", "TRANSFER", ACCT, 60, "amount"),
}
for _n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_n}m"] = F("count", "LOGIN", CUST, _n, where=_failed, where_text="that failed")
for _n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_n}m"] = F("count", OUT, ACCT, _n)
for _n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_n}m"] = F("sum", OUT, ACCT, _n, "amount")


def _beneficiary_mins(event, night):
    for past in reversed(night.history):
        if (past["type"] == "BENEFICIARY_ADD"
                and past["customer"]["id"] == event["customer"]["id"]
                and past["beneficiary"]["account_id"] == event["counterparty"]["account_id"]):
            return (epoch(event) - epoch(past)) // 60
    return None


def _first_seen_days(event, night):
    seen = event["counterparty"]["first_seen"]
    if seen is None:
        return None
    return (date.fromisoformat(event["ts"][:10]) - date.fromisoformat(seen)).days


# name -> (applies to these event types, function)
BUILTINS = {
    "account.balance": (MONEY_OUT, lambda e, n: n.balance[e["account_id"]]),
    "txn.hour": (MONEY_OUT, lambda e, n: int(e["ts"][11:13])),
    "txn.geo_is_home": (("TRANSFER", "MFS_CASHOUT"), lambda e, n: e["geo"] == e["customer"]["home_geo"]),
    "txn.amount_pct_of_monthly_avg": (
        MONEY_OUT, lambda e, n: e["amount"] * 100 // max(1, e["customer"]["avg_monthly_out"])),
    "counterparty.is_new": (("TRANSFER",), lambda e, n: e["counterparty"]["first_seen"] is None),
    "counterparty.first_seen_days": (("TRANSFER",), _first_seen_days),
    "counterparty.confirmed_fraud": (
        ("TRANSFER",), lambda e, n: e["counterparty"]["account_id"] in n.fraud_payees),
    "counterparty.mins_since_beneficiary_add": (("TRANSFER",), _beneficiary_mins),
}


def fact_value(name, event, night):
    """Value of a fact for this event, None when missing. `night` is the state before the event."""
    if name.startswith("event."):
        return get_path(event, name[len("event."):])
    if name in BUILTINS:
        types, fn = BUILTINS[name]
        return fn(event, night) if event["type"] in types else None
    if name in FEATURES:
        return FEATURES[name].compute(event, night.history)
    return None
