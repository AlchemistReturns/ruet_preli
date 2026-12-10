"""Compiled rules: condition evaluation and how matched rules combine."""
import os
import unicodedata

from .facts import BUILTINS, FEATURES, fact_value
from .validation import is_int

# The statement does not say how several matched rules combine; both choices are switchable.
DECISION_MODE = os.getenv("DECISION_MODE", "strictest")  # strictest | first | last
REASONS_MODE = os.getenv("REASONS_MODE", "all")          # all | deciding
STRICTNESS = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def same(a, b):
    """Equal with strict JSON types: true is not 1."""
    return type(a) is type(b) and a is not None and a == b


def fold(text):
    return unicodedata.normalize("NFC", text).lower()


def leaf(op, fact, value):
    if op == "is_missing":
        return fact is None
    if fact is None:
        return False
    if op in ("gt", "gte", "lt", "lte"):
        if not (is_int(fact) and is_int(value)):
            return False
        return {"gt": fact > value, "gte": fact >= value, "lt": fact < value, "lte": fact <= value}[op]
    if op == "eq":
        return same(fact, value)
    if op == "neq":
        return value is not None and type(fact) is type(value) and fact != value
    if not isinstance(value, list):
        return False
    if op == "in":
        return any(same(fact, v) for v in value)
    if op == "not_in":
        return isinstance(fact, (str, int, bool)) and not any(same(fact, v) for v in value)
    if op == "contains_any":
        if not isinstance(fact, str):
            return False
        hay = fold(fact)
        return any(isinstance(v, str) and fold(v) in hay for v in value)
    return False


def holds(cond, get):
    if "all" in cond:
        return all(holds(c, get) for c in cond["all"])
    if "any" in cond:
        return any(holds(c, get) for c in cond["any"])
    if "not" in cond:
        return not holds(cond["not"], get)
    return leaf(cond["op"], get(cond["fact"]), cond.get("value"))


def facts_of(cond):
    if "all" in cond or "any" in cond:
        for child in cond.get("all", cond.get("any")):
            yield from facts_of(child)
    elif "not" in cond:
        yield from facts_of(cond["not"])
    else:
        yield cond["fact"]


class Ruleset:
    """rules: enabled compiled rules, each {id, priority, when, then, stop}."""

    def __init__(self, default, rules):
        self.default = default
        self.rules = sorted(rules, key=lambda r: (r["priority"], r["id"]))
        names = dict.fromkeys(f for r in self.rules for f in facts_of(r["when"]))
        self.echoed = [n for n in names if n in BUILTINS or n in FEATURES]

    def evaluate(self, event, night):
        cache = {}

        def get(name):
            if name not in cache:
                cache[name] = fact_value(name, event, night)
            return cache[name]

        matched = []
        for rule in self.rules:
            if holds(rule["when"], get):
                matched.append(rule)
                if rule["stop"]:
                    break
        facts = {name: get(name) for name in self.echoed}
        decision, reasons = combine(matched, self.default)
        freeze = decision == "DECLINE" and any(
            r["then"]["decision"] == "DECLINE" and r["then"]["freeze"] for r in matched)
        return decision, reasons, [r["id"] for r in matched], freeze, facts


def combine(matched, default):
    if not matched:
        return default["decision"], [default["reason"]]
    decisions = [r["then"]["decision"] for r in matched]
    if DECISION_MODE == "first":
        decision = decisions[0]
    elif DECISION_MODE == "last":
        decision = decisions[-1]
    else:
        decision = max(decisions, key=STRICTNESS.__getitem__)
    reasons = [
        r["then"]["reason"] for r in matched
        if REASONS_MODE == "all" or r["then"]["decision"] == decision
    ]
    return decision, [r for r in dict.fromkeys(reasons) if r != "NONE"] or ["NONE"]
