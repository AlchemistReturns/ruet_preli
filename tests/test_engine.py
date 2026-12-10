"""Engine tests. Rules are compiled by a stub, so no API key is needed.

Run: python -m unittest discover tests
"""
import asyncio
import copy
import json
import pathlib
import sys
import unittest

import httpx

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.compiler import doubts, finish, spoken_outcome  # noqa: E402
from app.main import create_app  # noqa: E402
from app.rules import Ruleset, combine, holds, leaf  # noqa: E402

NIGHT0 = json.loads((ROOT / "tests/night_0.json").read_text("utf-8"))


def lf(fact, op, value=None):
    return {"fact": fact, "op": op, "value": value}


def rule(when, decision="HOLD", reason="MULE_ACTIVITY", freeze=False, stop=False):
    return {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}


ATO2 = rule({"all": [lf("f.mins_since_sim_swap", "lte", 60), lf("counterparty.is_new", "eq", True),
                     {"any": [lf("event.amount", "gte", 50000), lf("f.out_count_10m", "gte", 1)]}]},
            "DECLINE", "ACCOUNT_TAKEOVER", True, True)
ATO3 = rule({"all": [lf("f.failed_logins_45m", "gte", 2), lf("f.mins_since_sim_swap", "lte", 60)]},
            "HOLD", "ACCOUNT_TAKEOVER")


def night0_rules():
    for d in NIGHT0["deliveries"]:
        rules = d["event"].get("rules") or d["event"].get("config", {}).get("rules") or {"rules": []}
        for r in rules["rules"]:
            yield r["text"], ATO2 if r["id"] == "R-ATO-02" else ATO3


class Stub:
    """Compiles by looking the text up; an unknown text fails."""

    def __init__(self, table=None, delay=0):
        self.table, self.delay = table or {}, delay

    async def compile(self, ruleset):
        await asyncio.sleep(self.delay)
        return [{"id": r["id"], "priority": r["priority"], **self.table[r["text"]]}
                for r in ruleset["rules"] if r["enabled"]]


def ruleset(*items):
    return {"version": "R", "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": i, "priority": p, "enabled": True, "text": t} for i, p, t in items]}


CUST = {"id": "C-1", "segment": "GENERAL", "age_band": "26-35", "account_age_days": 10,
        "last_active_days": 0, "avg_monthly_out": 0, "home_geo": "Dhaka"}


def ev(seq, kind, minute=None, **f):
    minute = seq if minute is None else minute
    ts = f"2026-12-10T{22 + minute // 60:02d}:{minute % 60:02d}:00+06:00"
    return {"session_id": "T", "seq": seq, "type": kind, "ts": ts, "received_at": ts, **f}


def start(rules, cap=5, gap=200, balance=1000):
    return ev(1, "SESSION_START", config={
        "night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
        "hold_capacity_per_hour": cap, "gap_timeout_ms": gap, "rules": rules,
        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": balance},
                     {"account_id": "A-2", "customer_id": "C-2", "balance": 0}]})


def transfer(seq, amount, to="X-9", rail="NPSB", minute=None, **f):
    return ev(seq, "TRANSFER", minute, **{
        "customer": CUST, "account_id": "A-1", "amount": amount, "rail": rail,
        "device_id": "D", "geo": "Dhaka",
        "counterparty": {"account_id": to, "bank": "B", "name": "N", "first_seen": None}, **f})


class Base(unittest.IsolatedAsyncioTestCase):
    def boot(self, table=None, delay=0):
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(Stub(table, delay))), base_url="http://t")

    async def send(self, event):
        r = await self.client.post("/decide", json=event)
        return r.status_code, r.json()

    async def ok(self, event):
        status, body = await self.send(event)
        self.assertEqual(status, 200, body)
        return body


class TestNight0(Base):
    async def test_matches_expected(self):
        self.boot(dict(night0_rules()))
        by_seq = {d["event"]["seq"]: d for d in NIGHT0["deliveries"]}
        for group in ([1], [2], [4, 3], [5], [6], [7]):
            tasks = []
            for seq in group:
                tasks.append(asyncio.create_task(self.send(by_seq[seq]["event"])))
                await asyncio.sleep(0.02)
            for seq, (status, body) in zip(group, await asyncio.gather(*tasks)):
                self.assertEqual(status, by_seq[seq]["status"])
                for k, v in by_seq[seq]["body"].items():
                    if k != "explanation":
                        self.assertEqual(body[k], v, (seq, k))


class TestDelivery(Base):
    async def test_rush_in_reverse_never_overdraws(self):
        self.boot()
        await self.ok(start(ruleset()))
        out = await asyncio.gather(*(self.ok(transfer(s, 100)) for s in range(31, 1, -1)))
        out.reverse()
        self.assertEqual([b["decision"] for b in out], ["APPROVE"] * 10 + ["DECLINE"] * 20)
        self.assertEqual(out[9]["balance_after"], 0)
        self.assertEqual(out[10]["reason_codes"], ["INSUFFICIENT_FUNDS"])

    async def test_gap_stale_and_duplicates(self):
        self.boot()
        await self.ok(start(ruleset()))
        await self.ok(transfer(2, 10))
        loop = asyncio.get_running_loop()
        t = loop.time()
        a, b = await asyncio.gather(self.ok(transfer(4, 10)), self.ok(transfer(4, 10)))
        self.assertGreaterEqual(loop.time() - t, 0.18)
        self.assertEqual(a, b)
        self.assertEqual(a["balance_after"], 980)
        self.assertEqual(await self.send(transfer(3, 10)), (409, {"error": "STALE_SEQ"}))
        self.assertEqual(await self.send(transfer(4, 11)), (409, {"error": "PAYLOAD_MISMATCH"}))
        self.assertEqual(await self.ok(transfer(4, 10)), a)
        later = {**transfer(4, 10), "received_at": "2026-12-10T23:59:00+06:00"}
        self.assertEqual(await self.ok(later), a)
        self.assertEqual((await self.ok(transfer(5, 10)))["balance_after"], 970)

    async def test_several_gaps_expire_together(self):
        self.boot()
        await self.ok(start(ruleset()))
        loop = asyncio.get_running_loop()
        t = loop.time()
        await asyncio.gather(*(self.ok(transfer(s, 1)) for s in (3, 5, 7, 9)))
        self.assertLess(loop.time() - t, 0.4)

    async def test_invalid_event_keeps_its_turn_open(self):
        self.boot()
        await self.ok(start(ruleset()))
        self.assertEqual(await self.send(transfer(2, -5)), (400, {"error": "INVALID_FIELD"}))
        self.assertEqual((await self.ok(transfer(2, 5)))["balance_after"], 995)

    async def test_events_wait_for_slow_rules(self):
        self.boot({"big": rule(lf("event.amount", "gte", 10), "DECLINE")}, delay=0.4)
        await self.ok(start(ruleset()))
        upd = ev(2, "RULES_UPDATE", rules=ruleset(("R", 1, "big")))
        _, b = await asyncio.gather(self.ok(upd), self.ok(transfer(3, 10)))
        self.assertEqual((b["decision"], b["matched_rules"]), ("DECLINE", ["R"]))

    async def test_failed_compile_keeps_old_rules(self):
        self.boot({"big": rule(lf("event.amount", "gte", 10), "DECLINE")})
        await self.ok(start(ruleset(("R", 1, "big"))))
        upd = ev(2, "RULES_UPDATE", rules=ruleset(("Q", 1, "unknown text")))
        for _ in range(2):
            self.assertEqual(await self.send(upd), (422, {"error": "COMPILATION_FAILED"}))
        self.assertEqual((await self.ok(transfer(3, 10)))["matched_rules"], ["R"])

    async def test_nights_are_isolated(self):
        self.boot()
        for sid in ("N1", "N2"):
            await self.ok({**start(ruleset()), "session_id": sid})
        self.assertEqual((await self.ok({**transfer(2, 100), "session_id": "N1"}))["balance_after"], 900)
        self.assertEqual((await self.ok({**transfer(2, 1), "session_id": "N2"}))["balance_after"], 999)


class TestLedger(Base):
    async def test_hold_verdicts_capacity_and_internal(self):
        self.boot({"h": rule(lf("event.amount", "gte", 100))})
        await self.ok(start(ruleset(("H", 1, "h")), cap=2))
        a = await self.ok(transfer(2, 100, "A-2", "INTERNAL"))
        self.assertEqual((a["decision"], a["balance_after"]), ("HOLD", 900))
        self.assertEqual((await self.ok(transfer(3, 200)))["balance_after"], 700)
        c = await self.ok(transfer(4, 100))
        self.assertEqual((c["decision"], c["reason_codes"], c["matched_rules"]),
                         ("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["H"]))
        await self.ok(ev(5, "ANALYST_VERDICT", ref_seq=2, verdict="LEGIT"))
        await self.ok(ev(6, "ANALYST_VERDICT", ref_seq=3, verdict="FRAUD"))
        await self.ok(ev(7, "ANALYST_VERDICT", ref_seq=3, verdict="FRAUD"))
        # Capacity is still used up, so A-2 sends its captured 100 back with an approval.
        d = await self.ok(transfer(8, 100, "A-1", "INTERNAL", account_id="A-2",
                                   customer={**CUST, "id": "C-2"}))
        self.assertEqual((d["decision"], d["balance_after"]), ("APPROVE", 0))
        e = await self.ok(transfer(9, 1))
        self.assertEqual(e["balance_after"], 600 + 200 + 100 - 1)
        f = await self.ok(transfer(10, 100, minute=61))
        self.assertEqual(f["decision"], "HOLD")  # a new clock hour has new capacity

    async def test_freeze(self):
        self.boot({"f": rule(lf("event.amount", "eq", 7), "DECLINE", freeze=True),
                   "h": rule(lf("event.amount", "eq", 7), "HOLD", "CARD_TESTING")})
        await self.ok(start(ruleset(("B", 5, "f"), ("A", 5, "h"))))
        a = await self.ok(transfer(2, 7))
        self.assertEqual((a["decision"], a["matched_rules"], a["reason_codes"], a["actions"]), (
            "DECLINE", ["A", "B"], ["MULE_ACTIVITY"],  # the HOLD rule lost, so its reason is left out
            [{"type": "FREEZE", "account_id": "A-1"}]))
        s = ev(3, "SALARY_CREDIT", customer=CUST, account_id="A-1", amount=5, source="x")
        self.assertEqual((await self.ok(s))["balance_after"], 1005)
        b = await self.ok(transfer(4, 1))
        self.assertEqual((b["reason_codes"], b["actions"]), (["ACCOUNT_FROZEN"], []))

    async def test_facts(self):
        names = ["f.out_sum_30m", "f.out_sum_30m_inc", "f.card_30m", "f.payers_60m", "f.senders_to_cp_60m",
                 "counterparty.confirmed_fraud", "counterparty.mins_since_beneficiary_add", "f.last_memo",
                 "f.cust_amt_60m", "txn.amount_pct_of_monthly_avg", "undefined", "event.amount"]
        self.boot({"x": rule({"any": [lf(n, "eq", "zz") for n in names]})})
        await self.ok(start(ruleset(("X", 1, "x"))))
        await self.ok(ev(2, "BENEFICIARY_ADD", customer=CUST,
                         beneficiary={"account_id": "X-9", "bank": "B", "name": "N"}))
        # A stray amount on a login is not a field of that type and must be ignored.
        await self.ok(ev(3, "LOGIN", customer=CUST, device_id="D", geo="x", success=True, amount=999))
        await self.ok(transfer(4, 10, minute=10, memo="hi"))
        await self.ok(ev(5, "ANALYST_VERDICT", 11, ref_seq=4, verdict="FRAUD"))
        body = await self.ok(transfer(6, 20, minute=40))
        self.assertEqual(body["facts"], {
            "f.out_sum_30m": 10, "f.out_sum_30m_inc": 30, "f.card_30m": None, "f.payers_60m": 1,
            "f.senders_to_cp_60m": 1, "counterparty.confirmed_fraud": True,
            "counterparty.mins_since_beneficiary_add": 38, "f.last_memo": "hi", "f.cust_amt_60m": 10,
            "txn.amount_pct_of_monthly_avg": 2000})


class TestValidation(Base):
    async def test_errors(self):
        self.boot()
        self.assertEqual(await self.send(transfer(2, 1)), (400, {"error": "UNKNOWN_SESSION"}))
        await self.ok(start(ruleset()))

        def without(path):
            event = copy.deepcopy(transfer(2, 1))
            *head, last = path.split(".")
            cur = event
            for p in head:
                cur = cur[p]
            del cur[last]
            return event

        cases = [(without(p), "MISSING_FIELD") for p in
                 ("amount", "seq", "ts", "customer.segment", "counterparty.first_seen", "rail", "session_id")]
        cases += [({**transfer(2, 1), **f}, "INVALID_FIELD") for f in (
            {"amount": 0}, {"amount": True}, {"amount": "5"}, {"amount": 1.5}, {"rail": "SWIFT"},
            {"ts": "2026-13-10T22:00:00+06:00"}, {"ts": "2026-12-10T22:00:00Z"}, {"memo": 5},
            {"customer": []}, {"seq": "2"})]
        cases += [({**transfer(2, 1), "amount": None}, "MISSING_FIELD"),
                  ({**transfer(2, 1), "type": "NOPE"}, "UNKNOWN_TYPE"),
                  ({**transfer(2, 1), "account_id": "A-404"}, "UNKNOWN_ACCOUNT"),
                  (transfer(2, 1, "A-404", "INTERNAL"), "UNKNOWN_ACCOUNT")]
        for event, code in cases:
            self.assertEqual(await self.send(event), (400, {"error": code}), event)
        for raw in (b"{", b"[]", b'{"a":NaN}', b"\xff", b""):
            r = await self.client.post("/decide", content=raw)
            self.assertEqual((r.status_code, r.json()), (400, {"error": "MALFORMED_JSON"}), raw)
        self.assertEqual((await self.ok(transfer(2, 1)))["balance_after"], 999)


class TestRules(unittest.TestCase):
    def test_leaf_semantics(self):
        for op, fact, value, want in [
            ("eq", True, 1, False), ("eq", True, True, True), ("eq", "a", "A", False),
            ("neq", None, 1, False), ("neq", "1", 1, False), ("neq", 2, 1, True),
            ("gte", True, 1, False), ("gte", "5", 1, False), ("not_in", None, [], False),
            ("not_in", 1, [], True), ("not_in", 1, [True, "1"], True), ("in", 1, [True], False),
            ("in", 1, [], False), ("contains_any", "Big CASH", ["cash"], True),
            ("contains_any", "x", [], False), ("contains_any", "", [""], True),
            ("contains_any", 5, ["5"], False), ("is_missing", None, None, True),
            ("is_missing", "", None, False),
        ]:
            self.assertIs(leaf(op, fact, value), want, (op, fact, value))
        self.assertTrue(holds({"not": lf("x", "neq", 1)}, lambda n: None))
        self.assertTrue(holds({"all": []}, None))
        self.assertFalse(holds({"any": []}, None))

    def test_stop_hides_later_rules_but_not_their_facts(self):
        rs = Ruleset({"decision": "APPROVE", "reason": "NONE"}, [
            {"id": "1", "priority": 1, **rule({"all": []}, "APPROVE", "NONE", stop=True)},
            {"id": "2", "priority": 2, **rule(lf("txn.hour", "gte", 0))}])
        decision, reasons, ids, _, facts = rs.evaluate(transfer(2, 1), None)
        self.assertEqual((decision, reasons, ids, facts), ("APPROVE", ["NONE"], ["1"], {"txn.hour": 22}))


    def test_combining_matched_rules(self):
        def go(*outcomes):
            return combine([rule(None, d, r) for d, r in outcomes], {"decision": "HOLD", "reason": "NONE"})

        self.assertEqual(go(), ("HOLD", ["NONE"]))
        self.assertEqual(go(("APPROVE", "NONE"), ("HOLD", "CARD_TESTING"), ("HOLD", "MULE_ACTIVITY")),
                         ("HOLD", ["CARD_TESTING", "MULE_ACTIVITY"]))
        self.assertEqual(go(("HOLD", "CARD_TESTING"), ("DECLINE", "NONE")), ("DECLINE", ["NONE"]))


class TestCompilerChecks(unittest.TestCase):
    def test_night0_texts(self):
        for text, want in night0_rules():
            self.assertEqual(spoken_outcome(text), {**want["then"], "stop": want["stop"]})
            self.assertEqual(doubts(text, want), [])
            self.assertTrue(doubts(text, rule(lf("f.failed_25m", "gte", 3))))
            out = {"condition": want["when"], "decision": "APPROVE", "reason": "NONE",
                   "freeze": False, "stop": None}
            self.assertEqual(finish(text, out), want)


if __name__ == "__main__":
    unittest.main()
