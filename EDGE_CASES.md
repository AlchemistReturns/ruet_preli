# Edge cases: what failed and how it was fixed

Tests:
- `python -m unittest discover tests` covers the engine. It uses the stub compiler and needs no API key.
- `python -m tests.run_scenarios --local` runs the scenarios in-process.
- `python -m tests.run_scenarios --live URL` runs the same scenarios against a deployed service.

Spec cites: PS = Problem Statement, RL = Rule Language.

## Fixed

| # | Case | Spec | Was | Now | Fix (commit-ready) |
|---|------|------|-----|-----|--------------------|
| 1 | Model returns `"50000"` (string) for `gte`, a non-list for `in`/`contains_any`, or a numeric op on a string fact | RL 1.4: gt/gte/lt/lte take an integer and need a number fact; in/not_in take an array; contains_any takes an array of strings | Accepted; the leaf could never match | Doubted, so the compiler retries | compiler: `type_doubts()` checks value shapes per operator |
| 2 | Value type differs from the fact without the text naming it (`is_new eq "true"`) | RL 1.7 Types: a differing type is always named ("the number 1", "the string \"7000\"") | Accepted | Doubted unless the text says "the number" / "the string" / true / false / null. `is_new eq 1` with "the number 1" is still accepted | compiler: fact→type map `fact_type()` for event.*, built-ins and features |
| 3 | Duplicate where only `received_at` differs | PS 7.2: received_at has no order and nothing uses it | 409 PAYLOAD_MISMATCH | Same stored answer | night: payload identity is the cleaned event without received_at |
| 4 | Duplicate with an extra unlisted field | PS 7.2: unlisted fields are ignored | 409 PAYLOAD_MISMATCH | Same stored answer | same as 3 |
| 5 | `received_at` earlier than `ts` | PS 7.2: "never earlier than ts" | 200, processed | 400 INVALID_FIELD | validation: check in `validate()` |
| 6 | `ts` going backwards against the nearest accepted lower/higher seq (equal allowed) | PS 7.2: ts increasing with seq | 200, processed | 400 INVALID_FIELD; nothing stored, seq stays open | night: `Night.check_ts()` before storing |
| 7 | One rule's translation fails in every attempt | RL 1.8: a 422 fails the ACK, and after RULES_UPDATE it keeps the *old* rules | Whole ruleset 422 | Unchanged: whole ruleset 422, as RL 1.8 says. A per-rule fallback with an ACK was tried and removed | compiler: `Compiler.compile()` |
| 8 | Compile budget 7 s + network + wait > 8 s (live: 8.40 s on a 9-rule SESSION_START under load) | PS 5.1 / 12: 8 s per request including compile (RL 1.8) | 7 s default | 6 s default | compiler: `COMPILE_BUDGET_S` default 6 |
| 9 | Model drops `counterparty.is_new` for "equals the number 1" (live R07: fact not echoed) | RL 1.4: the rule is legit and never matches, but the fact is still read and echoed (PS 8.2) | Fact missing from `facts` | Prompt: a type mismatch never makes the fact undefined | compiler: PROMPT line |
| 10 | Twin features chosen against the text ("counting this one too" → non-inc feature, or the reverse) | RL 2: twins differ only in current-event inclusion; RL 1.7: the text says which | Accepted | Doubted, so the compiler retries | compiler: `inclusion_doubts()` |
| 11 | Unexpected exception in `/decide` | PS 5.1: a non-JSON body fails every check | Starlette plain-text 500 | Logged as "UNEXPECTED ERROR", JSON 400 INVALID_FIELD (nothing stored) | main: catch-all in `decide` |

Regression tests are in `tests/test_edge.py`, one per row, plus the scenarios in `tests/scenarios/extra.json`.

## Judgement calls

- **Equal `ts` for two seqs is accepted (fix 6, relaxed).** Fix 6 rejects only a ts that goes backwards: the nearest accepted lower seq has a *later* ts, or the nearest accepted higher seq has an *earlier* ts. PS 7.2 says "strictly increasing", but one second is the timestamp resolution. A false 400 on a valid event stalls its seq and cascades through the night, while rejecting equal ts gains at most one validation check. Regression test: `test_equal_ts_is_accepted_in_seq_order`.
- **The ts check uses accepted neighbours only.** Given-up and invalid seqs are ignored. A SESSION_START counts as a neighbour.
- **Rule combination (confirmed by the organizers, 10 Dec):** the strictest decision wins (DECLINE > HOLD > APPROVE), and `reason_codes` holds only the reasons of matched rules with that decision. They also confirmed that a duplicate may differ in `received_at`.
- **Untranslatable rule → 422 for the whole ruleset (row 7).** RL 1.8: "If you cannot compile a ruleset, answer 422". An ACK would claim that a ruleset compiled when part of it did not, even though it would probably score better.
- **Catch-all returns 400 INVALID_FIELD (fix 11).** Either way the answer is probably wrong. A JSON 400 at least stores nothing, and it is right when the crash came from a malformed field.
- **`GAP_GRACE_MS` (default 0, off).** It adds an optional extra wait for network jitter. Live bursts from our client reached the server up to 1.45 s apart, against a 1.5 s gap.
  - **For:** PS 6.2 says a late copy of a *dropped* event arrives at least 4 s after give-up, so a grace of up to ~2000 ms never processes a dropped event, and it fits the 8 s limit.
  - **Against:** PS 8.4 gives no timing for the valid re-send of a seq that got a 400. With a grace, a valid copy arriving 1.5–(1.5 + grace) s after the gap opened is processed, where a literal service answers STALE_SEQ.
  - Small but real either way. A deployment choice; 0 keeps the literal spec.

## Checked and passing (keep them green)

Rule traps:
- not over a missing fact → true; neq/not_in on a missing fact → false
- contains_any `""` and Bangla with mixed case
- empty in / all / any
- "the string \"7000\"" vs amount
- priority ties `B < a < b`
- disabled rule's facts not echoed; facts after a stop rule still echoed
- null for a missing fact; event.* and undefined never echoed

Features:
- windows: exactly W in, W + 1 s out
- twins `out_sum_30m`/`_inc` and `payers_60m`/`senders_to_cp_60m`
- `cust_amt_60m` skips a login with a stray amount
- `last_memo` → null with no fallback
- declined events count
- `mins_*` floor (5:59 → 5)
- `first_seen_days` across midnight; `txn.hour` 0
- a feature whose current-event key is missing → null

Ledger:
- capacity 0
- default HOLD uses capacity
- capacity per Dhaka hour across midnight
- INTERNAL approve/hold/LEGIT/FRAUD
- verdicts on non-HOLD / resolved / future / non-money events; repeated verdicts
- freeze; credit into a frozen account; FRAUD releases held money of a frozen account

Protocol:
- duplicate SESSION_START; duplicate while waiting in a gap; duplicate of a 422
- an invalid event keeps its seq open
- STALE_SEQ vs PAYLOAD_MISMATCH
- three gaps in one wave, answered in under 3 s
- RULES_UPDATE arriving after the event that waits for it, with a 6 s compile: under 7.5 s
- 5 nights × 30-request bursts with no overdraft

Validation: every error code, one problem each.
