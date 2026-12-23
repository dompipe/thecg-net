"""Email the owners when a member asks for a change to a verified check.

The mail goes out to every address in ``OWNER_EMAILS`` when
``RESEND_API_KEY`` is set in the server env. It carries the member's account
name and note, never license pictures or addresses. A mail failure never
stops the change request: the owner still sees the request on /id-checks.
"""

from __future__ import annotations

import json
import os
import urllib.request

OWNER_EMAILS = ("baboonxiv@gmail.com", "inland14@live.com")
RESEND_URL = "https://api.resend.com/emails"
DEFAULT_FROM = "CG Store <onboarding@resend.dev>"
NOTE_MAX = 400


def configured() -> bool:
    """True when a mail key is set on this server."""
    return bool(os.environ.get("RESEND_API_KEY", "").strip())


def _text(member: str, note: str, when: str) -> str:
    lines = [
        "%s asked for a change to a verified license check." % member,
        "",
        "Note: %s" % note,
    ]
    if when:
        lines.append("")
        lines.append("Asked: %s UTC" % when)
    lines.extend([
        "",
        "Open /id-checks to allow or deny the change.",
    ])
    return "\n".join(lines)


def send_change_request(member, note, when="", timeout=15) -> bool:
    """Send one short mail to the owner. True when the mail service took it."""
    key = os.environ.get("RESEND_API_KEY", "").strip()
    if not key:
        return False
    sender = os.environ.get("RESEND_FROM", "").strip() or DEFAULT_FROM
    member = " ".join(str(member or "").split())[:80] or "A member"
    note = " ".join(str(note or "").split())[:NOTE_MAX]
    body = {
        "from": sender,
        "to": list(OWNER_EMAILS),
        "subject": "License check change request: %s" % member,
        "text": _text(member, note, str(when or "").strip()),
    }
    request = urllib.request.Request(
        RESEND_URL,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return 200 <= int(response.status) < 300
    except Exception:
        return False
