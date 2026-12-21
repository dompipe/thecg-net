"""Print the Google sign-in link that this app builds, so you can try it.

The app makes this link itself at /login, from GOOGLE_CLIENT_ID and the site's own
address. This tool prints the same link, so a client id can be tried before the
whole server is set up:

    py -3 tools/google_link.py --client-id 1234-abc.apps.googleusercontent.com

With no --client-id, the value of GOOGLE_CLIENT_ID is used. The link only works
when the client id is real and the redirect address is registered on that client.
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from grader import googleauth  # noqa: E402


def link(client_id: str, redirect: str, state: str) -> str:
    """The Google address that asks a person to sign in to this app."""
    query = {
        "client_id": client_id,
        "redirect_uri": redirect,
        "response_type": "code",
        "scope": googleauth.SCOPE,
        "state": state,
        "access_type": "online",
        "prompt": "select_account",
    }
    return googleauth.AUTH_URL + "?" + urllib.parse.urlencode(query)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Print the Google sign-in link for this app.")
    ap.add_argument("--client-id", default=os.environ.get("GOOGLE_CLIENT_ID", ""),
                    help="the OAuth client id (default: GOOGLE_CLIENT_ID)")
    ap.add_argument("--redirect", default=os.environ.get("GOOGLE_REDIRECT_URI", "")
                    or googleauth.redirect_uri("https://thecg.net/"),
                    help="the redirect address registered on that client "
                         "(default: https://thecg.net/auth/google/callback)")
    ap.add_argument("--state", default="", help="the state word (default: a new random one)")
    args = ap.parse_args(argv)

    client_id = args.client_id.strip()
    if not client_id:
        print("No client id. Set GOOGLE_CLIENT_ID, or pass --client-id.", file=sys.stderr)
        return 2

    print("Open this link in a browser:")
    print(link(client_id, args.redirect, args.state or secrets.token_urlsafe(6)))
    print()
    print("It works only when:")
    print("  the client id is real,")
    print("  the client is a Web application, and")
    print("  this exact address is on its Authorised redirect URIs: %s" % args.redirect)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
