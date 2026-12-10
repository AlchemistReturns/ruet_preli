"""Replay Night 0 and a reversed rush against a running service.

Run: python tests/replay.py http://127.0.0.1:8000
"""
import asyncio
import copy
import json
import pathlib
import sys
import time
import uuid

import httpx

ROOT = pathlib.Path(__file__).parent.parent
NIGHT0 = json.loads((ROOT / "problem_set/Night_Watch_Night_0.json").read_text("utf-8"))


async def main(base):
    sid = f"TEST-{uuid.uuid4().hex[:8]}"
    bad = 0
    async with httpx.AsyncClient(base_url=base.rstrip("/"), timeout=20) as client:
        print("health", (await client.get("/health")).json())

        async def send(event, session):
            t = time.monotonic()
            r = await client.post("/decide", json={**event, "session_id": session})
            return r.status_code, r.json(), time.monotonic() - t

        by_seq = {d["event"]["seq"]: d for d in NIGHT0["deliveries"]}
        for group in ([1], [2], [4, 3], [5], [6], [7], [6]):  # the last one is a duplicate
            tasks = []
            for seq in group:
                tasks.append(asyncio.create_task(send(by_seq[seq]["event"], sid)))
                await asyncio.sleep(0.05)
            for seq, (status, body, took) in zip(group, await asyncio.gather(*tasks)):
                want = by_seq[seq]
                wrong = {k: body.get(k) for k, v in want["body"].items()
                         if k != "explanation" and body.get(k) != v}
                good = status == want["status"] and not wrong
                bad += not good
                print(f"seq {seq}: {status} {took:.2f}s {'ok' if good else f'WRONG {wrong or body}'}")

        # 30 payments for one account at once, in reverse, no rules: only 10 fit the balance.
        rush = sid + "-rush"
        first = copy.deepcopy(by_seq[1]["event"])
        first["config"]["rules"]["rules"] = []
        first["config"]["accounts"][0]["balance"] = 1000
        await send(first, rush)
        pay = by_seq[6]["event"]
        t = time.monotonic()
        out = await asyncio.gather(*(
            send({**pay, "seq": s, "amount": 100, "ts": f"2026-12-10T23:{s:02d}:00+06:00"}, rush)
            for s in range(31, 1, -1)))
        approved = [body.get("decision") for _, body, _ in reversed(out)]
        good = approved == ["APPROVE"] * 10 + ["DECLINE"] * 20
        bad += not good
        print(f"rush: {time.monotonic() - t:.2f}s {'ok' if good else f'WRONG {approved}'}")
    print("ALL GOOD" if not bad else f"{bad} WRONG")
    return bad


if __name__ == "__main__":
    sys.exit(bool(asyncio.run(main(sys.argv[1]))))
