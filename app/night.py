"""One night: ordering, duplicates, gaps, ledger and the decision pipeline."""
import asyncio
import json
import logging
import os

from .rules import Ruleset
from .validation import MONEY_IN, MONEY_OUT, ApiError, check_accounts

log = logging.getLogger("nightwatch")


def ack():
    return {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def canonical(event):
    """Payload identity: the cleaned event without received_at (PS 7.2: unlisted fields are ignored,
    received_at is network noise). json.dumps keeps true and 1 apart, unlike dict equality."""
    return json.dumps({k: v for k, v in event.items() if k != "received_at"}, sort_keys=True)


class Entry:
    def __init__(self, raw, event, arrived, done):
        self.raw, self.event, self.arrived, self.done = raw, event, arrived, done
        self.compile = None


class Night:
    def __init__(self, start, compiler):
        config = start["config"]
        self.compiler = compiler
        # GAP_GRACE_MS: optional extra wait for network jitter. Safe while gap + grace < 1.5 s + 4 s (PS 6.2: a late
        # copy comes >= 4 s after the slot was given up) and the wait still fits the 8 s request limit.
        self.gap = (config["gap_timeout_ms"] + float(os.getenv("GAP_GRACE_MS", "0"))) / 1000
        self.capacity = config["hold_capacity_per_hour"]
        self.balance = {a["account_id"]: a["balance"] for a in config["accounts"]}
        self.frozen, self.fraud_payees = set(), set()
        self.open_holds = {}   # seq -> event
        self.hold_count = {}   # clock hour -> final holds
        self.history = []
        self.transfers = {}    # seq -> payee account
        self.ruleset = None
        self.entries = {}
        self.next_seq = 1
        self.timer = None

    # --- delivery -----------------------------------------------------------

    async def submit(self, raw, event):
        """raw is the full payload as received; event holds only the listed fields."""
        check_accounts(event, self.balance)
        entry = self.entries.get(event["seq"])
        if entry:
            if entry.raw != canonical(event):
                raise ApiError(409, "PAYLOAD_MISMATCH")
        elif event["seq"] < self.next_seq:
            raise ApiError(409, "STALE_SEQ")
        else:
            self.check_ts(event)
            loop = asyncio.get_running_loop()
            entry = Entry(canonical(event), event, loop.time(), loop.create_future())
            self.entries[event["seq"]] = entry
            rules = event.get("rules") or event.get("config", {}).get("rules")
            if rules:
                # Compile on arrival, even if the event must still wait for its turn.
                entry.compile = asyncio.create_task(self.compiler.compile(rules))
                entry.compile.add_done_callback(lambda _: self.drain())
            self.drain()
        return await asyncio.shield(entry.done)

    def check_ts(self, event):
        """PS 7.2: ts increases with seq. Rejects only a ts that goes backwards against the nearest accepted
        neighbours; an equal ts is allowed (one second is the timestamp resolution, and a false 400 stalls the night)."""
        seq, ts = event["seq"], event["ts"]  # same fixed format and offset: string order is time order
        lower = max((s for s in self.entries if s < seq), default=None)
        higher = min((s for s in self.entries if s > seq), default=None)
        if (lower is not None and self.entries[lower].event["ts"] > ts) or (
                higher is not None and self.entries[higher].event["ts"] < ts):
            raise ApiError(400, "INVALID_FIELD", "ts")

    def drain(self):
        """Process everything whose turn has come, then arm the timer for the next gap."""
        while True:
            entry = self.entries.get(self.next_seq)
            if entry:
                if entry.compile and not entry.compile.done():
                    return
                self.next_seq += 1
                try:
                    result = self.process(entry)
                except Exception:
                    log.exception("processing failed at seq %s", entry.event["seq"])
                    result = (500, {"error": "INTERNAL"})
                entry.done.set_result(result)
                continue
            waiting = [e for s, e in self.entries.items() if s > self.next_seq]
            if self.timer:
                self.timer.cancel()
                self.timer = None
            if not waiting:
                return
            loop = asyncio.get_running_loop()
            deadline = min(e.arrived for e in waiting) + self.gap
            if loop.time() < deadline:
                self.timer = loop.call_at(deadline, self.drain)
                return
            self.next_seq = min(e.event["seq"] for e in waiting)

    # --- one event, in its turn ----------------------------------------------

    def process(self, entry):
        event = entry.event
        kind = event["type"]
        status, body = 200, ack()
        if entry.compile:
            status, body = self.install_rules(entry)
        elif kind == "ANALYST_VERDICT":
            self.verdict(event)
        elif kind in MONEY_IN or kind in MONEY_OUT:
            body = self.money(event)
        self.history.append(event)
        return status, body

    def install_rules(self, entry):
        rules = entry.event.get("rules") or entry.event["config"]["rules"]
        error = entry.compile.exception()
        if error is None:
            self.ruleset = Ruleset(rules["default"], entry.compile.result())
            return 200, ack()
        log.error("ruleset %s did not compile: %r", rules["version"], error)
        if self.ruleset is None:
            self.ruleset = Ruleset(rules["default"], [])
        return 422, {"error": "COMPILATION_FAILED"}

    def verdict(self, event):
        ref, fraud = event["ref_seq"], event["verdict"] == "FRAUD"
        if fraud and ref in self.transfers:
            self.fraud_payees.add(self.transfers[ref])
        held = self.open_holds.pop(ref, None)
        if held is None:
            return
        if fraud:
            self.balance[held["account_id"]] += held["amount"]
        elif held.get("rail") == "INTERNAL":
            self.balance[held["counterparty"]["account_id"]] += held["amount"]

    def money(self, event):
        account, amount = event["account_id"], event["amount"]
        if event["type"] in MONEY_IN:
            self.balance[account] += amount
            return self.reply(event, "APPROVE", ["NONE"], why="incoming money is always credited")
        if event["type"] == "TRANSFER":
            self.transfers[event["seq"]] = event["counterparty"]["account_id"]
        if account in self.frozen:
            return self.reply(event, "DECLINE", ["ACCOUNT_FROZEN"], why="the source account is frozen")
        if self.balance[account] < amount:
            return self.reply(event, "DECLINE", ["INSUFFICIENT_FUNDS"],
                              why=f"available balance {self.balance[account]} is lower than {amount}")

        decision, reasons, matched, freeze, facts = self.ruleset.evaluate(event, self)
        why = f"matched {', '.join(matched)}" if matched else "no rule matched, default applied"
        if decision == "HOLD":
            hour = event["ts"][:13]
            if self.hold_count.get(hour, 0) >= self.capacity:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
                why += "; analysts are at capacity this hour"
            else:
                self.hold_count[hour] = self.hold_count.get(hour, 0) + 1
                self.open_holds[event["seq"]] = event
        if decision != "DECLINE":
            self.balance[account] -= amount
        if decision == "APPROVE" and event.get("rail") == "INTERNAL":
            self.balance[event["counterparty"]["account_id"]] += amount
        actions = []
        if freeze:
            self.frozen.add(account)
            actions = [{"type": "FREEZE", "account_id": account}]
        return self.reply(event, decision, reasons, matched, actions, facts, why)

    def reply(self, event, decision, reasons, matched=(), actions=(), facts=None, why=""):
        text = f"{decision} ({', '.join(reasons)}): {why}."
        if facts:
            text += " Facts: " + ", ".join(f"{k}={v}" for k, v in facts.items()) + "."
        return {
            "decision": decision, "reason_codes": list(reasons), "matched_rules": list(matched),
            "actions": list(actions), "balance_after": self.balance[event["account_id"]],
            "facts": facts or {}, "explanation": text,
        }
