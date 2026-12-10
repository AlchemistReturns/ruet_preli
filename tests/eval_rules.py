"""Measure rule translation with the real model. Needs OPENAI_API_KEY (environment or .env).

Run: python tests/eval_rules.py [repeats] [width]
  width 5  = one ruleset at a time (default); width 15 = three rulesets at once (concurrent nights).
Every repeat uses a fresh Compiler, so the cache is cold. Also runs every rule text of the scenario runner
(Night 0, fixed draft suite, extra.json) against the hand-written answers in tests/scenarios/compiled.py.
"""
import asyncio
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass

from app.compiler import Compiler, meaning  # noqa: E402
from tests.scenarios.compiled import TABLE  # noqa: E402
from tests.test_engine import lf, night0_rules, rule  # noqa: E402

OUT4 = "outgoing payments (transfers, MFS cash-outs, card payments or bill payments)"
U = "undefined"

CASES = list(night0_rules()) + [
    # Windows and "current event counts" twins
    (f"Hold it for the analysts as mule activity when the total amount of the {OUT4} from the same account in "
     "the 30 minutes before this one, with this one included, is more than 90000 Taka, and keep checking the rest.",
     rule(lf("f.out_sum_30m_inc", "gt", 90000))),
    (f"When the total amount of earlier {OUT4} from the same account in the 30 minutes before this one, not "
     "counting this one, is at least 90000 Taka, hold it as mule activity and don't check any further rules.",
     rule(lf("f.out_sum_30m", "gte", 90000), stop=True)),
    ("If 3 or more different accounts have sent transfers to this same payee account in the 60 minutes before this "
     "one, not counting this transfer, decline it as mule activity and keep checking the rest.",
     rule(lf("f.payers_60m", "gte", 3), "DECLINE")),
    ("If 3 or more different accounts, counting the one sending now, have sent transfers to this same payee account "
     "in the 60 minutes up to and including this one, decline it as mule activity and keep checking the rest.",
     rule(lf("f.senders_to_cp_60m", "gte", 3), "DECLINE")),
    (f"If this account made 4 or more {OUT4} in the 60 minutes before this one, hold it as mule activity, and keep "
     "checking the rest.", rule(lf("f.out_cnt_60m", "gte", 4))),
    # Not in the table
    (f"If the account has sent 2 or more {OUT4} in the 40 minutes before this one, decline it as mule activity, and "
     "keep checking the rest.", rule(lf(U, "gte", 2), "DECLINE")),
    ("Decline it as an account takeover if either the customer's risk score is more than 80 or the customer's last "
     "password reset was 30 minutes ago or less, and don't check any further rules.",
     rule({"any": [lf(U, "gt", 80), lf("f.mins_since_reset", "lte", 30)]}, "DECLINE", "ACCOUNT_TAKEOVER", stop=True)),
    # Negation, missing, lists, types
    ("Hold it for the analysts as card testing when it is not the case that both the merchant's country is one of "
     "these: \"BD\" and the card was used at a point of sale. Keep checking the rest.",
     rule({"not": {"all": [lf("event.merchant.country", "in", ["BD"]), lf("event.entry_mode", "eq", "POS")]}},
          "HOLD", "CARD_TESTING")),
    ("If the merchant's country is none of these: \"BD\", and the merchant's category is not equal to \"GROCERY\", "
     "decline it as card testing, and don't check any further rules.",
     rule({"all": [lf("event.merchant.country", "not_in", ["BD"]), lf("event.merchant.category", "neq", "GROCERY")]},
          "DECLINE", "CARD_TESTING", stop=True)),
    ("If the memo contains any of these, ignoring case: \"বিকাশ\", \"Lottery \", \"prize\", and the minutes since "
     "this customer last added this payee as a beneficiary is missing or null, hold it as a social engineering scam "
     "and keep checking the rest.",
     rule({"all": [lf("event.memo", "contains_any", ["বিকাশ", "Lottery ", "prize"]),
                   lf("counterparty.mins_since_beneficiary_add", "is_missing")]},
          "HOLD", "SOCIAL_ENGINEERING_SCAM")),
    ("If whether the payee is new to this customer equals the number 1, approve it with no fraud reason and don't "
     "check any further rules.", rule(lf("counterparty.is_new", "eq", 1), "APPROVE", "NONE", stop=True)),
    ("If the amount is equal to the string \"7000\", hold it as mule activity and keep checking the rest.",
     rule(lf("event.amount", "eq", "7000"))),
    ("If the rail is one of an empty list of values, which is never true, decline it as mule activity and freeze the "
     "account, and keep checking the rest.", rule(lf("event.rail", "in", []), "DECLINE", freeze=True)),
    ("When all of an empty list of conditions are met, which is always true, approve it with no fraud reason and keep "
     "checking the rest.", rule({"all": []}, "APPROVE", "NONE")),
    # Nesting and plain-word enums
    ("Any one of these is enough to decline it as a social engineering scam: the customer is aged 60 or more and the "
     "amount is at least 300 percent of their average monthly outgoing amount, taken together; or the analysts have "
     "confirmed this payee as a fraudster. Either way, freeze the account and don't check any further rules.",
     rule({"any": [{"all": [lf("event.customer.age_band", "eq", "60+"),
                            lf("txn.amount_pct_of_monthly_avg", "gte", 300)]},
                   lf("counterparty.confirmed_fraud", "eq", True)]},
          "DECLINE", "SOCIAL_ENGINEERING_SCAM", True, True)),
    ("Three things must all hold true: the customer was last active more than 365 days before tonight, the account "
     "made its transfer by RTGS, and the place it was made from is not the customer's usual city or district, that "
     "is, whether it is home is false. Then decline it as a dormant reactivation and keep checking the rest.",
     rule({"all": [lf("event.customer.last_active_days", "gt", 365), lf("event.rail", "eq", "RTGS"),
                   lf("txn.geo_is_home", "eq", False)]}, "DECLINE", "DORMANT_REACTIVATION")),
    ("If this card made 3 or more earlier payments of no more than 100 Taka each in the 10 minutes before this one "
     "and the amount is more than 5000 Taka, decline it as card testing, freeze the account and don't check any "
     "further rules.",
     rule({"all": [lf("f.small_card_10m", "gte", 3), lf("event.amount", "gt", 5000)]},
          "DECLINE", "CARD_TESTING", True, True)),
    ("If the same device was used for 2 or more earlier transfers or MFS cash-outs of at least 10000 Taka each in the "
     "60 minutes before this one, hold it as mule activity and keep checking the rest.",
     rule(lf("f.dev_big_60m", "gte", 2))),
    ("If the hour on the clock in Dhaka is less than 5, and it is an MFS cash-out, hold it as an account takeover and "
     "keep checking the rest.",
     rule({"all": [lf("txn.hour", "lt", 5), lf("event.type", "eq", "MFS_CASHOUT")]}, "HOLD", "ACCOUNT_TAKEOVER")),
]


_seen = {t for t, _ in CASES}
CASES += [(t, r) for t, r in TABLE.items() if r is not None and t not in _seen]


async def main(repeats, width=5):
    right = total = 0
    slowest = 0.0
    times = []
    for _ in range(repeats):
        compiler = Compiler()

        async def one(text, want):
            t = time.monotonic()
            try:
                got = meaning(await compiler.rule(text))
            except Exception as e:
                got = f"FAILED {e}"
            return text, meaning(want), got, time.monotonic() - t

        for i in range(0, len(CASES), width):
            for text, want, got, took in await asyncio.gather(*(one(*c) for c in CASES[i:i + width])):
                total += 1
                slowest = max(slowest, took)
                times.append(took)
                if got == want:
                    right += 1
                else:
                    print(f"\nWRONG ({took:.1f}s): {text}\n  want {want}\n  got  {got}")
    times.sort()
    q = lambda f: times[min(len(times) - 1, int(f * len(times)))]  # noqa: E731
    print(f"\n{right}/{total} right ({100 * right / max(total, 1):.0f}%), width {width}, "
          f"p50 {q(.5):.1f}s p95 {q(.95):.1f}s max {slowest:.1f}s")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    a = sys.argv[1:]
    asyncio.run(main(int(a[0]) if a else 1, int(a[1]) if len(a) > 1 else 5))
