"""Turns the English of a rule into a compiled rule with an OpenAI model, then checks it.

The model proposes. Code verifies: the outcome words are fixed by the rule language, so they
are read directly from the text, and every number and quoted string must be accounted for.
"""
import asyncio
import json
import logging
import os
import re
import time

import httpx

from .facts import BUILTINS, FEATURES
from .validation import SCHEMAS, is_int

log = logging.getLogger("nightwatch.compiler")

UNDEFINED = "undefined"
OPS = ["eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"]
REASONS = {
    "ACCOUNT_TAKEOVER": "account takeover", "MULE_ACTIVITY": "mule activity",
    "SOCIAL_ENGINEERING_SCAM": "social engineering scam", "CARD_TESTING": "card testing",
    "DORMANT_REACTIVATION": "dormant reactivation", "NONE": "no fraud reason",
}

EVENT_FIELDS = {
    "type": "event type, one of: " + ", ".join(SCHEMAS),
    "amount": "amount of this event in Taka",
    "account_id": "customer's own account",
    "customer.id": "customer identifier",
    "customer.segment": "STUDENT, SALARIED, BUSINESS, ELDERLY, EXPAT_FAMILY or GENERAL",
    "customer.age_band": "string: 18-25, 26-35, 36-45, 46-59 or 60+",
    "customer.account_age_days": "days since the customer's account was opened",
    "customer.last_active_days": "days since the customer was last active before tonight",
    "customer.avg_monthly_out": "customer's average monthly outgoing amount in Taka",
    "customer.home_geo": "customer's usual city or district",
    "geo": "where this event was made",
    "device_id": "device used",
    "rail": "transfer rail: NPSB, BEFTN, RTGS or INTERNAL",
    "memo": "free text memo written on THIS transfer or cash-out",
    "counterparty.account_id": "payee's account",
    "counterparty.bank": "payee's bank",
    "counterparty.name": "payee's name",
    "counterparty.first_seen": "date (YYYY-MM-DD) this customer first paid this payee, null if never",
    "agent_id": "MFS agent who paid the cash out",
    "card_id": "card used",
    "merchant.id": "merchant",
    "merchant.category": "what the merchant sells, e.g. GROCERY",
    "merchant.country": "merchant's country, e.g. BD",
    "entry_mode": "how the card was used: ONLINE or POS",
    "biller_category": "kind of bill, e.g. ELECTRICITY",
    "source": "who paid the salary",
    "source_country": "where the remittance came from",
    "success": "boolean, whether THIS login worked",
    "old_device_id": "device before the change, on THIS device change event",
    "new_device_id": "device after the change, on THIS device change event (not an earlier one)",
    "method": "how the password was reset in THIS password reset",
    "beneficiary.account_id": "account saved as payee",
    "beneficiary.bank": "saved payee's bank",
    "beneficiary.name": "saved payee's name",
    "ref_seq": "seq of the event the verdict is about",
    "verdict": "FRAUD or LEGIT",
}
BUILTIN_TEXT = {
    "account.balance": "what the customer can still spend from the account just before this event",
    "txn.hour": "hour 0-23 on a Dhaka clock when the event happened",
    "txn.geo_is_home": "boolean: event made in exactly the customer's usual city or district",
    "txn.amount_pct_of_monthly_avg": "amount as a whole percentage of the customer's average monthly outgoing",
    "counterparty.is_new": "boolean: transfer to a payee this customer has never paid before",
    "counterparty.first_seen_days": "how many days ago the customer first paid this payee",
    "counterparty.confirmed_fraud": "boolean: analysts have confirmed this payee as a fraudster",
    "counterparty.mins_since_beneficiary_add":
        "minutes since this customer last added this payee as a beneficiary",
}
TYPE_TEXT = {
    "TRANSFER": "transfers", "MFS_CASHOUT": "MFS cash-outs", "CARD_TXN": "card payments",
    "BILL_PAY": "bill payments", "LOGIN": "logins", "PASSWORD_RESET": "password resets",
    "DEVICE_CHANGE": "device changes", "SIM_SWAP": "SIM swaps",
}
KEY_TEXT = {
    "account_id": "account", "customer.id": "customer", "card_id": "card", "device_id": "device",
    "counterparty.account_id": "payee account",
}
FIELD_TEXT = {
    "amount": "amount", "agent_id": "MFS agents", "account_id": "sending accounts",
    "customer.id": "customers", "device_id": "devices", "memo": "memo", "method": "reset method",
    "new_device_id": "new device",
}


def describe(f):
    what = " or ".join(TYPE_TEXT[t] for t in f.types)
    scope = f"{what} of the same {KEY_TEXT[f.key]}"
    if f.where_text:
        scope += f" {f.where_text}"
    if f.agg == "since":
        return f"whole minutes since the latest earlier of: {scope}"
    if f.agg == "last":
        return f"{FIELD_TEXT[f.field]} of the latest earlier of: {scope}"
    lead = {
        "count": "number of", "sum": "total amount of", "max": "largest amount among",
        "distinct": f"number of different {FIELD_TEXT.get(f.field, f.field)} among",
    }[f.agg]
    tail = "CURRENT EVENT ALSO COUNTS" if f.inc else "current event does not count"
    return f"{lead} earlier {scope}, in the {f.window} minutes before; {tail}"


CATALOG = {
    **{f"event.{k}": v for k, v in EVENT_FIELDS.items()},
    **BUILTIN_TEXT,
    **{name: describe(f) for name, f in sorted(FEATURES.items())},
}
assert set(BUILTIN_TEXT) == set(BUILTINS)

PROMPT = """You translate one bank fraud rule from English into an exact JSON rule. Translate literally; \
never add, drop, fix or simplify a condition, even if it looks like a mistake.

Output: condition, decision, reason, freeze, stop. A condition is one of
{"fact","op","value","phrase"} | {"all":[...]} | {"any":[...]} | {"not":condition}
`phrase` is the words of the rule that name the fact, copied from the text.

FACTS (name: meaning)
""" + "\n".join(f"{k}: {v}" for k, v in CATALOG.items()) + """

Choosing the fact
- Match every detail: what is counted, whose it is (account, customer, card, device, payee), the window in \
minutes, and whether the current event / this one is included in the count.
- If no fact matches every detail (a different window, a risk score, another kind of count), use "undefined". \
Never substitute the nearest fact.
- Some facts differ only in whether the current event counts, or in their name. If the text says this event is \
included, pick the one where the current event also counts; otherwise pick the one where it does not.
- "a transfer to a payee never paid before" is the single leaf counterparty.is_new eq true. Do not add a leaf on \
event.type for it. Add an event.type leaf only when the text states the kind of event as its own condition.

Operators
- X or more / at least X: gte. X or less / no more than X: lte. more than X: gt. less than X: lt.
- is / equals: eq. is not equal to / is something other than: neq. is one of: in. is none of: not_in, also for \
one element. contains any of these, ignoring case: contains_any. is missing or null: is_missing with value null.
- "it is not the case that ...": a not node around the whole group it covers. Never fold it into neq or not_in, \
and never invert an operator instead.
- A boolean said to be false is eq false, not a not node.
- Empty list of values: []. "all of an empty list of conditions": {"all":[]}; "any" likewise {"any":[]}.

Values
- Copy numbers and quoted strings exactly, with case, spacing and Bangla.
- If the type is named, keep that type: the number 1 is 1, the string "7000" is "7000", even where the fact holds \
another type. Such a rule may never match; that is intended. Still choose the fact by its meaning: a type mismatch \
never makes the fact undefined.
- Segments, rails, age bands, entry modes, verdicts and event types use the exact enum strings.

Grouping: keep the grouping the words give. both/all/together: all. either/any one of: any. Keep the order spoken.

Outcome: reason is the fraud family named, or NONE for "no fraud reason". freeze is true only if the text says to \
freeze the account. "don't check any further rules": stop true. "keep checking the rest": stop false."""

_SCALAR = [{"type": "string"}, {"type": "integer"}, {"type": "boolean"}, {"type": "null"}]


def _obj(props):
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


_COND = {"$ref": "#/$defs/condition"}
SCHEMA = {
    **_obj({
        "condition": _COND,
        "decision": {"type": "string", "enum": ["APPROVE", "HOLD", "DECLINE"]},
        "reason": {"type": "string", "enum": list(REASONS)},
        "freeze": {"type": "boolean"},
        "stop": {"type": "boolean"},
    }),
    "$defs": {"condition": {"anyOf": [
        _obj({
            "phrase": {"type": "string"},
            "fact": {"type": "string", "enum": [*CATALOG, UNDEFINED]},
            "op": {"type": "string", "enum": OPS},
            "value": {"anyOf": [*_SCALAR, {"type": "array", "items": {"anyOf": _SCALAR}}]},
        }),
        _obj({"all": {"type": "array", "items": _COND}}),
        _obj({"any": {"type": "array", "items": _COND}}),
        _obj({"not": _COND}),
    ]}},
}


class CompileError(Exception):
    pass


# --- checks -------------------------------------------------------------------

QUOTED = re.compile(r'"([^"]*)"|“([^”]*)”')
NUMBER = re.compile(r"(?<![\w.])-?\d+")


def leaves(cond):
    if "all" in cond or "any" in cond:
        for child in cond.get("all", cond.get("any")):
            yield from leaves(child)
    elif "not" in cond:
        yield from leaves(cond["not"])
    else:
        yield cond


def check_shape(cond):
    if not isinstance(cond, dict):
        raise CompileError("condition is not an object")
    for group in ("all", "any"):
        if group in cond:
            if not isinstance(cond[group], list):
                raise CompileError(f"{group} is not a list")
            for child in cond[group]:
                check_shape(child)
            return
    if "not" in cond:
        check_shape(cond["not"])
        return
    if cond.get("op") not in OPS:
        raise CompileError(f"bad operator {cond.get('op')!r}")
    if cond.get("fact") not in CATALOG and cond.get("fact") != UNDEFINED:
        raise CompileError(f"unknown fact {cond.get('fact')!r}")
    if cond["op"] in ("in", "not_in", "contains_any") and not isinstance(cond.get("value"), list):
        raise CompileError(f"{cond['op']} needs a list value")


def spoken_outcome(text):
    """The outcome parts that the published wording fixes without doubt."""
    plain = QUOTED.sub(" ", text).lower().replace("’", "'")
    out = {}
    decisions = {d for d in ("approve", "hold", "decline") if re.search(rf"\b{d}\b", plain)}
    if len(decisions) == 1:
        out["decision"] = decisions.pop().upper()
    reasons = {code for code, words in REASONS.items() if words in plain}
    if len(reasons) == 1:
        out["reason"] = reasons.pop()
    further, rest = "further rule" in plain, bool(re.search(r"check\w* the rest", plain))
    if further != rest:
        out["stop"] = further
    out["freeze"] = bool(re.search(r"\bfreez", plain))
    return out


INT_FIELDS = {"amount", "customer.account_age_days", "customer.last_active_days",
              "customer.avg_monthly_out", "ref_seq"}
BOOL_FACTS = {"event.success", "txn.geo_is_home", "counterparty.is_new", "counterparty.confirmed_fraud"}


def fact_type(name):
    """JSON type a fact holds (RL 2), or None when undefined."""
    if name in BOOL_FACTS:
        return bool
    if name.startswith("event."):
        return int if name[6:] in INT_FIELDS else str
    if name in BUILTINS:
        return int
    feature = FEATURES.get(name)
    if feature:
        return str if feature.agg == "last" else int
    return None


def _jtype(v):
    return bool if isinstance(v, bool) else int if is_int(v) else str if isinstance(v, str) else None


def type_doubts(text, lf):
    """RL 1.4 value shapes, and RL 1.7: a value of another type than the fact is always named."""
    op, value, fact = lf["op"], lf.get("value"), lf["fact"]
    if op in ("gt", "gte", "lt", "lte"):
        if not is_int(value):
            return [f"{op} on {fact} needs a whole number, got {value!r}"]
        kind = fact_type(fact)
        return [] if kind in (int, None) else [f"{op} compares numbers but {fact} holds a {kind.__name__}"]
    if op in ("in", "not_in", "contains_any") and not isinstance(value, list):
        return [f"{op} on {fact} needs a list"]
    if op == "contains_any":
        return [] if all(isinstance(v, str) for v in value) else [f"contains_any on {fact} needs strings"]
    if op not in ("eq", "neq", "in", "not_in"):
        return []
    want = fact_type(fact)
    if want is None:
        return []
    # "the number of ..." (a count) and "which is never true" (empty lists) do not name a type.
    plain = re.sub(r"which is (always|never) true", " ", text.lower())
    named = {int: bool(re.search(r"the number -?\d", plain)), str: bool(re.search(r'the string ["“]', plain)),
             bool: bool(re.search(r"\b(true|false)\b", plain)), None: bool(re.search(r"\bnull\b", plain))}
    found = []
    for v in value if isinstance(value, list) else [value]:
        got = _jtype(v)
        if got is not want and not named[got]:
            found.append(f"{fact} holds a {want.__name__} but the value {v!r} is not one, and the text names no type")
    return found


INC_YES = re.compile(r"(?<!not )(?<!without )\b(including|counting) (this|the current|the one)"
                     r"|\b(this|the current) (one|event|transfer|payment) (too|included|also counts)"
                     r"|\bwith (this|the current) (one|event|transfer|payment) included")
INC_NO = re.compile(r"\b(not|without) (including|counting) (this|the current|the one)|\bexcluding (this|the current)")


def inclusion_doubts(text, rule):
    """RL 2 twins differ only in whether the current event counts; the text says which (RL 1.7)."""
    plain = QUOTED.sub(" ", text).lower()
    inc = [FEATURES[lf["fact"]].inc for lf in leaves(rule["when"]) if lf.get("fact") in FEATURES]
    if not inc:
        return []
    if INC_YES.search(plain) and not any(inc):
        return ["the text counts the current event, but no chosen feature includes it"]
    if INC_NO.search(plain) and all(inc):
        return ["the text excludes the current event, but the chosen feature includes it"]
    return []


def doubts(text, rule):
    """Signs that the translation lost, invented or altered something."""
    found = inclusion_doubts(text, rule)
    said = {int(n) for n in NUMBER.findall(QUOTED.sub(" ", text))}
    quoted = [a or b for a, b in QUOTED.findall(text)]
    numbers, strings, explained = set(), set(), set()
    for lf in leaves(rule["when"]):
        found += type_doubts(text, lf)
        value = lf.get("value")
        for v in value if isinstance(value, list) else [value]:
            if is_int(v):
                numbers.add(v)
            elif isinstance(v, str):
                strings.add(v)
                explained |= {int(n) for n in re.findall(r"\d+", v)}
        if lf["fact"] == UNDEFINED:
            explained |= {int(n) for n in NUMBER.findall(lf.get("phrase", ""))}
        feature = FEATURES.get(lf["fact"])
        if feature:
            explained |= {int(n) for n in re.findall(r"\d+", feature.where_text)}
            if feature.window:
                explained.add(feature.window)
                if feature.window not in said:
                    found.append(f"{lf['fact']} has a {feature.window} minute window that the text never says")
    for n in sorted(said - numbers - explained):
        found.append(f"the number {n} in the text is not used")
    for n in sorted(numbers - said):
        found.append(f"the value {n} is not in the text")
    for s in quoted:
        if s not in strings:
            found.append(f'the quoted string "{s}" is not used exactly')
    return found


def finish(text, out):
    if not isinstance(out, dict) or "condition" not in out:
        raise CompileError("no condition in output")
    check_shape(out["condition"])
    outcome = {k: out.get(k) for k in ("decision", "reason", "freeze", "stop")} | spoken_outcome(text)
    if outcome["decision"] not in ("APPROVE", "HOLD", "DECLINE") or outcome["reason"] not in REASONS:
        raise CompileError("bad outcome")
    return {
        "when": out["condition"],
        "then": {"decision": outcome["decision"], "reason": outcome["reason"],
                 "freeze": bool(outcome["freeze"]) and outcome["decision"] == "DECLINE"},
        "stop": bool(outcome["stop"]),
    }


def meaning(rule):
    """Rule without the phrases, to compare two translations."""
    def strip(c):
        if "all" in c or "any" in c:
            group = "all" if "all" in c else "any"
            children = [strip(x) for x in c[group]]
            return children[0] if len(children) == 1 else {group: children}  # all of one is that one
        if "not" in c:
            return {"not": strip(c["not"])}
        return {"fact": c["fact"], "op": c["op"], "value": None if c["op"] == "is_missing" else c.get("value")}
    return json.dumps([strip(rule["when"]), rule["then"], rule["stop"]], sort_keys=True, ensure_ascii=False)


# --- model calls ----------------------------------------------------------------

class Compiler:
    """Compiles rulesets. Finished rules are cached by text; one translation in flight per text."""

    def __init__(self):
        self.model = os.getenv("OPENAI_MODEL") or "gpt-6-luna"
        self.effort = os.getenv("OPENAI_REASONING_EFFORT", "medium")
        # Live: 8.40 s answers at budget 7 (network + load add ~1.4 s), so 6 keeps the 8 s limit with margin.
        self.budget = float(os.getenv("COMPILE_BUDGET_S", "6"))
        self.hedge = float(os.getenv("COMPILE_HEDGE_S", "2.5"))
        self.url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
        self.client = None
        self.done, self.running = {}, {}

    async def compile(self, ruleset):
        """Compiled enabled rules. Disabled rules are skipped completely. A rule that fails never matches."""
        live = [r for r in ruleset["rules"] if r["enabled"]]
        compiled = await asyncio.gather(*(self.rule(r["text"]) for r in live), return_exceptions=True)
        if live and all(isinstance(c, BaseException) for c in compiled):
            raise compiled[0] 
        out = []
        for r, c in zip(live, compiled):
            if isinstance(c, BaseException):
                # One untranslatable rule must not 422 the whole ruleset (RL 1.8: a 422 fails the ACK and later
                # events are graded against the correct rules anyway). It never matches and reads nothing.
                log.error("RULE %s NOT COMPILED, it will never match: %r", r["id"], c)
                c = {"when": {"any": []}, "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
                     "stop": False}
            out.append({"id": r["id"], "priority": r["priority"], **c})
        return out

    async def rule(self, text):
        if text in self.done:
            return self.done[text]
        task = self.running.get(text)
        if task is None:
            task = self.running[text] = asyncio.create_task(self._translate(text))
            task.add_done_callback(lambda _: self.running.pop(text, None))
        return await asyncio.shield(task)

    async def _translate(self, text):
        """First clean answer wins. Ask again only if the model is slow or its answer is doubtful.

        Two equal answers are accepted even with doubts. When the budget runs out, the answer
        with the fewest doubts wins.
        """
        start = time.monotonic()
        asks_left, answers, notes, pending, errors = 3, [], [], set(), []
        try:
            while True:
                left = self.budget - (time.monotonic() - start)
                if left <= 0:
                    break
                if not pending:
                    if not asks_left:
                        break
                    asks_left -= 1
                    pending.add(asyncio.create_task(self._ask(text, notes, left)))
                done, pending = await asyncio.wait(
                    pending, timeout=min(left, self.hedge) if asks_left else left,
                    return_when=asyncio.FIRST_COMPLETED)
                if not done and asks_left:  # slow: race a quicker, low effort request against it
                    asks_left -= 1
                    left = self.budget - (time.monotonic() - start)
                    pending.add(asyncio.create_task(self._ask(text, notes, left, quick=True)))
                for task in done:
                    if task.exception():
                        errors.append(repr(task.exception()))
                        continue
                    rule = task.result()
                    notes = doubts(text, rule)
                    repeated = any(meaning(rule) == meaning(a) for a in answers)
                    answers.append(rule)
                    if not notes or repeated:
                        return self._accept(text, rule, notes, start)
            if not answers:
                raise CompileError(f"no answer in {time.monotonic() - start:.1f}s, errors {errors}, text {text!r}")
            best = min(answers, key=lambda a: len(doubts(text, a)))
            return self._accept(text, best, doubts(text, best), start)
        finally:
            for task in pending:
                task.add_done_callback(lambda t: t.cancelled() or t.exception())  # nobody awaits it
                task.cancel()

    def _accept(self, text, rule, notes, start):
        log.info("compiled in %.1fs%s: %s => %s", time.monotonic() - start,
                 f" WITH DOUBTS {notes}" if notes else "", text, meaning(rule))
        self.done[text] = rule
        return rule

    async def _ask(self, text, notes, timeout, quick=False):
        if self.client is None:
            self.client = httpx.AsyncClient(limits=httpx.Limits(max_keepalive_connections=20))
        user = "RULE TEXT: " + text
        if notes:
            user += (" (END OF RULE TEXT) A previous translation may be wrong: " + "; ".join(notes)
                     + ". Check these points against the text, then translate it again.")
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": PROMPT}, {"role": "user", "content": user}],
            # Plain JSON mode is no substitute: under a burst it took up to 60 s.
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "rule", "strict": True, "schema": SCHEMA}},
        }
        if self.effort:
            payload["reasoning_effort"] = "low" if quick else self.effort
        else:
            payload["temperature"] = 0
        r = await self.client.post(
            self.url, json=payload, timeout=timeout,
            headers={"Authorization": f"Bearer {os.getenv('OPENAI_API_KEY', '')}"})
        if r.status_code != 200:
            raise CompileError(f"{self.model} HTTP {r.status_code}: {r.text[:300]}")
        content = r.json()["choices"][0]["message"].get("content")
        if not content:
            raise CompileError(f"{self.model} gave no content")
        log.info("%s answered in %.1fs", self.model, r.elapsed.total_seconds())
        return finish(text, json.loads(content))
