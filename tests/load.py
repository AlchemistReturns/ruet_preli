"""Play several nights at once against a running service. Uses the real model.

Run: python tests/load.py http://127.0.0.1:8000 [nights]
"""
import asyncio
import pathlib
import random
import sys
import time
import uuid

import httpx

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from tests.eval_rules import CASES  # noqa: E402
from tests.test_engine import ev, ruleset, start, transfer  # noqa: E402

RULES = 5


def rules(salt):
    """Five rules whose trailing spaces make each text new to the compiler's cache."""
    picked = random.Random(salt).sample(CASES, RULES)
    return ruleset(*((f"R-{i}", i, text + " " * salt) for i, (text, _) in enumerate(picked)))


async def main(base, nights):
    run = uuid.uuid4().hex[:8]
    compile_times, rush_times, bad = [], [], []
    async with httpx.AsyncClient(base_url=base.rstrip("/"), timeout=20,
                                 limits=httpx.Limits(max_connections=None)) as client:

        async def send(n, event):
            t = time.monotonic()
            r = await client.post("/decide", json={**event, "session_id": f"LOAD-{run}-{n}"})
            took = time.monotonic() - t
            if r.status_code != 200 or took > 8:
                bad.append(f"night {n} seq {event['seq']}: {r.status_code} {r.text[:80]} {took:.1f}s")
            return r.json(), took

        async def night(n):
            compile_times.append((await send(n, start(rules(2 * n + 1), gap=1500, balance=10 ** 6)))[1])
            # The update and a rush of 30 land together in random order; seq 10 never comes.
            rush = [transfer(s, 100 + s) for s in range(3, 34) if s != 10]
            wave = [ev(2, "RULES_UPDATE", rules=rules(2 * n + 2)), *rush]
            random.shuffle(wave)
            out = await asyncio.gather(*(send(n, e) for e in wave))
            for event, (body, took) in zip(wave, out):
                (compile_times if event["seq"] == 2 else rush_times).append(took)
                again, _ = await send(n, event)
                if again != body:
                    bad.append(f"night {n} seq {event['seq']}: duplicate differs")

        await asyncio.gather(*(night(n) for n in range(nights)))
    compile_times.sort()
    print(f"{nights} nights at once, {2 * nights} rulesets of {RULES} rules")
    print(f"rulesets: median {compile_times[len(compile_times) // 2]:.1f}s, slowest {compile_times[-1]:.1f}s")
    print(f"events held behind them: slowest {max(rush_times):.1f}s")
    print("\n".join(bad) or "ALL GOOD")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 6))
