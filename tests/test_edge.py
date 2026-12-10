"""Edge cases beyond the happy path. Each test names the spec line it checks.

Run: python -m unittest tests.test_edge -v
"""
import asyncio
import time
import unittest
from datetime import datetime, timedelta

from app.compiler import doubts
from tests.test_engine import (ATO2, CUST, Base, ev, lf, rule, ruleset, start,  # noqa: F401
                               transfer)


def at(event, minute, second=0):
    """Timestamp `minute`:`second` after 22:00 on 10 Dec, rolling over midnight properly."""
    t = datetime(2026, 12, 10, 22, 0) + timedelta(minutes=minute, seconds=second)
    ts = t.strftime("%Y-%m-%dT%H:%M:%S+06:00")
    return {**event, "ts": ts, "received_at": ts}


class TestValidationEdges(Base):
    async def test_received_at_before_ts_is_impossible(self):
        # PS 7.2: received_at is "never earlier than ts" -> impossible value -> INVALID_FIELD
        self.boot()
        await self.ok(start(ruleset()))
        bad = {**transfer(2, 1), "received_at": "2026-12-10T21:00:00+06:00"}
        self.assertEqual(await self.send(bad), (400, {"error": "INVALID_FIELD"}))

    async def test_ts_must_increase_with_seq(self):
        # PS 7.2: ts strictly increasing with seq. A seq-3 event older than processed seq 2 is impossible.
        self.boot()
        await self.ok(start(ruleset()))
        await self.ok(transfer(2, 1, minute=30))
        self.assertEqual(await self.send(transfer(3, 1, minute=10)), (400, {"error": "INVALID_FIELD"}))


    async def test_ts_newer_than_higher_seq_is_invalid_and_stores_nothing(self):
        self.boot()
        await self.ok(start(ruleset()))
        await self.ok(transfer(2, 1, minute=10))
        four = asyncio.create_task(self.ok(transfer(4, 1, minute=20)))  # seq 3 is a gap
        await asyncio.sleep(0.02)
        self.assertEqual(await self.send(transfer(3, 1, minute=25)), (400, {"error": "INVALID_FIELD"}))
        self.assertEqual((await self.ok(transfer(3, 1, minute=15)))["balance_after"], 998)
        self.assertEqual((await four)["balance_after"], 997)


    async def test_equal_ts_is_accepted_in_seq_order(self):
        # Equal ts is allowed (judgement call: ts has one-second resolution); both are processed in seq order.
        self.boot()
        await self.ok(start(ruleset()))
        three = asyncio.create_task(self.ok(transfer(3, 2, minute=10)))  # arrives first, waits for seq 2
        await asyncio.sleep(0.02)
        self.assertEqual((await self.ok(transfer(2, 1, minute=10)))["balance_after"], 999)
        self.assertEqual((await three)["balance_after"], 997)


class TestDuplicateEdges(Base):
    async def test_duplicate_with_changed_listed_field_is_mismatch(self):
        self.boot()
        await self.ok(start(ruleset()))
        await self.ok(transfer(2, 10))
        self.assertEqual(await self.send(transfer(2, 11)), (409, {"error": "PAYLOAD_MISMATCH"}))

    async def test_duplicate_with_other_received_at_is_same_event(self):
        # PS 7.2: received_at has no meaning for any rule or step; a re-delivery is stamped again by the network.
        self.boot()
        await self.ok(start(ruleset()))
        a = await self.ok(transfer(2, 10))
        again = {**transfer(2, 10), "received_at": "2026-12-10T23:59:59+06:00"}
        self.assertEqual(await self.ok(again), a)

    async def test_duplicate_with_extra_unlisted_field(self):
        # PS 7.2: fields not listed may appear on any event; ignore them.
        self.boot()
        await self.ok(start(ruleset()))
        a = await self.ok(transfer(2, 10))
        self.assertEqual(await self.ok({**transfer(2, 10), "trace_id": "x"}), a)

    async def test_duplicate_after_rules_changed_repeats_first_answer(self):
        # PS 6: answer a duplicate with the first response even if rules changed.
        self.boot({"big": rule(lf("event.amount", "gte", 10), "DECLINE")})
        await self.ok(start(ruleset()))
        a = await self.ok(transfer(2, 10))
        await self.ok(ev(3, "RULES_UPDATE", rules=ruleset(("R", 1, "big"))))
        self.assertEqual(await self.ok(transfer(2, 10)), a)
        self.assertEqual((await self.ok(transfer(4, 10)))["decision"], "DECLINE")

    async def test_late_copy_of_dropped_event_is_stale(self):
        self.boot()
        await self.ok(start(ruleset(), gap=150))
        await self.ok(transfer(3, 10))  # seq 2 dropped, given up after the gap
        self.assertEqual(await self.send(transfer(2, 10)), (409, {"error": "STALE_SEQ"}))


class TestLedgerEdges(Base):
    async def test_capacity_resets_at_midnight_dhaka_clock(self):
        self.boot({"h": rule(lf("event.amount", "gte", 1))})
        await self.ok(start(ruleset(("H", 1, "h")), cap=1, balance=10_000))
        self.assertEqual((await self.ok(at(transfer(2, 1), 119)))["decision"], "HOLD")  # 23:59
        self.assertEqual((await self.ok(at(transfer(3, 1), 119, 30)))["reason_codes"], ["HOLD_CAPACITY_EXCEEDED"])
        self.assertEqual((await self.ok(at(transfer(4, 1), 120)))["decision"], "HOLD")  # 00:00 next day

    async def test_fraud_verdict_on_declined_transfer_marks_payee(self):
        # PS 10.4: payee is a fraudster "whatever you decided about that transfer".
        self.boot({"cf": rule(lf("counterparty.confirmed_fraud", "eq", True), "DECLINE")})
        await self.ok(start(ruleset(("C", 1, "cf")), balance=5))
        d = await self.ok(transfer(2, 100, to="X-1"))  # insufficient funds
        self.assertEqual(d["reason_codes"], ["INSUFFICIENT_FUNDS"])
        await self.ok(ev(3, "ANALYST_VERDICT", ref_seq=2, verdict="FRAUD"))
        b = await self.ok(transfer(4, 1, to="X-1"))
        self.assertEqual((b["decision"], b["facts"]), ("DECLINE", {"counterparty.confirmed_fraud": True}))

    async def test_verdict_on_capacity_approved_hold_has_no_effect(self):
        self.boot({"h": rule(lf("event.amount", "gte", 1))})
        await self.ok(start(ruleset(("H", 1, "h")), cap=0, balance=100))
        a = await self.ok(transfer(2, 40))
        self.assertEqual((a["decision"], a["balance_after"]), ("APPROVE", 60))
        await self.ok(ev(3, "ANALYST_VERDICT", ref_seq=2, verdict="FRAUD"))
        self.assertEqual((await self.ok(transfer(4, 1)))["balance_after"], 59)

    async def test_hold_internal_credit_only_on_legit(self):
        self.boot({"h": rule(lf("event.amount", "gte", 1))})
        await self.ok(start(ruleset(("H", 1, "h")), balance=100))
        await self.ok(transfer(2, 30, to="A-2", rail="INTERNAL"))
        other = dict(customer={**CUST, "id": "C-2"}, account_id="A-2")
        s = ev(3, "SALARY_CREDIT", source="x", amount=1, **other)
        self.assertEqual((await self.ok(s))["balance_after"], 1)  # not credited yet
        await self.ok(ev(4, "ANALYST_VERDICT", ref_seq=2, verdict="LEGIT"))
        s = ev(5, "SALARY_CREDIT", source="x", amount=1, **other)
        self.assertEqual((await self.ok(s))["balance_after"], 32)


class TestCompilerGuards(unittest.TestCase):
    def test_string_value_on_numeric_operator_is_doubted(self):
        # RL 1.4: gt/gte/lt/lte take an integer. A model answer of "50000" silently never matches.
        text = "If the amount is 50000 Taka or more, decline it as mule activity and keep checking the rest."
        self.assertTrue(doubts(text, rule(lf("event.amount", "gte", "50000"), "DECLINE")))

    def test_unnamed_type_change_is_doubted(self):
        # RL 1.7: a type differing from the fact is always named ("the number 1"). Unnamed -> suspicious.
        text = "If the payee is new to this customer, hold it as mule activity and keep checking the rest."
        self.assertTrue(doubts(text, rule(lf("counterparty.is_new", "eq", "true"))))


    def test_named_number_on_boolean_is_accepted(self):
        # RL 1.4/1.7: "equals the number 1" on a boolean is a legit, never-matching rule.
        text = ("If whether the payee is new equals the number 1, hold it as mule activity "
                "and keep checking the rest.")
        self.assertEqual(doubts(text, rule(lf("counterparty.is_new", "eq", 1))), [])

    def test_number_of_is_not_a_type_name(self):
        text = ("If the number of failed logins in the 30 minutes before this one is 2 or more and the payee is new, "
                "hold it as mule activity and keep checking the rest.")
        self.assertTrue(doubts(text, rule({"all": [lf("f.failed_logins_30m", "gte", 2),
                                                   lf("counterparty.is_new", "eq", 1)]})))

    def test_list_shapes(self):
        t = 'If the memo contains any of these, ignoring case: "x", hold it as mule activity and keep checking the rest.'
        self.assertTrue(doubts(t, rule(lf("event.memo", "contains_any", "x"))))
        self.assertTrue(doubts(t, rule(lf("event.memo", "contains_any", ["x", 1]))))
        self.assertEqual(doubts(t, rule(lf("event.memo", "contains_any", ["x"]))), [])


    def test_numeric_op_on_string_fact_is_doubted(self):
        # "aged 60 or more" is the enum "60+" (RL 1.7), never age_band gte 60.
        t = "If the customer is aged 60 or more, hold it as mule activity and keep checking the rest."
        self.assertTrue(doubts(t, rule(lf("event.customer.age_band", "gte", 60))))


class TestInclusionDoubts(unittest.TestCase):
    def test_twins(self):
        from tests.eval_rules import CASES
        for text, want in CASES:  # the hand-written answers must never be doubted
            self.assertEqual([d for d in doubts(text, want) if "current event" in d], [], text)
        inc = ("If the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
               "from the same account in the 30 minutes before this one, counting this one too, is 5 or more, "
               "hold it as mule activity and keep checking the rest.")
        self.assertTrue(doubts(inc, rule(lf("f.out_sum_30m", "gte", 5))))
        exc = inc.replace("counting this one too", "not counting this one")
        self.assertTrue(doubts(exc, rule(lf("f.out_sum_30m_inc", "gte", 5))))


class TestCompileFallback(unittest.IsolatedAsyncioTestCase):
    async def test_one_failed_rule_does_not_fail_the_ruleset(self):
        from app.compiler import CompileError, Compiler
        good = rule(lf("event.amount", "gte", 1))
        c = Compiler()

        async def fake(text):
            if text == "bad":
                raise CompileError("x")
            return good
        c.rule = fake
        out = await c.compile(ruleset(("A", 1, "ok"), ("B", 2, "bad")))
        self.assertEqual(out[0]["when"], good["when"])
        self.assertEqual((out[1]["id"], out[1]["when"], out[1]["stop"]), ("B", {"any": []}, False))


    async def test_every_rule_failed_raises(self):
        from app.compiler import CompileError, Compiler
        c = Compiler()

        async def fake(text):
            raise CompileError(text)
        c.rule = fake
        with self.assertRaises(CompileError):
            await c.compile(ruleset(("A", 1, "bad1"), ("B", 2, "bad2")))
        self.assertEqual(await c.compile(ruleset()), [])  # an empty ruleset still compiles


class TestRetryLoop(unittest.IsolatedAsyncioTestCase):
    async def test_doubtful_answer_returned_when_rescue_times_out(self):
        from app.compiler import Compiler
        text = "If the amount is 50000 Taka or more, decline it as mule activity and keep checking the rest."
        first = rule(lf("event.amount", "gte", "50000"), "DECLINE")  # doubted: string on gte
        self.assertTrue(doubts(text, first))
        c = Compiler()
        c.budget, c.hedge = 0.6, 0.2
        calls = []

        async def fake(text, notes, timeout, quick=False):
            calls.append(quick)
            if len(calls) == 1:
                return first
            await asyncio.sleep(60)  # every retry hangs

        c._ask = fake
        t = time.monotonic()
        got = await c.rule(text)
        took = time.monotonic() - t
        self.assertIs(got, first)
        self.assertLess(took, c.budget + 0.1)


class TestTiming(Base):
    async def test_three_gaps_in_one_wave_answer_fast(self):
        self.boot()
        await self.ok(start(ruleset(), gap=1500))
        t = time.monotonic()
        await asyncio.gather(*(self.ok(transfer(s, 1)) for s in (3, 5, 7, 9)))
        self.assertLess(time.monotonic() - t, 2.5)

    async def test_long_night_stays_fast(self):
        # 2000-event night, ruleset reading many windowed features: last events must still be quick.
        names = ["f.out_sum_90m", "f.out_count_30m", "f.failed_logins_60m", "f.payers_60m", "f.cust_amt_60m",
                 "f.dev_people_60m", "f.mins_since_out", "f.out_new_sum_90m", "f.tr_max_60m", "f.agents_90m"]
        self.boot({"x": rule({"any": [lf(n, "eq", -1) for n in names]})})
        await self.ok(start(ruleset(("X", 1, "x")), balance=10**9))
        for s in range(2, 2000):
            await self.ok(at(transfer(s, 1), 2 + s // 10, s % 10))
        t = time.monotonic()
        await self.ok(at(transfer(2000, 1), 203))
        self.assertLess(time.monotonic() - t, 0.5)


if __name__ == "__main__":
    unittest.main()
