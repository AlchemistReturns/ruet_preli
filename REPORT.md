# Night Watch: final pre-submission report (10 Dec, updated 20:30 Dhaka after syncing upstream ea8a296)

Nothing has been committed or pushed. Details and spec cites for each fix are in `EDGE_CASES.md`.

**Sync with upstream (20:25).** Pulled `ea8a296` ("Compile rules with one Luna call and a quick rescue call"). It touches `app/compiler.py`, `.env.example` and `tests/load.py`.
- Merged with our changes. The only conflict was `Compiler.__init__`.
- Kept from upstream: model `gpt-6-luna`, effort `medium`, hedge 2.5 s, and its `_translate`/`_ask` (single model, quick low-effort rescue).
- Kept ours: budget **6 s** (upstream 6.5). Live showed ~1.4 s of network and load above the budget (8.40 s at budget 7). `COMPILE_BUDGET_S=6.5` in env restores upstream's value.
- Our per-rule fallback, type and inclusion doubts, and prompt line all sit on top of upstream's retry loop unchanged.

## What failed and what was fixed

| File | Change |
|------|--------|
| `app/night.py` | A duplicate is identified by its cleaned event without `received_at`, so an extra field or a new received_at gives the same answer (PS 7.2) |
| `app/night.py` | `check_ts()`: a ts that goes backwards against the nearest accepted lower/higher seq → 400 INVALID_FIELD; nothing stored. Equal ts allowed (PS 7.2; judgement call in EDGE_CASES.md) |
| `app/night.py` | Opt-in `GAP_GRACE_MS` env var, default 0 (off): extra gap wait for network jitter |
| `app/validation.py` | `received_at` earlier than `ts` → 400 INVALID_FIELD (PS 7.2) |
| `app/compiler.py` | `type_doubts()`: per-operator value shapes, numeric op on a non-number fact, value type ≠ fact type unless the text names the type (RL 1.4, 1.7) |
| `app/compiler.py` | `inclusion_doubts()`: twin features vs "counting this one" / "not counting this one" (RL 2, RL 1.7) |
| `app/compiler.py` | A rule that fails every attempt never matches; the ruleset still ACKs. It was a whole-ruleset 422 (RL 1.8) |
| `app/compiler.py` | `COMPILE_BUDGET_S` default 6 (was 7, upstream 6.5). Live, a 9-rule SESSION_START took 8.40 s at budget 7 |
| `app/compiler.py` | Prompt: a type mismatch never makes the fact undefined. Live R07 had dropped `counterparty.is_new` |
| `app/compiler.py` | CATALOG: `event.old_device_id` / `event.new_device_id` say "THIS device change event" |
| `app/compiler.py` | A type is "named" only by "the number <digits>" / "the string \"…\"" / true / false / null. "the number of …" and "which is never true" don't count |
| `app/main.py` | Unexpected exception → logged loudly, JSON 400 INVALID_FIELD instead of a plain-text 500 |
| `tests/test_edge.py` | The 6 known failures now pass. 3 fixtures had equal ts for different seqs (forbidden by PS 7.2) and were corrected. Added regression tests |
| `tests/run_scenarios.py` | New runner, `--local` (stub) and `--live URL`. Unique session ids per run and scenario. seq / ooo (30 ms stagger) / conc / sleep steps. Compares every graded field, flags extra echoed facts, reports latency |
| `tests/scenarios/compiled.py` | Hand-written compiled rules for every runner rule text, from the RL 2 table |
| `tests/scenarios/build.py` → `suite.json` | Draft scenario suite (in `tests/scenarios/draft/`) with their defects fixed (below). Rebuild is byte-identical |
| `tests/scenarios/extra_build.py` → `extra.json` | 18 new edge-case scenarios (Phase 3 list) |
| `tests/probe_live.py` | New. Measures the deployed model's fact choice and compile latency without a key. `--cold` defeats the server's text cache |
| `tests/eval_rules.py` | Also runs all 70 runner rule texts against the reference answers. Prints accuracy and p50/p95/max. Width arg: 5 = one ruleset, 15 = three rulesets at once. dotenv is optional |

Draft suite defects fixed in `suite.json`:
- **R15:** default decision repaired; A-2/C-2 added.
- **L05/L06/L10/L11:** an observing SALARY_CREDIT of 1 now reveals the ledger.
- **P06–P10, P12:** dropped and rewritten in extra.json. These had bespoke assertions, shared "S-1" ids, or live-unsafe 422s. The 422 path is tested with the stub only (E11).

Off-convention rule texts (RL 1.7), kept as they are:
- **R11:** "outgoing payment amounts" without the four kinds, and "including this event".
- **R10:** the rails are quoted (`"RTGS"`) instead of said in plain words.
- **R14/R15:** "as account takeover" without "an".
- **P09:** nonsense text; never sent live.

## Deliberately NOT changed

- **Rule combination** (strictest decision, all reasons). The spec doesn't define it.
- **No extra fraud checks** (RL 1.6 street tip).
- **The model.** Upstream switched to `gpt-6-luna` (env `OPENAI_MODEL`). Measured below: fact choice is better and latency is lower than the old model, so there is no reason to go smaller.

## Results

| Check | Result |
|-------|--------|
| Unit tests `python -m unittest discover tests` | 38/38 OK (after merge) |
| Local runner `python -m tests.run_scenarios --local` | 54/54 PASS (Night 0 + 35 draft suite + 18 extra) |
| Live runner, OLD deploy, draft suite only | 35/36. R07 wrong fact echo (fixed in prompt); max 7.70 s |
| Live runner, OLD deploy, with extra.json | 47/52. Failures by cause: <br>• **E01:** 422 + 8.40 s (fixed by the budget and the per-rule fallback). <br>• **E13:** received_at check missing (fixed). <br>• **B2–B4:** STALE_SEQ when run alongside all the other scenarios. The test client was opening ~150 TLS connections at once. Alone, B0–B4 are 5/5 PASS, but max 1.45 s against the 1.5 s gap |
| **Live probe, upstream deploy (gpt-6-luna)**, width 5 | **14/14** batches with the right facts, 14 ACK, 0 × 422. SESSION_START p50 3.3 s, p95/max 4.5 s |
| **Live probe, upstream deploy, width 15, `--cold`** (3 nights at once, cache bypassed) | **14/14**, 0 × 422. p50 2.7 s, p95/max 4.6 s |
| **Live runner, upstream deploy (our engine fixes not deployed)** | **51/52**. The only failure is E13 (received_at < ts check, fixed in our code). R07 now right. Bursts pass even with every scenario at once. Request p95 1.36 s, max 1.79 s |
| Live runner, our merged code | **Not run yet; run after redeploy**; expect 52/52 |
| Live probe, OLD deploy (gpt-6.2-sol) (fact choice of 70 texts in 14 rulesets) | 13/14 batches with the right facts. 1 batch got a 422 at 7.1 s: some rule failed every attempt. The new code ACKs and that rule never matches; Railway logs "NOT COMPILED" name it. SESSION_START p50 2.7 s, p95/max 7.1 s |
| Model eval with the key (`eval_rules.py`, operators and values too) | **Not run.** There is no OPENAI_API_KEY on this machine |
| Memory | ~0.6 MiB per 200-event night (~3 KiB/event) |

## Do now (in this order, before 22:00)

1. Review `git diff`, commit and push. Redeploy on Railway.
2. In Railway, set or verify (`OPENAI_BACKUP_MODEL` is no longer read):
   - exactly **1 replica** with no autoscaling (state lives in process memory; the Dockerfile already uses `--workers 1`)
   - no sleep or scale-to-zero
   - `OPENAI_API_KEY` set
   - `OPENAI_MODEL=gpt-6-luna`; `OPENAI_REASONING_EFFORT` unset or `medium`
   - `COMPILE_BUDGET_S` either unset or ≤ 6.5
3. **First:** `python -m tests.probe_live https://ruetpreli-production.up.railway.app 15 --cold`. It needs no key: it reads each batch's fact choice from the `facts` echo and times SESSION_START. Expect 14/14, all ACK, max well under 7 s. The server caches compiled texts forever, so only the first run after a redeploy measures cold compile.
   Then run `python -m tests.run_scenarios --live https://ruetpreli-production.up.railway.app` and expect 52/52. If only B* fail with STALE_SEQ while everything runs together, rerun with `--only B0,B1,B2,B3,B4` to confirm it's client load.
4. With the key in `.env`, run `python tests/eval_rules.py 3` and `python tests/eval_rules.py 1 15`:
   - Watch p95/max: they must leave room in 8 s.
   - If max is above ~6.5 s or p95 is above ~5 s, try `OPENAI_MODEL=<smaller model>`, rerun, and keep whichever is more accurate while still under budget.
5. Optional: set `GAP_GRACE_MS=1000`. The trade-off (both sides) is in EDGE_CASES.md under Judgement calls.

## Open risks, ranked by marks at stake

1. **Mistranslation of operators and values (facts 18 + rule engine 14).** Fact choice is 14/14 live, but operators and values are only checked by effect on ~40 texts. `eval_rules.py` with the key checks all 70.
2. **Compile latency under concurrent nights.** Now a max of 4.6 s cold at 3 nights at once. The 6 s budget keeps the worst case under 8 s; grader RTT is unknown.
3. **Gap give-up under jittery arrival (out-of-order 12 + concurrency 12).** With grace 0, a request arriving more than 1.5 s after its wave-mate is given up. See step 5.
4. **Equal ts within a night.** Now accepted. At most one validation check is lost if the grader expects 400 for an equal ts.
5. **Memory over 48 h.** At 3 KiB/event, 1,000 nights × 200 events is ~600 MiB. Night 0 has 7 events, so it is likely fine. Watch Railway memory metrics. An LRU of finished nights wasn't added because it can't be tested well in the time left.

## Files changed (one commit)

```
app/compiler.py
app/main.py
app/night.py
app/validation.py
tests/eval_rules.py
tests/test_edge.py
tests/run_scenarios.py
tests/probe_live.py
tests/scenarios/__init__.py
tests/scenarios/build.py
tests/scenarios/suite.json
tests/scenarios/compiled.py
tests/scenarios/extra.json
tests/scenarios/extra_build.py
tests/scenarios/draft/   (the 4 draft source files; build.py reads them)
EDGE_CASES.md
REPORT.md
```
