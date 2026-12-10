"""Turns the draft scenario suite (tests/scenarios/draft/0*.json, not authoritative) into fixed, runnable scenarios.

Run: python -m tests.scenarios.build   -> writes tests/scenarios/suite.json

Normalized scenario: {"id", "title", "source", "steps": [step, ...]}
  step = {"kind": "seq" | "ooo" | "conc", "deliveries": [{"event", "status"?, "body"?}]}
       | {"kind": "sleep", "ms": n}
  "body" is partial: only the keys given are compared.
Known defects fixed here (see REPORT.md): R15, P06, L05/L06/L10/L11, P09/P10 (live-unsafe 422s dropped).
"""
import copy
import json
import pathlib

HERE = pathlib.Path(__file__).parent
SRC = HERE / "draft"
FILES = ["01_rules_and_features.json", "02_ledger_and_verdicts.json", "03_protocol_concurrency_and_validation.json"]


def salary(base, seq, minute, account, customer):
    ts = f"2026-12-10T22:{minute:02d}:00+06:00"
    return {**{k: base[k] for k in ("session_id",)}, "seq": seq, "type": "SALARY_CREDIT", "ts": ts,
            "received_at": ts, "customer": {**base["customer"], "id": customer}, "account_id": account,
            "amount": 1, "source": "Observer"}


def fix(s):
    """Scenario-level corrections. Returns None to drop the scenario."""
    sid = s["id"]
    ev = s["events"]
    if sid == "R15":
        cfg = ev[0]["config"]
        cfg["rules"]["default"]["decision"] = "APPROVE"
        cfg["accounts"] = [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                           {"account_id": "A-2", "customer_id": "C-2", "balance": 100000}]
    if sid in ("L05", "L06"):
        # Observe the ledger after the verdict: LEGIT captures (97500), FRAUD releases (100000).
        want = 97500 if sid == "L05" else 100000
        ev.append(salary(ev[1], 4, 3, "A-1", "C-1"))
        s["assertions"].append({"seq": 4, "fields": {"balance_after": want + 1}})
    if sid in ("L10", "L11"):
        n = len(ev) + 1
        ev.append(salary(ev[1], n, n, "A-2", "C-2"))
        s["assertions"] = [a for a in s["assertions"] if "seq" in a]
        s["assertions"].append({"seq": n, "fields": {"balance_after": 5001}})
    if sid in ("P06", "P07", "P08", "P09", "P10", "P12"):
        return None  # rewritten by hand in extra.json (bespoke assertions / live-unsafe 422s)
    return s


def normalize(s, source):
    expect = {}
    for a in s["assertions"]:
        if "seq" in a:
            e = expect.setdefault(a["seq"], {})
            if "status" in a:
                e["status"] = a["status"]
            if "body" in a:
                e["body"] = a["body"]
            if "fields" in a:
                e["body"] = {**e.get("body", {}), **a["fields"]}
    steps, by_seq, mutated = [], {}, []

    def deliver(event, exp=None):
        d = {"event": event}
        d.update(exp if exp is not None else expect.get(event["seq"], {}))
        return d

    for e in s["events"]:
        if "type" in e:
            by_seq[e["seq"]] = e
            steps.append({"kind": "seq", "deliveries": [deliver(e)]})
        elif e.get("delivery") == "duplicate":
            steps.append({"kind": "seq", "deliveries": [deliver(by_seq[e["of_seq"]], {"same_as_first": True})]})
        elif e.get("delivery") == "mutated_duplicate":
            m = {**by_seq[e["of_seq"]], **e["mutation"]}
            a = next(x for x in s["assertions"] if x.get("delivery") == "mutated_duplicate")
            mutated.append(m)
            steps.append({"kind": "seq", "deliveries": [deliver(m, {"status": a["status"], "body": a["body"]})]})
        elif e.get("delivery") == "gap_timeout":
            steps.append({"kind": "sleep", "ms": 0})  # the next event opens the gap; the sleep goes after it
            s.setdefault("_gap_after", e["advance_after_ms"])
        elif "delivery_order" in e:
            evs = {x["seq"]: x for x in e["events"]}
            by_seq.update(evs)
            steps.append({"kind": "ooo", "deliveries": [deliver(evs[q]) for q in e["delivery_order"]]})
        elif "event" in e:
            exp = {}
            if "expected_status" in e:
                exp = {"status": e["expected_status"], "body": {"error": e["expected_error"]}}
            else:
                for a in s["assertions"]:
                    if "status" in a and "seq" not in a and "delivery" not in a:
                        exp = {"status": a["status"], "body": a["body"]}
                for a in s["assertions"]:
                    if "first_attempt" in a:
                        exp = {**a["first_attempt"]}
            steps.append({"kind": "seq", "deliveries": [deliver(e["event"], exp)]})
        else:
            raise ValueError(f"{s['id']}: unknown event form {list(e)}")
    if s.get("_gap_after"):
        # P04: seq 3 is sent, waits for the given-up gap; then the late copy comes >= 4 s after.
        i = next(i for i, st in enumerate(steps) if st["kind"] == "sleep")
        steps.pop(i)
        steps.insert(i + 1, {"kind": "sleep", "ms": 4500})
    for a in s["assertions"]:  # P03: the second, valid attempt
        if "second_attempt" in a:
            last = steps[-1]["deliveries"][-1]
            last.update({"status": a["second_attempt"]["status"], "body": a["second_attempt"]["fields"]})
    return {"id": s["id"], "title": s["title"], "source": source, "steps": steps}


def main():
    out = []
    for f in FILES:
        for s in json.loads((SRC / f).read_text("utf-8"))["scenarios"]:
            s = fix(copy.deepcopy(s))
            if s:
                out.append(normalize(s, f))
    (HERE / "suite.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), "utf-8")
    print(f"{len(out)} scenarios -> {HERE / 'suite.json'}")


if __name__ == "__main__":
    main()
