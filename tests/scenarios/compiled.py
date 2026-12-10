"""Hand-written compiled rules (RL 1.1 form), keyed by rule text. Used by the stub compiler in
tests/run_scenarios.py --local and as the reference answer in tests/eval_rules.py.

Written from the RL 2 keyword table: fact names, windows, keys and current-event inclusion checked by hand.
"""


def lf(fact, op, value=None):
    return {"fact": fact, "op": op, "value": value}


def rule(when, decision, reason, freeze=False, stop=False):
    return {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}


AMT = "event.amount"
CT, ATO, MULE, SES = "CARD_TESTING", "ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM"
S = "don’t check any further rules."
K = "keep checking the rest."

TABLE = {
    # --- draft suite 01/02 ------------------------------------------------------------------------------------
    f"If the amount is 100 Taka or more, approve it with no fraud reason and {K}":
        rule(lf(AMT, "gte", 100), "APPROVE", "NONE"),
    f"If the amount is 100 Taka or more, decline it as card testing and {S}":
        rule(lf(AMT, "gte", 100), "DECLINE", CT, stop=True),
    f"If the amount is 1 Taka or more, decline it as card testing and {S}":
        rule(lf(AMT, "gte", 1), "DECLINE", CT, stop=True),
    f"If the amount is 1 Taka or more, hold it for the analysts as mule activity and {S}":
        rule(lf(AMT, "gte", 1), "HOLD", MULE, stop=True),
    f"If the amount is 999999 Taka or more, decline it as card testing and {K}":
        rule(lf(AMT, "gte", 999999), "DECLINE", CT),
    f"If the amount is 1000 Taka or more, decline it as card testing and {S}":
        rule(lf(AMT, "gte", 1000), "DECLINE", CT, stop=True),
    f"If the amount is more than 1000 Taka, decline it as card testing and {S}":
        rule(lf(AMT, "gt", 1000), "DECLINE", CT, stop=True),
    f"If whether the payee is new equals the number 1, decline it as card testing and {S}":
        rule(lf("counterparty.is_new", "eq", 1), "DECLINE", CT, stop=True),
    f'If the merchant category is not equal to "GROCERY", decline it as card testing and {S}':
        rule(lf("event.merchant.category", "neq", "GROCERY"), "DECLINE", CT, stop=True),
    f"If the customer memo is missing or null, hold it for the analysts as social engineering scam and {S}":
        rule(lf("event.memo", "is_missing"), "HOLD", SES, stop=True),
    f'If both the amount is 1000 Taka or more and either the transfer rail is "RTGS" or the transfer rail is "NPSB", '
    f"decline it as card testing and {S}":
        rule({"all": [lf(AMT, "gte", 1000), {"any": [lf("event.rail", "eq", "RTGS"), lf("event.rail", "eq", "NPSB")]}]},
             "DECLINE", CT, stop=True),
    # off-convention (RL 1.7: outgoing payments are always said with their four kinds)
    "If the sum of outgoing payment amounts from this account in the 30 minutes before this event, including this "
    f"event, is 1000 Taka or more, decline it as card testing and {S}":
        rule(lf("f.out_sum_30m_inc", "gte", 1000), "DECLINE", CT, stop=True),
    "If the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same "
    f"account in the 10 minutes before this one is 1 or more, decline it as card testing and {S}":
        rule(lf("f.out_count_10m", "gte", 1), "DECLINE", CT, stop=True),
    "If the customer has failed to log in 2 or more times in the 45 minutes before this event, decline it as "
    f"account takeover and {S}":
        rule(lf("f.failed_logins_45m", "gte", 2), "DECLINE", ATO, stop=True),
    "If the customer has failed to log in 1 or more times in the 45 minutes before this event, decline it as "
    f"account takeover and {S}":
        rule(lf("f.failed_logins_45m", "gte", 1), "DECLINE", ATO, stop=True),
    "If the last memo on an earlier transfer from this account is missing or null, hold it for the analysts as "
    f"social engineering scam and {S}":
        rule(lf("f.last_memo", "is_missing"), "HOLD", SES, stop=True),
    "If 5 minutes or less have passed since this customer last added this payee as a beneficiary, decline it as "
    f"account takeover and {S}":
        rule(lf("counterparty.mins_since_beneficiary_add", "lte", 5), "DECLINE", ATO, stop=True),
    f"If the payee has been confirmed by the bank analysts as a fraudster, decline it as mule activity and {S}":
        rule(lf("counterparty.confirmed_fraud", "eq", True), "DECLINE", MULE, stop=True),
    f"If the amount is 1 Taka or more, decline it as account takeover, freeze the account, and {S}":
        rule(lf(AMT, "gte", 1), "DECLINE", ATO, freeze=True, stop=True),
}
def _night0():
    from tests.test_engine import night0_rules
    return dict(night0_rules())


TABLE.update(_night0())


def _extra():
    """extra.json carries its own compiled answers per scenario ("compiled": {text: rule})."""
    import json
    import pathlib
    path = pathlib.Path(__file__).with_name("extra.json")
    if not path.exists():
        return {}
    out = {}
    for s in json.loads(path.read_text("utf-8")):
        out.update(s.get("compiled", {}))
    return out


TABLE.update(_extra())
