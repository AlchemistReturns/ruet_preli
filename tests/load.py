"""Play several nights at once against a running service. Uses the real model.

Run: python tests/load.py http://127.0.0.1:8000 [nights]
"""
import asyncio
import pathlib
import random
import re
import sys
import time
import uuid

import httpx

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from tests.eval_rules import CASES  # noqa: E402
from tests.test_engine import ev, ruleset, start, transfer  # noqa: E402

RULES = 5


THRESHOLD = re.compile(r"\b\d+(?= or more| Taka| percent| days)")
VARIED = [text for text, _ in CASES if THRESHOLD.search(text)]


def rules(salt):
    """Five rules with new threshold numbers, so none is in the compiler's cache."""
    rng = random.Random(salt)
    return ruleset(*(
        (f"R-{i}", i, THRESHOLD.sub(lambda _: str(rng.randint(11, 99999)), text))
        for i, text in enumerate(rng.sample(VARIED, RULES))))


async def main(base, nights):
    run = uuid.uuid4().hex[:8]
    salt = int(run, 16) % 2 ** 29
    compile_times, rush_times, bad = [], [], []
    async with httpx.AsyncClient(base_url=base.rstrip("/"), timeout=20,
                                 limits=httpx.Limits(max_connections=None, max_keepalive_connections=None)) as client:
        # Open connections first, 30 at a time: hundreds of TLS handshakes at once from one machine
        # can outlast the 1.5 s gap timeout, which would test this client, not the service.
        for size in range(30, 31 * nights + 30, 30):
            await asyncio.gather(*(client.get("/health") for _ in range(size)))

        async def send(n, event):
            t = time.monotonic()
            r = await client.post("/decide", json={**event, "session_id": f"LOAD-{run}-{n}"})
            took = time.monotonic() - t
            if r.status_code != 200 or took > 8:
                bad.append(f"night {n} seq {event['seq']}: {r.status_code} {r.text[:80]} {took:.1f}s")
            return r.json(), took

        async def night(n):
            compile_times.append((await send(n, start(rules(salt + 2 * n), gap=1500, balance=10 ** 6)))[1])
            # The update and a rush of 30 land together in random order; seq 10 never comes.
            rush = [transfer(s, 100 + s) for s in range(3, 34) if s != 10]
            wave = [ev(2, "RULES_UPDATE", rules=rules(salt + 2 * n + 1)), *rush]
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
