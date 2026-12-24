"""Add a 30-day month pass (grading and selling) to a signed-in account.

After a $10 payment for 30 days of grading and selling, run this on the server:

    py -3 tools/add_pass.py --email user@example.com

For the $1 one-week trial, use --trial. It adds 7 days and marks it as a paid $1 trial:

    py -3 tools/add_pass.py --trial --email user@example.com

Use --list to see the records and the days left.
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from grader import usage  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Add month pass days to an account.")
    parser.add_argument("--email", help="the Google mail address of the account")
    parser.add_argument("--days", type=float, default=None,
                        help="days to add (default: %d, or %d for a trial)"
                             % (usage.PASS_DAYS, usage.TRIAL_DAYS))
    parser.add_argument("--trial", action="store_true",
                        help="add the one-time $%d %d-day trial and mark it as a paid trial"
                             % (usage.TRIAL_PRICE_USD, usage.TRIAL_DAYS))
    parser.add_argument("--list", action="store_true", help="list the usage records")
    args = parser.parse_args()

    if args.list:
        rows = usage.list_accounts()
        if not rows:
            print("No usage records yet.")
            return 0
        for row in rows:
            pass_text = row["pass_until"][:10] if row.get("pass_days_left") else "-"
            trial_text = ""
            if row.get("trial_used"):
                trial_text = " | $%g trial paid" % (row.get("trial_paid") or usage.TRIAL_PRICE_USD)
            print("%s | %s | used %s cards | pass until %s (%s days left)%s" % (
                row["email"] or "(no email)", row["day"],
                row["cards_used"], pass_text, row.get("pass_days_left") or 0,
                trial_text))
        return 0

    if not args.email:
        parser.error("give --email, or use --list")
    if args.trial:
        changed = usage.credit_trial_by_email(args.email)
        if not changed:
            print("No trial was added. There is no account with that email, the trial "
                  "was already used, or the account has had a pass.")
            return 1
        print("Added the $%d %d-day trial to %s and marked it as a $%d paid trial."
              % (usage.TRIAL_PRICE_USD, usage.TRIAL_DAYS, args.email,
                 usage.TRIAL_PRICE_USD))
        return 0
    days = args.days if args.days is not None else float(usage.PASS_DAYS)
    if days <= 0:
        parser.error("--days must be more than zero")
    changed = usage.credit_pass_by_email(args.email, days)
    if not changed:
        print("No account with that email. The person must grade a card once first, "
              "or check the spelling.")
        return 1
    print("Added %g days of grading and selling to %s." % (days, args.email))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
