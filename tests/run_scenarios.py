"""Scenario runner: Night 0 + fixed draft-suite scenarios + extra.json, in-process or against a live URL.

  python -m tests.run_scenarios --local            # stub compiler from tests/scenarios/compiled.py
  python -m tests.run_scenarios --live URL         # real model; every session_id gets a unique run prefix
  options: --only ID[,ID]   --skip-slow

Exit code 1 on any failure. Compares status/error, decision, reason_codes, matched_rules, actions,
balance_after and every facts value (explanation ignored). Extra keyword-table facts are failures (PS 8.2).
"""
import argparse
import asyncio
import copy
import json
import pathlib
import sys
import time
import uuid

import httpx

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from app.facts import BUILTINS, FEATURES  # noqa: E402
from tests.scenarios.compiled import TABLE  # noqa: E402

GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after")
STAGGER = 0.03


class Stub:
    def __init__(self, delay=0):
        self.delay = delay

    async def compile(self, ruleset):
        await asyncio.sleep(self.delay)
        return [{"id": r["id"], "priority": r["priority"], **TABLE[r["text"]]}
                for r in ruleset["rules"] if r["enabled"]]


def night0():
    d = json.loads((ROOT / "tests/night_0.json").read_text("utf-8"))
    steps, i, dl = [], 0, d["deliveries"]
    while i < len(dl):
        x = dl[i]
        if x["wave"] == "seq":
            steps.append({"kind": "seq", "deliveries": [x]})
            i += 1
        else:
            group = [y for y in dl[i:] if y["wave"] == x["wave"] and y.get("block") == x.get("block")]
            steps.append({"kind": x["wave"], "deliveries": group})
            i += len(group)
    return [{"id": "N0", "title": "Official Night 0 (P-03)", "source": "night_0.json", "steps": steps, "full": True}]


def load(names):
    out = night0()
    for n in names:
        p = ROOT / "tests/scenarios" / n
        if p.exists():
            out += json.loads(p.read_text("utf-8"))
    return out


def texts(scenario):
    found = []

    def walk(o):
        if isinstance(o, dict):
            if "text" in o and "priority" in o:
                found.append(o["text"])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(scenario["steps"])
    return found


def diff(d, status, body, first):
    """List of human-readable mismatches for one delivery."""
    out = []
    if d.get("same_as_first"):
        return [] if (status, body) == first else [f"duplicate gave {status} {body}, first was {first}"]
    want_status = d.get("status", 200 if "body" in d else None)
    if want_status is not None and status != want_status:
        out.append(f"status {status} != {want_status} body={body}")
        return out
    want = d.get("body")
    if want is None:
        return out
    if "error" in want:
        if body.get("error") != want["error"]:
            out.append(f"error {body.get('error')} != {want['error']}")
        return out
    for k in GRADED:
        if k in want and body.get(k) != want[k]:
            out.append(f"{k}: {body.get(k)!r} != {want[k]!r}")
    if "facts" in want:
        got = body.get("facts") or {}
        for k, v in want["facts"].items():
            if got.get(k, None) != v or (k in got and type(got[k]) is not type(v)):
                out.append(f"facts.{k}: {got.get(k, '<absent>')!r} != {v!r}")
        for k in got:
            if k not in want["facts"] and (k in BUILTINS or k in FEATURES):
                out.append(f"facts.{k}: echoed but not expected")
    return out


async def run_one(client, sc, run_id):
    fails, lat, first = [], [], {}

    async def send(d, delay):
        await asyncio.sleep(delay)
        ev = d["event"]
        if isinstance(ev, dict) and "session_id" in ev:
            ev = {**ev, "session_id": f"{run_id}-{sc['id']}-{ev['session_id']}"}
        t = time.monotonic()
        if isinstance(ev, str):  # raw body for MALFORMED_JSON cases
            r = await client.post("/decide", content=ev.encode("utf-8", "surrogateescape"),
                                  headers={"content-type": "application/json"})
        else:
            r = await client.post("/decide", json=ev)
        took = time.monotonic() - t
        try:
            body = r.json()
        except ValueError:
            body = {"_raw": r.text[:200]}
        return r.status_code, body, took

    for step in sc["steps"]:
        if step["kind"] == "sleep":
            await asyncio.sleep(step["ms"] / 1000)
            continue
        ds = step["deliveries"]
        if step["kind"] == "seq":
            results = [await send(d, 0) for d in ds]
        else:  # ooo / conc: concurrently in the given order with a small stagger
            stag = STAGGER if step["kind"] == "ooo" else 0
            results = await asyncio.gather(*(send(d, i * stag) for i, d in enumerate(ds)))
        for d, (status, body, took) in zip(ds, results):
            seq = d["event"].get("seq") if isinstance(d["event"], dict) else None
            lat.append(took)
            if took > 2:
                print(f"  slow: {sc['id']} seq {seq} took {took:.2f}s")
            if took > d.get("max_s", 8):
                fails.append(f"seq {seq}: took {took:.2f}s > {d.get('max_s', 8)}s")
            key = (seq, json.dumps(d["event"], sort_keys=True))
            for m in diff(d, status, body, first.get(key)):
                fails.append(f"seq {seq}: {m}")
            if status != 400:
                first.setdefault(key, (status, body))
    return fails, lat


async def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--local", action="store_true")
    g.add_argument("--live")
    ap.add_argument("--only")
    ap.add_argument("--skip-slow", action="store_true")
    a = ap.parse_args()
    scenarios = load(["suite.json", "extra.json"])
    if a.only:
        keep = set(a.only.split(","))
        scenarios = [s for s in scenarios if s["id"] in keep]
    if a.live:
        scenarios = [s for s in scenarios if not s.get("local_only")]
    if a.skip_slow:
        scenarios = [s for s in scenarios if not any(st.get("ms", 0) > 1000 for st in s["steps"])]
    missing = sorted({t for s in scenarios for t in texts(s) if t not in TABLE})
    if missing:
        print("RULE TEXTS WITHOUT A HAND-WRITTEN COMPILED RULE (local run will 422 on them):")
        for t in missing:
            print("  -", t)

    run_id = f"RUN{uuid.uuid4().hex[:6]}"
    if a.local:
        from app.main import create_app

        def client_for(sc):
            app = create_app(Stub(sc.get("stub_delay", 0)))
            return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=30)
    else:
        def client_for(sc):
            return httpx.AsyncClient(base_url=a.live.rstrip("/"), timeout=30)

    async def one(sc):
        async with client_for(sc) as c:
            return sc, *(await run_one(c, copy.deepcopy(sc), run_id))

    results = await asyncio.gather(*(one(s) for s in scenarios))
    bad, all_lat = 0, []
    print(f"\n{'ID':<6} {'RESULT':<6} {'max s':>6}  TITLE")
    for sc, fails, lat in results:
        all_lat += lat
        bad += bool(fails)
        print(f"{sc['id']:<6} {'FAIL' if fails else 'PASS':<6} {max(lat, default=0):>6.2f}  {sc['title']}")
        for f in fails:
            print(f"         - {f}")
    all_lat.sort()
    if all_lat:
        p = lambda q: all_lat[min(len(all_lat) - 1, int(q * len(all_lat)))]  # noqa: E731
        print(f"\nrequests {len(all_lat)}  p50 {p(.5):.2f}s  p95 {p(.95):.2f}s  max {all_lat[-1]:.2f}s")
    print(f"{len(results) - bad}/{len(results)} scenarios passed  (run id {run_id})")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
