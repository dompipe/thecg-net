"""Email the owners when a member asks for a change to a verified check.

The mail goes out to every address in ``OWNER_EMAILS``. It is sent through the
local SMTP server (Postfix on 127.0.0.1:587, login ``verify``) when
``CARDER_SMTP_USER`` and ``CARDER_SMTP_PASSWORD`` are set in the server env, or
through Resend when ``RESEND_API_KEY`` is set. The sender address is at
thecg.net (the local SMTP server accepts only that domain). The mail carries
the member's account name and note, never license pictures or addresses. A
mail failure never stops the change request: the owner still sees the request
on /id-checks.
"""

from __future__ import annotations

import email.utils
import json
import os
import smtplib
import urllib.request
from email.message import EmailMessage

OWNER_EMAILS = ("baboonxiv@gmail.com", "inland14@live.com")
RESEND_URL = "https://api.resend.com/emails"
DEFAULT_FROM = "CG Store <onboarding@resend.dev>"
SMTP_FROM = "CG Store <verify@thecg.net>"
SENDER_DOMAIN = "thecg.net"
NOTE_MAX = 400


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def smtp_configured() -> bool:
    """True when the local SMTP login is set on this server."""
    return bool(_env("CARDER_SMTP_USER") and _env("CARDER_SMTP_PASSWORD"))


def resend_configured() -> bool:
    """True when a Resend mail key is set on this server."""
    return bool(_env("RESEND_API_KEY"))


def configured() -> bool:
    """True when this server can send mail (local SMTP or Resend)."""
    return smtp_configured() or resend_configured()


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


def _send_smtp(subject: str, text: str, timeout: int = 15) -> bool:
    """Send one mail through the local SMTP server with the verify login."""
    host = _env("CARDER_SMTP_HOST") or "127.0.0.1"
    try:
        port = int(_env("CARDER_SMTP_PORT") or "587")
    except ValueError:
        port = 587
    user = _env("CARDER_SMTP_USER")
    password = _env("CARDER_SMTP_PASSWORD")
    sender = _env("CARDER_SMTP_FROM") or _env("SMTP_FROM") or SMTP_FROM
    from_addr = email.utils.parseaddr(sender)[1]
    # Only mail from thecg.net may go out through the local SMTP server.
    if from_addr.rsplit("@", 1)[-1].lower() != SENDER_DOMAIN:
        sender = SMTP_FROM
        from_addr = email.utils.parseaddr(sender)[1]
    message = EmailMessage()
    message["From"] = sender
    message["To"] = ", ".join(OWNER_EMAILS)
    message["Subject"] = subject
    message.set_content(text)
    try:
        with smtplib.SMTP(host, port, timeout=timeout) as client:
            client.ehlo()
            if client.has_extn("starttls"):
                try:
                    client.starttls()
                    client.ehlo()
                except Exception:
                    pass
            client.login(user, password)
            client.send_message(message, from_addr=from_addr, to_addrs=list(OWNER_EMAILS))
        return True
    except Exception:
        return False


def _send_resend(subject: str, text: str, timeout: int = 15) -> bool:
    """Send one mail through Resend with the API key from the server env."""
    key = _env("RESEND_API_KEY")
    if not key:
        return False
    sender = _env("RESEND_FROM") or DEFAULT_FROM
    body = {
        "from": sender,
        "to": list(OWNER_EMAILS),
        "subject": subject,
        "text": text,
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


def send_change_request(member, note, when="", timeout=15) -> bool:
    """Send one short mail to the owner. True when the mail server took it."""
    if not configured():
        return False
    member = " ".join(str(member or "").split())[:80] or "A member"
    note = " ".join(str(note or "").split())[:NOTE_MAX]
    subject = "License check change request: %s" % member
    text = _text(member, note, str(when or "").strip())
    if smtp_configured():
        return _send_smtp(subject, text, timeout=timeout)
    return _send_resend(subject, text, timeout=timeout)
