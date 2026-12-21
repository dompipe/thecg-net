"""Mark a legacy $15 seller month as paid for one account's current month.

The $15 month pass now includes selling; add one with tools/add_pass.py.
PayPal payments do this automatically on return. Use this tool only for an old
seller fee payment that came in another way, or when PayPal is not set up:

    py -3 tools/mark_seller_paid.py --email user@example.com
    py -3 tools/mark_seller_paid.py --list
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from grader import profiles, sellers, usage  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Mark the legacy seller month paid for this month.")
    parser.add_argument("--email", help="the Google mail address of the account")
    parser.add_argument("--order-id", default="manual", help="a reference for the payment")
    parser.add_argument("--list", action="store_true", help="list profiles and seller status")
    args = parser.parse_args()

    if args.list:
        rows = profiles.list_profiles()
        if not rows:
            print("No profiles yet.")
            return 0
        for profile in rows:
            if usage.is_unlimited(profile):
                print("%s | owner (unlimited selling) | %s" % (
                    profile.get("email") or "(no email)", sellers.status_key(profile["key"])["month"]))
                continue
            status = sellers.status_key(profile["key"])
            print("%s | %s | %s" % (
                profile.get("email") or "(no email)",
                "paid" if status["paid"] else "not paid",
                status["month"]))
        return 0

    wanted = str(args.email or "").strip().lower()
    if not wanted:
        parser.error("give --email, or use --list")
    found = [p for p in profiles.list_profiles()
             if str(p.get("email") or "").strip().lower() == wanted]
    if not found:
        print("No profile with that email. The person must sign in once first.")
        return 1
    for profile in found:
        status = sellers.mark_paid_key(profile["key"], args.order_id)
        print("Seller month paid for %s in %s." % (profile.get("email"), status["month"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
