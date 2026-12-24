"""Add a 30-day month pass (grading and selling) to a signed-in account.

After a $10 payment for 30 days of grading and selling, run this on the server:

    py -3 tools/add_pass.py --email user@example.com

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
    parser.add_argument("--days", type=float, default=float(usage.PASS_DAYS),
                        help="days to add (default: %d)" % usage.PASS_DAYS)
    parser.add_argument("--list", action="store_true", help="list the usage records")
    args = parser.parse_args()

    if args.list:
        rows = usage.list_accounts()
        if not rows:
            print("No usage records yet.")
            return 0
        for row in rows:
            pass_text = row["pass_until"][:10] if row.get("pass_days_left") else "-"
            print("%s | %s | used %s cards | pass until %s (%s days left)" % (
                row["email"] or "(no email)", row["day"],
                row["cards_used"], pass_text, row.get("pass_days_left") or 0))
        return 0

    if not args.email:
        parser.error("give --email, or use --list")
    if args.days <= 0:
        parser.error("--days must be more than zero")
    changed = usage.credit_pass_by_email(args.email, args.days)
    if not changed:
        print("No account with that email. The person must grade a card once first, "
              "or check the spelling.")
        return 1
    print("Added %g days of grading and selling to %s." % (args.days, args.email))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
