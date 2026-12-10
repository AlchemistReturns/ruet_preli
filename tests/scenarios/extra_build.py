"""Builds tests/scenarios/extra.json: edge cases most teams miss. Expected values worked out by hand from the PDFs.

Run: python -m tests.scenarios.extra_build
Each scenario carries "compiled": {text: rule} (read by compiled.py for the stub) and may be "local_only"
(needs the stub: 422 paths, forced compile delay).
"""
import json
import pathlib

from tests.scenarios.compiled import lf, rule

OUT = pathlib.Path(__file__).with_name("extra.json")
K, S = "keep checking the rest.", "don't check any further rules."


def cust(cid="C-1"):
    return {"id": cid, "segment": "SALARIED", "age_band": "26-35", "account_age_days": 1200,
            "last_active_days": 2, "avg_monthly_out": 30000, "home_geo": "Dhaka"}


def ts(hms, day=10):
    return f"2026-12-{day}T{hms}+06:00"


def ev(seq, kind, t, **f):
    return {"session_id": "S", "seq": seq, "type": kind, "ts": t, "received_at": t, **f}


def tr(seq, t, amount, to="X-1", acct="A-1", cid="C-1", rail="NPSB", first_seen=None, **f):
    return ev(seq, "TRANSFER", t, customer=cust(cid), account_id=acct, amount=amount, rail=rail,
              device_id="D-1", geo="Dhaka",
              counterparty={"account_id": to, "bank": "B", "name": "N", "first_seen": first_seen}, **f)


def salary(seq, t, acct="A-1", cid="C-1", amount=1):
    return ev(seq, "SALARY_CREDIT", t, customer=cust(cid), account_id=acct, amount=amount, source="Co")


def verdict(seq, t, ref, v):
    return ev(seq, "ANALYST_VERDICT", t, ref_seq=ref, verdict=v)


def start(rules, cap=10, balances=(1000, 0), default=("APPROVE", "NONE"), gap=1500):
    """rules: [(id, priority, text, compiled, enabled)]"""
    accts = [{"account_id": f"A-{i + 1}", "customer_id": f"C-{i + 1}", "balance": b} for i, b in enumerate(balances)]
    return ev(1, "SESSION_START", ts("21:59:00"), config={
        "night_start": ts("22:00:00"), "night_end": ts("04:00:00", 11), "hold_capacity_per_hour": cap,
        "gap_timeout_ms": gap, "accounts": accts,
        "rules": {"version": "X", "default": {"decision": default[0], "reason": default[1]},
                  "rules": [{"id": i, "priority": p, "enabled": en, "text": t} for i, p, t, _, en in rules]}})


def R(i, p, text, compiled, enabled=True):
    return (i, p, text, compiled, enabled)


def ok(event, **body):
    return {"event": event, "status": 200, "body": body}


def err(event, status, code):
    return {"event": event, "status": status, "body": {"error": code}}


ACK = dict(decision="ACK", reason_codes=["NONE"], matched_rules=[], actions=[])


def scen(sid, title, rules, steps, local_only=False, stub_delay=0, **start_kw):
    first = start(rules, **start_kw)
    out = {"id": sid, "title": title, "source": "extra", "compiled": {t: c for _, _, t, c, _ in rules},
           "steps": [{"kind": "seq", "deliveries": [ok(first, **ACK)]}] + steps}
    if local_only:
        out["local_only"] = True
    if stub_delay:
        out["stub_delay"] = stub_delay
    return out


def seq(*ds):
    return [{"kind": "seq", "deliveries": [d]} for d in ds]


def never(fact, text_of_fact, op="gte", value=999999):
    words = {"gte": f"is {value} or more", "eq": f"is {value}"}[op]
    return f"If {text_of_fact} {words}, decline it as card testing and {K}", rule(lf(fact, op, value), "DECLINE", "CARD_TESTING")


X = []

# ---------------------------------------------------------------------------------------------------------- rules
X.append(scen("E01", "Missing facts, not/neq/not_in, contains_any, empty lists, named types", [
    R("T1", 1, f'If it is not the case that the merchant category is "GROCERY", hold it for the analysts as card testing and {K}',
      rule({"not": lf("event.merchant.category", "eq", "GROCERY")}, "HOLD", "CARD_TESTING")),
    R("T2", 2, f'If the merchant category is not equal to "GROCERY", decline it as card testing and {K}',
      rule(lf("event.merchant.category", "neq", "GROCERY"), "DECLINE", "CARD_TESTING")),
    R("T3", 3, f'If the merchant country is none of these: "BD", decline it as card testing and {K}',
      rule(lf("event.merchant.country", "not_in", ["BD"]), "DECLINE", "CARD_TESTING")),
    R("T4", 4, f'If the memo contains any of these, ignoring case: "", approve it with no fraud reason and {K}',
      rule(lf("event.memo", "contains_any", [""]), "APPROVE", "NONE")),
    R("T5", 5, f'If the memo contains any of these, ignoring case: "bonus", "টাকা", hold it for the analysts as mule activity and {K}',
      rule(lf("event.memo", "contains_any", ["bonus", "টাকা"]), "HOLD", "MULE_ACTIVITY")),
    R("T6", 6, f"If the transfer rail is one of an empty list of values, which is never true, decline it as card testing and {K}",
      rule(lf("event.rail", "in", []), "DECLINE", "CARD_TESTING")),
    R("T7", 7, f"If all of an empty list of conditions are met, which is always true, hold it for the analysts as a social engineering scam and {K}",
      rule({"all": []}, "HOLD", "SOCIAL_ENGINEERING_SCAM")),
    R("T8", 8, f"If any one of an empty list of conditions is met, which is never true, decline it as card testing and {K}",
      rule({"any": []}, "DECLINE", "CARD_TESTING")),
    R("T9", 9, f'If the amount is equal to the string "7000", decline it as card testing and {K}',
      rule(lf("event.amount", "eq", "7000"), "DECLINE", "CARD_TESTING")),
], seq(ok(tr(2, ts("22:01:00"), 7000, memo="Pathao BONUS টাকা"), decision="HOLD",
          matched_rules=["T1", "T4", "T5", "T7"], facts={}, balance_after=3000)), balances=(10000, 0)))

X.append(scen("E02", "Priority ties by code point, stop, facts echo (after stop, disabled, null, undefined)", [
    R("b", 5, f"If the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 10 minutes before this one is 0 or more, hold it for the analysts as mule activity and {K}",
      rule(lf("f.out_count_10m", "gte", 0), "HOLD", "MULE_ACTIVITY")),
    R("a", 5, f"If the amount is 1 Taka or more, hold it for the analysts as mule activity and {S}",
      rule(lf("event.amount", "gte", 1), "HOLD", "MULE_ACTIVITY", stop=True)),
    R("B", 5, f"If the amount is 1 Taka or more, hold it for the analysts as mule activity and {K}",
      rule(lf("event.amount", "gte", 1), "HOLD", "MULE_ACTIVITY")),
    R("D", 1, f"If the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 60 minutes before this one is 1 or more, decline it as card testing and {S}",
      rule(lf("f.out_sum_60m", "gte", 1), "DECLINE", "CARD_TESTING", stop=True), enabled=False),
    R("c", 9, f"If the number of earlier card payments with the same card in the 30 minutes before this one is 5 or more, decline it as card testing and {K}",
      rule(lf("f.card_30m", "gte", 5), "DECLINE", "CARD_TESTING")),
    R("d", 9, f"If the customer first paid this payee 400 days ago or more, decline it as card testing and {K}",
      rule(lf("counterparty.first_seen_days", "gte", 400), "DECLINE", "CARD_TESTING")),
    R("e", 9, f"If the customer's risk score is 80 or more, decline it as card testing and {K}",
      rule(lf("undefined", "gte", 80), "DECLINE", "CARD_TESTING")),
], seq(ok(tr(2, ts("22:01:00"), 100), decision="HOLD", reason_codes=["MULE_ACTIVITY"], matched_rules=["B", "a"],
          balance_after=900, facts={"f.out_count_10m": 0, "f.card_30m": None, "counterparty.first_seen_days": None}))))

# ------------------------------------------------------------------------------------------------------- features
t_cnt = never("f.out_count_10m", "the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 10 minutes before this one")
t_sum = never("f.out_sum_30m", "the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this one")
t_inc = never("f.out_sum_30m_inc", "the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this one, counting this one too,")
t_pay = never("f.payers_60m", "the number of different accounts that sent transfers to this payee account in the 60 minutes before this one")
t_snd = never("f.senders_to_cp_60m", "the number of different accounts that sent transfers to this payee account in the 60 minutes before this one, counting this one too,")
feat_rules = [R(f"F{i}", i, t, c) for i, (t, c) in enumerate([t_cnt, t_sum, t_inc, t_pay, t_snd])]


def F(cnt, s, inc, pay, snd):
    return {"f.out_count_10m": cnt, "f.out_sum_30m": s, "f.out_sum_30m_inc": inc, "f.payers_60m": pay,
            "f.senders_to_cp_60m": snd}


X.append(scen("E03", "Window boundaries (W min in, W min + 1 s out) and current-event twins", feat_rules, seq(
    ok(tr(2, ts("22:00:00"), 100), facts=F(0, 0, 100, 0, 1)),
    ok(tr(3, ts("22:10:00"), 200), facts=F(1, 100, 300, 1, 1)),       # seq 2 exactly 10 min back: in
    ok(tr(4, ts("22:20:01"), 400), facts=F(0, 300, 700, 1, 1)),       # seq 3 10 min 1 s back: out
    ok(tr(5, ts("22:25:00"), 50, acct="A-2", cid="C-2"), facts=F(0, 0, 50, 1, 2)),
    ok(tr(6, ts("22:30:00"), 1), facts=F(1, 700, 701, 2, 2)),         # seq 2 exactly 30 min back: in
    ok(tr(7, ts("22:30:01"), 1), facts=F(2, 601, 602, 2, 2)),         # seq 2 30 min 1 s back: out
), balances=(100000, 1000)))

mem = (f'If the memo on this account\'s latest earlier transfer contains any of these, ignoring case: "zzz", decline it as card testing and {K}',
       rule(lf("f.last_memo", "contains_any", ["zzz"]), "DECLINE", "CARD_TESTING"))
r4 = [
    never("f.cust_amt_60m", "the sum of the amounts of this customer's transfers or logins in the 60 minutes before this one"),
    mem,
    never("f.mins_since_sim_swap", "the number of minutes since the customer's latest SIM swap"),
    (f"If the hour on a Dhaka clock when it happened is equal to 99, decline it as card testing and {K}",
     rule(lf("txn.hour", "eq", 99), "DECLINE", "CARD_TESTING")),
    never("counterparty.first_seen_days", "the number of days since the customer first paid this payee"),
    never("f.mins_since_out", "the number of minutes since this account's latest outgoing payment (transfer, MFS cash-out, card payment or bill payment)"),
]


def F4(c, m, sim, h, fsd, out):
    return {"f.cust_amt_60m": c, "f.last_memo": m, "f.mins_since_sim_swap": sim, "txn.hour": h,
            "counterparty.first_seen_days": fsd, "f.mins_since_out": out}


login = ev(2, "LOGIN", ts("22:00:00"), customer=cust(), device_id="D-1", geo="Dhaka", success=True, amount=5000)
X.append(scen("E04", "Login amount skipped, last_memo no fallback, declined counts, floor, midnight, hour 0",
              [R(f"G{i}", i, t, c) for i, (t, c) in enumerate(r4)], seq(
    ok(login, **ACK),
    ok(ev(3, "SIM_SWAP", ts("22:01:00"), customer=cust()), **ACK),
    ok(tr(4, ts("22:02:00"), 100, memo="gift"), decision="APPROVE", balance_after=9900, facts=F4(0, None, 1, 22, None, None)),
    ok(tr(5, ts("22:06:59"), 100), decision="APPROVE", balance_after=9800, facts=F4(100, "gift", 5, 22, None, 4)),
    ok(tr(6, ts("22:30:00"), 10**9, memo="late"), decision="DECLINE", reason_codes=["INSUFFICIENT_FUNDS"],
       matched_rules=[], actions=[], balance_after=9800),
    ok(tr(7, ts("00:10:30", 11), 100, first_seen="2026-12-10", memo=None), decision="APPROVE", balance_after=9700,
       facts=F4(0, "late", 129, 0, 1, 100)),
), balances=(10000, 0)))

# --------------------------------------------------------------------------------------------------------- ledger
HOLD1 = R("H", 1, f"If the amount is 1 Taka or more, hold it for the analysts as mule activity and {S}",
          rule(lf("event.amount", "gte", 1), "HOLD", "MULE_ACTIVITY", stop=True))
X.append(scen("E05", "Capacity 0: HOLD becomes APPROVE, matched_rules kept, money debited", [HOLD1], seq(
    ok(tr(2, ts("22:01:00"), 100), decision="APPROVE", reason_codes=["HOLD_CAPACITY_EXCEEDED"], matched_rules=["H"],
       balance_after=900)), cap=0))
X.append(scen("E06", "Default HOLD uses capacity", [], seq(
    ok(tr(2, ts("22:01:00"), 100), decision="HOLD", reason_codes=["MULE_ACTIVITY"], matched_rules=[], balance_after=900),
    ok(tr(3, ts("22:02:00"), 100), decision="APPROVE", reason_codes=["HOLD_CAPACITY_EXCEEDED"], balance_after=800),
), cap=1, default=("HOLD", "MULE_ACTIVITY")))
X.append(scen("E07", "Held INTERNAL + FRAUD never credits; repeated/other/future verdicts do nothing", [HOLD1], seq(
    ok(tr(2, ts("22:01:00"), 300, to="A-2", rail="INTERNAL"), decision="HOLD", balance_after=700),
    ok(verdict(3, ts("22:02:00"), 2, "FRAUD"), **ACK),
    ok(verdict(4, ts("22:03:00"), 2, "LEGIT"), **ACK),
    ok(salary(5, ts("22:04:00"), "A-2", "C-2"), decision="APPROVE", reason_codes=["NONE"], balance_after=1),
    ok(salary(6, ts("22:05:00")), balance_after=1001),
    ok(verdict(7, ts("22:06:00"), 6, "FRAUD"), **ACK),
    ok(verdict(8, ts("22:07:00"), 99, "LEGIT"), **ACK),
    ok(salary(9, ts("22:08:00")), balance_after=1002),
)))
X.append(scen("E08", "Freeze; credit into frozen account; FRAUD still releases held money of a frozen account", [
    R("H", 1, f"If the amount is 500 Taka or more, hold it for the analysts as mule activity and {S}",
      rule(lf("event.amount", "gte", 500), "HOLD", "MULE_ACTIVITY", stop=True)),
    R("F", 2, f"If the amount is 10 Taka or less, decline it as an account takeover, freeze the account, and {S}",
      rule(lf("event.amount", "lte", 10), "DECLINE", "ACCOUNT_TAKEOVER", freeze=True, stop=True)),
], seq(
    ok(tr(2, ts("22:01:00"), 600), decision="HOLD", balance_after=400),
    ok(tr(3, ts("22:02:00"), 5), decision="DECLINE", reason_codes=["ACCOUNT_TAKEOVER"], matched_rules=["F"],
       actions=[{"type": "FREEZE", "account_id": "A-1"}], balance_after=400),
    ok(verdict(4, ts("22:03:00"), 2, "FRAUD"), **ACK),
    ok(salary(5, ts("22:04:00")), decision="APPROVE", balance_after=1001),
    ok(tr(6, ts("22:05:00"), 1), decision="DECLINE", reason_codes=["ACCOUNT_FROZEN"], matched_rules=[], actions=[],
       balance_after=1001),
)))
X.append(scen("E09", "Hold capacity per Dhaka clock hour across midnight", [HOLD1], seq(
    ok(tr(2, ts("23:59:00"), 1), decision="HOLD"),
    ok(tr(3, ts("23:59:30"), 1), decision="APPROVE", reason_codes=["HOLD_CAPACITY_EXCEEDED"]),
    ok(tr(4, ts("00:00:00", 11), 1), decision="HOLD"),
), cap=1))

# ------------------------------------------------------------------------------------------------------- protocol
s1 = start([])
X.append(scen("E10", "Dup SESSION_START later; dup while waiting in a gap; invalid keeps seq open; stale vs mismatch", [], [
    *seq(ok(tr(2, ts("22:01:00"), 100), balance_after=900), ok(s1, **ACK)),
    {"kind": "conc", "deliveries": [  # seq 3 missing: 4 and its duplicate both wait, then get the same answer
        ok(tr(4, ts("22:03:00"), 100), balance_after=800), {"event": tr(4, ts("22:03:00"), 100), "same_as_first": True}]},
    {"kind": "sleep", "ms": 4500},
    *seq(err(tr(3, ts("22:02:00"), 100), 409, "STALE_SEQ"),
         err(tr(4, ts("22:03:00"), 101), 409, "PAYLOAD_MISMATCH"),
         err(tr(5, ts("22:04:00"), 0), 400, "INVALID_FIELD"),
         ok(tr(5, ts("22:04:00"), 100), balance_after=700)),
    {"kind": "ooo", "deliveries": [  # two gaps (6, 8) in one wave: all answered within about one gap timeout
        {**ok(tr(7, ts("22:06:00"), 1), balance_after=699), "max_s": 3},
        {**ok(tr(9, ts("22:08:00"), 1), balance_after=698), "max_s": 3},
        {**ok(tr(11, ts("22:10:00"), 1), balance_after=697), "max_s": 3}]},
]))
X.append(scen("E11", "Duplicate of a 422 gets the same 422; the night runs on the default", [
    R("U", 1, "UNTRANSLATABLE (stub raises)", None)], [
    *seq({"event": start([R("U", 1, "UNTRANSLATABLE (stub raises)", None)]), "same_as_first": True},
         ok(tr(2, ts("22:01:00"), 100), decision="APPROVE", matched_rules=[], balance_after=900)),
], local_only=True))
X[-1]["steps"][0] = {"kind": "seq", "deliveries": [err(start([R("U", 1, "UNTRANSLATABLE (stub raises)", None)]), 422, "COMPILATION_FAILED")]}
del X[-1]["compiled"]["UNTRANSLATABLE (stub raises)"]
upd = ev(2, "RULES_UPDATE", ts("22:01:00"), rules={"version": "Y", "default": {"decision": "APPROVE", "reason": "NONE"},
                                                    "rules": [{"id": "H", "priority": 1, "enabled": True, "text": HOLD1[2]}]})
X.append(scen("E12", "Event waiting behind a slow (6 s) compile, RULES_UPDATE arriving second, still < 8 s", [HOLD1], [
    {"kind": "ooo", "deliveries": [{**ok(tr(3, ts("22:02:00"), 100), decision="HOLD", balance_after=900), "max_s": 7.5},
                                   {**ok(upd, **ACK), "max_s": 7.5}]},
], local_only=True, stub_delay=6))
for n in range(5):
    burst = [ok(tr(s, ts(f"22:{s:02d}:00"), 100),
                decision="APPROVE" if s <= 11 else "DECLINE",
                reason_codes=["NONE"] if s <= 11 else ["INSUFFICIENT_FUNDS"],
                balance_after=1000 - 100 * min(s - 1, 10)) for s in range(31, 1, -1)]
    X.append(scen(f"B{n}", f"Burst {n}: 30 concurrent payments, 10 fit the balance (5 nights at once)", [],
                  [{"kind": "conc", "deliveries": burst}]))

# ----------------------------------------------------------------------------------------------------- validation
base = tr(2, ts("22:01:00"), 100)


def mut(path, value, drop=False):
    e = json.loads(json.dumps(base))
    *head, last = path.split(".")
    cur = e
    for h in head:
        cur = cur[h]
    if drop:
        del cur[last]
    else:
        cur[last] = value
    return e


V = [err("{bad json", 400, "MALFORMED_JSON"), err("[1, 2]", 400, "MALFORMED_JSON"),
     err('{"session_id": NaN}', 400, "MALFORMED_JSON"), err("", 400, "MALFORMED_JSON"),
     err("\udcff", 400, "MALFORMED_JSON"),
     err(mut("amount", None, drop=True), 400, "MISSING_FIELD"), err(mut("amount", None), 400, "MISSING_FIELD"),
     err(mut("counterparty.first_seen", None, drop=True), 400, "MISSING_FIELD"),
     err(mut("customer.segment", None), 400, "MISSING_FIELD"),
     *[err(mut("amount", v), 400, "INVALID_FIELD") for v in (0, -5, 1.5, True, "100")],
     err(mut("rail", "SWIFT"), 400, "INVALID_FIELD"), err(mut("customer.segment", "VIP"), 400, "INVALID_FIELD"),
     err(mut("ts", "2026-12-10 22:01:00+06:00"), 400, "INVALID_FIELD"),
     err(mut("ts", "2026-12-10T22:01:00+00:00"), 400, "INVALID_FIELD"),
     err({**mut("ts", "2026-02-30T22:01:00+06:00"), "received_at": "2026-02-30T22:01:00+06:00"}, 400, "INVALID_FIELD"),
     err(mut("received_at", "2026-12-10T22:00:59+06:00"), 400, "INVALID_FIELD"),
     err(mut("type", "FOO"), 400, "UNKNOWN_TYPE"),
     err(mut("session_id", "NOPE"), 400, "UNKNOWN_SESSION"),
     err(mut("account_id", "A-9"), 400, "UNKNOWN_ACCOUNT"),
     err({**base, "rail": "INTERNAL", "counterparty": {**base["counterparty"], "account_id": "A-9"}}, 400, "UNKNOWN_ACCOUNT"),
     err(ev(2, "CARD_TXN", ts("22:01:00"), customer=cust(), account_id="A-1", amount=1, card_id="K",
            merchant={"id": "M", "category": "G", "country": "BD"}, entry_mode="TAP"), 400, "INVALID_FIELD"),
     err(verdict(2, ts("22:01:00"), 1, "MAYBE"), 400, "INVALID_FIELD"),
     ok(base, decision="APPROVE", balance_after=900)]
X.append(scen("E13", "Each error code with exactly one problem; invalid events change no state", [], seq(*V)))

OUT.write_text(json.dumps(X, indent=1), "utf-8")  # ascii: keeps the lone surrogate (bad UTF-8 case)
print(f"{len(X)} scenarios -> {OUT}")
