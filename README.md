# Night Watch

A real-time fraud rule engine for the fictional Byte City Bank, built for the RUET CSE Fest 2K27 AI Hackathon (Mission 01).

The service receives the events of many simulated banking nights over HTTP. For each event it restores the order of the night, keeps every balance right, applies the fraud rules that are live at that moment, and returns the one correct answer. The rules arrive as spoken English and can be replaced mid-night.

**The main design choice:** an AI model does one job only, which is translating each English rule into an exact condition. Code checks that translation. Every decision after that is made by ordinary code, so the same night always gives the same answers.

## Contents

- [How each challenge is handled](#how-each-challenge-is-handled)
- [Architecture](#architecture)
- [Out of order, late and lost events](#out-of-order-late-and-lost-events)
- [Concurrency and isolation](#concurrency-and-isolation)
- [Duplicates](#duplicates)
- [From English to exact rules](#from-english-to-exact-rules)
- [Evaluating rules](#evaluating-rules)
- [The decision pipeline and the ledger](#the-decision-pipeline-and-the-ledger)
- [Validation](#validation)
- [When something fails](#when-something-fails)
- [Run it](#run-it)
- [Tests](#tests)
- [Deployment](#deployment)
- [Known limits](#known-limits)

## How each challenge is handled

| Challenge in the problem | What the service does |
|---|---|
| Events arrive out of order | Each night has a queue that processes events strictly by `seq` |
| Events never arrive | A missing `seq` is skipped 1.5 s after a later event arrived |
| A lost event turns up late | `409 STALE_SEQ`, and nothing changes |
| The same event arrives twice | The stored first answer is returned, even if the rules have changed since |
| 30 payments hit one account at once | One thread decides them one at a time, so the account can't be overdrawn |
| Several nights run together | Each `session_id` has its own queue, ledger, history and rules |
| Rules are spoken English | A model translates each rule once, and code checks the result |
| Rules change mid-night | The new ruleset takes over at its own `seq`. Later events wait for it |
| A new rule needs old history | Features are computed from the night's full history when a rule reads them |
| 8 seconds per request | Rules start compiling on arrival, in parallel, with a 6 s budget |

## Architecture

![System map: the grader posts events to validation, then a queue per night, then the decision pipeline. The queue also sends rule texts to a compiler that uses a cache and OpenAI.](docs/architecture.svg)

Every event follows the blue path, and the answer goes back on the same HTTP request. The rust-coloured path is used only when a ruleset arrives.

| File | Job |
|---|---|
| [`app/main.py`](app/main.py) | The two endpoints, and finding the right night |
| [`app/validation.py`](app/validation.py) | Checks every field and keeps only those listed for the event type |
| [`app/night.py`](app/night.py) | Ordering, gaps, duplicates, the ledger and the pipeline |
| [`app/rules.py`](app/rules.py) | Evaluates conditions and combines matched rules |
| [`app/facts.py`](app/facts.py) | The keyword table: how each fact and feature is computed |
| [`app/compiler.py`](app/compiler.py) | English to exact rule: prompt, model calls, checks and cache |

It is written in Python 3.12 with Starlette, Uvicorn and httpx.

### Why there is no database

All state lives in memory. A night is short, nothing carries over to the next one, and one process handles the load easily. A database would add delay to every decision and one more thing that can fail. The price is that a restart loses the nights in progress, and that the service must run as **exactly one process**.

## Out of order, late and lost events

Each night remembers the next `seq` it needs (`next_seq`):

1. An event whose turn has come is processed at once, followed by any later events already waiting.
2. An event that arrives early waits, with its HTTP request held open.
3. If a `seq` is missing, the night waits for `gap_timeout_ms` (1.5 s), counted from when the first later event arrived. Then it skips the gap and carries on.

![Timeline: seq 7 is lost. Seq 8 and 9 are held until 1.5 s, then answered. A late copy of seq 7 at 5.5 s gets 409 STALE_SEQ.](docs/ordering.svg)

Several gaps that open in the same wave expire together, so the waits don't add up towards the 8 s limit.

An invalid event (`400`) is not stored and doesn't use up its `seq`. A valid event with that number can still arrive.

## Concurrency and isolation

The usual danger is two requests reading the same balance before either has written it. Here that can't happen. All requests share one event loop, and processing an event never pauses halfway. From reading the balance to storing the answer, nothing else runs.

![Thirty payments of 100 Taka arrive in any order. The night queue decides them one by one in seq order: the first ten are approved and the other twenty are declined.](docs/concurrency.svg)

- **The result depends on `seq`, not on arrival.** In the example, seq 2 to 11 are always the ones approved.
- **Waiting blocks nobody.** Waiting for a gap or for the model is asynchronous, so other requests and nights keep moving.
- **Nights share nothing but compiled rules.** The shared cache maps a rule's text to its meaning. It holds no accounts, balances or history.

## Duplicates

Every accepted event is stored under its `seq` with its payload and its answer.

| What arrives | Answer |
|---|---|
| Same `seq`, same payload | The first answer, unchanged |
| The same, while the first copy is still being processed | Both requests wait for the one result |
| Same `seq`, different payload | `409 PAYLOAD_MISMATCH` |

`received_at` is left out of the comparison, because the organizers confirmed it may differ between copies. Payloads are compared as JSON text: in Python `True == 1`, so comparing objects directly would miss a real difference.

## From English to exact rules

> If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest.

becomes

```json
{
  "when": { "all": [
    { "fact": "f.failed_logins_45m", "op": "gte", "value": 2 },
    { "fact": "f.mins_since_sim_swap", "op": "lte", "value": 60 }
  ] },
  "then": { "decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": false },
  "stop": false
}
```

![Flow: a rule text is looked up in the cache. If it is new, Luna is asked at medium effort, and a low-effort call joins after 2.5 s. Code checks the answer. No answer by 6 s gives a 422.](docs/compiler.svg)

### Staying inside the time limit

- **Compiling starts on arrival,** even if the ruleset is still waiting for its turn.
- **Each rule is translated separately, in parallel.** Disabled rules are skipped.
- **A slow call gets help.** If there is no answer after 2.5 s, a second call with lower reasoning effort races it. We added this after seeing models take 10 to 30 s on particular texts.
- **Finished rules are cached by exact text.** A near match is never reused, since "5000" and "500" are different rules.

### Checking the model's answer

The wording is free, but the problem's rule language fixes much of it: numbers are written in digits, open values are quoted, and outcomes use set words. That makes a translation checkable.

| Check | What it catches |
|---|---|
| Strict JSON schema | Facts or operators that don't exist |
| Outcome words | Decision, reason, freeze and stop are read directly from the text. Where the wording is clear, this overrides the model |
| Numbers and quotes | A number or quoted string that was dropped, changed or invented |
| Time windows | A feature whose window isn't mentioned in the text |
| Value types | `"50000"` where a number is needed, unless the text names the type |
| "Counting this one" | Picking the wrong one of two features that differ only in whether the current event counts |

If a check raises a doubt, the model is asked again and told what looked wrong. A repeated identical answer is then accepted.

A rule may mention something the keyword table doesn't define, such as a risk score or an unlisted time window. The model marks it `undefined`, and it reads as missing. It is never swapped for the nearest fact.

Customer memos are never sent to the model, so text in a memo can't influence a rule.

## Evaluating rules

Rules run by `priority`, then by `id`. A matching stop rule ends the run.

When several rules match, **the strictest decision wins** (`DECLINE`, then `HOLD`, then `APPROVE`). `reason_codes` holds only the reasons of the rules that made that decision. The organizers confirmed both points.

Rules read three kinds of facts:

| Kind | Example | Computed from |
|---|---|---|
| Event fields | `event.amount` | The current event |
| 8 built-in facts | `account.balance`, `counterparty.is_new` | The current event, the ledger and the history |
| 49 features | `f.out_count_10m` | The night's history: counts, sums, maximums, latest values, minutes since |

- **Features are not running counters.** They are computed from the full history when a rule reads them. A rule added mid-night therefore sees everything that happened before it, including declined payments.
- **Missing is not zero.** A card feature on a transfer is `null`. A card with no earlier payments has a count of `0`.
- **A comparison with a missing value is false,** including `neq` and `not_in`. Only `is_missing` is true. A surrounding `not` then turns false into true, as the rule language intends.
- **Types are strict.** `true` is not `1`, and `"7000"` is not `7000`.
- **`facts` covers every enabled rule,** including those after a stop rule.

We add no fraud checks of our own. The task is to enforce the desk's rules exactly, even where they look mistaken.

## The decision pipeline and the ledger

![Seven steps: money in, frozen account, insufficient funds, live rules, hold capacity, freeze, apply and store.](docs/pipeline.svg)

| Outcome | Sender | Receiver, if `INTERNAL` |
|---|---|---|
| `APPROVE` | Debited | Credited at once |
| `HOLD` | Amount reserved, so the available balance drops | Nothing yet |
| `HOLD`, then verdict `LEGIT` | Reservation becomes final | Credited |
| `HOLD`, then verdict `FRAUD` | Amount returned | Nothing |
| `DECLINE` | No change | No change |

- **Hold capacity** is counted per Dhaka clock hour of the event. Only final holds use it, and it doesn't come back when a hold is resolved.
- **A `FRAUD` verdict on any transfer marks its payee,** even if that transfer was declined. Later transfers to that payee have `counterparty.confirmed_fraud = true`.
- **A verdict with nothing to act on** (already resolved, not a hold, lost, or still in the future) moves no money.

## Validation

Validation happens before an event joins the queue, so a bad event can't disturb a night.

| Status | Code | When |
|---|---|---|
| 400 | `MALFORMED_JSON` | Not valid JSON, or not an object |
| 400 | `MISSING_FIELD` | A required field is absent or `null` |
| 400 | `INVALID_FIELD` | Wrong type or impossible value. Also a `ts` that goes backwards, or a `received_at` earlier than `ts` |
| 400 | `UNKNOWN_TYPE` | The event type doesn't exist |
| 400 | `UNKNOWN_SESSION` | The night was never started |
| 400 | `UNKNOWN_ACCOUNT` | The account isn't in the night's configuration |
| 409 | `PAYLOAD_MISMATCH` | A known `seq` with a different payload |
| 409 | `STALE_SEQ` | A `seq` that was already skipped |
| 422 | `COMPILATION_FAILED` | A rule couldn't be translated in time |

Fields that a type doesn't list are dropped. A stray `amount` on a login, for example, never reaches a sum.

## When something fails

| Problem | Result |
|---|---|
| A rule can't be translated in time | The ruleset gets `422` and the previous rules stay live. At the start of a night, the default decision applies |
| OpenAI is down | Cached rules still work. New rulesets get `422` |
| A bug hits one event | That event gets an error and is logged. The night continues |
| The process restarts | Nights in progress are lost. New nights work normally |

## Run it

You need Python 3.12 and an OpenAI API key.

```bash
pip install -r requirements.txt
cp .env.example .env          # then add your OPENAI_API_KEY
uvicorn app.main:app --port 8000 --env-file .env
```

Or with Docker:

```bash
docker build -t nightwatch .
docker run -p 8000:8000 --env-file .env nightwatch
```

Check that it is up:

```bash
curl http://localhost:8000/health
# {"status": "ok"}
```

| Variable | Default | Meaning |
|---|---|---|
| `OPENAI_API_KEY` | none | Required to translate rules |
| `OPENAI_MODEL` | `gpt-6-luna` | Model that translates rules |
| `OPENAI_REASONING_EFFORT` | `medium` | Effort of the first call. The second call always uses `low` |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | Any endpoint with a compatible API |
| `COMPILE_BUDGET_S` | `6` | Seconds allowed for one rule, retries included |
| `COMPILE_HEDGE_S` | `2.5` | Seconds of silence before the second call |
| `GAP_GRACE_MS` | `0` | Extra wait for a missing event, on top of `gap_timeout_ms` |
| `PORT` | `8000` | Port inside the container |

## Tests

These need no API key. They use prepared rule translations.

```bash
python -m unittest discover tests          # unit and edge cases
python -m tests.run_scenarios --local      # Night 0 and 53 scenarios
```

These call the real model:

```bash
python tests/eval_rules.py 3                        # translation accuracy
python tests/replay.py http://localhost:8000        # Night 0 and a 30-payment rush
python tests/load.py http://localhost:8000 8        # eight nights at once
python -m tests.run_scenarios --live http://localhost:8000
```

Results on 10 December 2026:

| Test | Result |
|---|---|
| Unit and edge cases | 40 of 40 pass |
| Offline scenarios, Night 0 included | 54 of 54 pass |
| Translation accuracy, real model | 66 of 66 (22 rules, three runs) |
| Eight nights starting at once, real model | 1 of 192 rulesets timed out |

The two real-model results were measured locally, shortly before the compile budget was cut from 6.5 s to 6 s. Edge cases and judgement calls are listed in [EDGE_CASES.md](EDGE_CASES.md).

## Deployment

The service runs on Railway from the [Dockerfile](Dockerfile). Three settings matter:

- **Exactly one replica and one worker.** Two processes would each hold half of a night.
- **No sleeping.** A service that is put to sleep loses its nights.
- **No deploys while nights are running.** A deploy restarts the process.

## Known limits

- **Restarts lose the nights in progress,** because state is only in memory.
- **Very long rules may time out.** Translation time grows with the number of conditions. A rule with 18 conditions may not fit in 6 s.
- **New rules depend on OpenAI.** There is no second provider.
- **Memory is never released.** Finished nights stay in memory until the process restarts. That is fine for a two-day evaluation, but not for long-term use.
