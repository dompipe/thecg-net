"""Google OAuth code flow using only the standard library."""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "openid email profile"
CALLBACK_PATH = "/auth/google/callback"
TIMEOUT = 20  # seconds per Google request


class GoogleError(Exception):
    """Sign-in did not finish, with a message the page can show."""


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def client_id() -> str:
    return _env("GOOGLE_CLIENT_ID")


def client_secret() -> str:
    return _env("GOOGLE_CLIENT_SECRET")


def configured() -> bool:
    return bool(client_id() and client_secret())


def redirect_uri(base: str = "") -> str:
    """The callback address registered with Google."""
    told = _env("GOOGLE_REDIRECT_URI")
    if told:
        return told
    return str(base or "").rstrip("/") + CALLBACK_PATH


def login_url(base: str, state: str) -> str:
    """The Google sign-in address."""
    if not configured():
        raise GoogleError("Google sign-in is not open yet.")
    query = {
        "client_id": client_id(),
        "redirect_uri": redirect_uri(base),
        "response_type": "code",
        "scope": SCOPE,
        "state": state,
        "access_type": "online",
        "prompt": "select_account",
    }
    return AUTH_URL + "?" + urllib.parse.urlencode(query)


def _read_json(request) -> dict:
    with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
        return json.loads(answer.read().decode("utf-8"))


def _post(form: dict) -> dict:
    body = urllib.parse.urlencode(form).encode("utf-8")
    request = urllib.request.Request(
        TOKEN_URL,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
    )
    try:
        return _read_json(request)
    except urllib.error.HTTPError as exc:
        raise GoogleError("Google refused the sign-in code. Try again.") from exc
    except (urllib.error.URLError, ValueError, OSError) as exc:
        raise GoogleError("Google could not be reached. Try again.") from exc


def _decode_claims(token: str) -> dict:
    parts = str(token or "").split(".")
    if len(parts) < 2:
        return {}
    body = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(body.encode("ascii")).decode("utf-8"))
    except (ValueError, OSError):
        return {}


def _checked_claims(answer: dict) -> dict:
    claims = _decode_claims(answer.get("id_token"))
    audience = claims.get("aud")
    if audience and client_id() and str(audience) != client_id():
        raise GoogleError("the answer is for another app, so it is not used")
    if not str(claims.get("sub") or ""):
        raise GoogleError("Google did not say which account signed in")
    if claims.get("email") and not claims.get("email_verified", True):
        raise GoogleError("this Google account has no confirmed mail address")
    return claims


def profile_of(answer: dict) -> dict:
    """The person from Google's answer: id, mail, name and picture."""
    claims = _checked_claims(answer)
    return {
        "id": str(claims.get("sub") or ""),
        "email": str(claims.get("email") or ""),
        "name": str(claims.get("name") or claims.get("email") or ""),
        "picture": str(claims.get("picture") or ""),
    }


def _token_form(code: str, base: str) -> dict:
    return {
        "code": code,
        "client_id": client_id(),
        "client_secret": client_secret(),
        "redirect_uri": redirect_uri(base),
        "grant_type": "authorization_code",
    }


def read_code(code: str, base: str = "") -> dict:
    """Exchange the code Google returned for the person's profile."""
    if not configured():
        raise GoogleError("Google sign-in is not open yet.")
    if not code:
        raise GoogleError("Google sent no sign-in code")
    answer = _post(_token_form(code, base))
    if answer.get("error"):
        raise GoogleError("Google refused the sign-in: %s" % answer.get("error"))
    return profile_of(answer)
