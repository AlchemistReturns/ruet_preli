"""Measure the deployed model's fact choice and compile latency without a local key.

Every enabled rule's built-in/feature facts are echoed in `facts` (PS 8.2), so one TRANSFER after a
SESSION_START reveals which keywords the server compiled each batch of texts to. Checks fact choice only,
not operators or values (run_scenarios covers those by effect).
Run FIRST after a redeploy: the server caches compiled texts forever, so only the first run is cold.

  python -m tests.probe_live URL [width] [--cold]
  width 5 = one ruleset per night (default), 15 = three nights at once.
  --cold appends random trailing spaces to every text so the server's text cache misses (fact choice unaffected).
"""
import asyncio
import random
import sys
import time
import uuid

import httpx

from app.facts import BUILTINS, FEATURES
from tests.eval_rules import CASES
from tests.test_engine import CUST

TS0, TS1 = "2026-12-10T22:00:00+06:00", "2026-12-10T22:01:00+06:00"


def names(cond):
    if "all" in cond or "any" in cond:
        return set().union(*(names(c) for c in cond.get("all", cond.get("any"))))
    if "not" in cond:
        return names(cond["not"])
    return {cond["fact"]} & (set(BUILTINS) | set(FEATURES))


async def night(client, batch, sid, pad=""):
    rules = [{"id": f"R{i}", "priority": i, "enabled": True, "text": t + pad} for i, (t, _) in enumerate(batch)]
    start = {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": TS0, "received_at": TS0, "config": {
        "night_start": TS0, "night_end": "2026-12-11T04:00:00+06:00", "hold_capacity_per_hour": 5,
        "gap_timeout_ms": 1500, "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10**12}],
        "rules": {"version": "P", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": rules}}}
    t = time.monotonic()
    r = await client.post("/decide", json=start)
    took = time.monotonic() - t
    tr = {"session_id": sid, "seq": 2, "type": "TRANSFER", "ts": TS1, "received_at": TS1, "customer": CUST,
          "account_id": "A-1", "amount": 1, "rail": "NPSB", "device_id": "D", "geo": "Dhaka",
          "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None}}
    got = set((await client.post("/decide", json=tr)).json().get("facts") or {})
    want = set().union(*(names(w["when"]) for _, w in batch))
    return r.status_code, took, want, got


async def main(url, width, cold=False):
    run = uuid.uuid4().hex[:6]
    pad = " " * random.randint(1, 400) if cold else ""
    batches = [CASES[i:i + 5] for i in range(0, len(CASES), 5)]
    times, bad, statuses = [], 0, []
    async with httpx.AsyncClient(base_url=url.rstrip("/"), timeout=30) as c:
        per = max(1, width // 5)
        for g in range(0, len(batches), per):
            group = batches[g:g + per]
            res = await asyncio.gather(*(night(c, b, f"PROBE-{run}-{g + i}", pad) for i, b in enumerate(group)))
            for b, (status, took, want, got) in zip(group, res):
                times.append(took)
                statuses.append(status)
                if want != got or status != 200:
                    bad += 1
                    print(f"\nBATCH {status} {took:.1f}s  missing {sorted(want - got)}  extra {sorted(got - want)}")
                    for t, _ in b:
                        print("   -", t[:140])
    times.sort()
    q = lambda f: times[min(len(times) - 1, int(f * len(times)))]  # noqa: E731
    print(f"\n{len(batches) - bad}/{len(batches)} batches with the right facts; "
          f"{statuses.count(200)} ACK, {statuses.count(422)} x 422; width {width}; "
          f"SESSION_START p50 {q(.5):.1f}s p95 {q(.95):.1f}s max {times[-1]:.1f}s")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    args = [a for a in sys.argv[1:] if a != "--cold"]
    asyncio.run(main(args[0], int(args[1]) if len(args) > 1 else 5, "--cold" in sys.argv))
