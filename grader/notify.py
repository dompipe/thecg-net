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
import hashlib
import json
import os
import smtplib
import time
import urllib.request
from email.message import EmailMessage

OWNER_EMAILS = ("baboonxiv@gmail.com", "inland14@live.com")
RESEND_URL = "https://api.resend.com/emails"
DEFAULT_FROM = "The Card Game <onboarding@resend.dev>"
SMTP_FROM = "The Card Game <verify@thecg.net>"
SENDER_DOMAIN = "thecg.net"
NOTE_MAX = 400
BURST_WINDOW = 600       # 10 minutes, in seconds
BURST_COUNT = 10         # different paid members in that window
_PULSE_LOCK = hashlib.sha256(b"carder-pass-pulse").hexdigest()[:32]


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


def _send_smtp(subject: str, text: str, timeout: int = 15, to_addrs=None) -> bool:
    """Send one mail through the local SMTP server with the verify login."""
    recipients = [str(addr).strip() for addr in (to_addrs or OWNER_EMAILS)
                  if str(addr).strip()]
    if not recipients:
        return False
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
    message["To"] = ", ".join(recipients)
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
            client.send_message(message, from_addr=from_addr, to_addrs=recipients)
        return True
    except Exception:
        return False


def member_mail_ready() -> bool:
    """True when a member email can be sent through the local SMTP server."""
    return smtp_configured()


def send_to_member(email: str, subject: str, text: str, timeout: int = 15) -> bool:
    """Send one short mail to one member address through the local SMTP server."""
    address = " ".join(str(email or "").split())[:120]
    if not address or "@" not in address or not smtp_configured():
        return False
    return _send_smtp(subject, text, timeout=timeout, to_addrs=[address])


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


def _send_owner_mail(subject: str, text: str, timeout: int = 15) -> bool:
    """Send one mail to both owner addresses. True when the mail server took it."""
    if not configured():
        return False
    if smtp_configured():
        return _send_smtp(subject, text, timeout=timeout)
    return _send_resend(subject, text, timeout=timeout)


def send_change_request(member, note, when="", timeout=15) -> bool:
    """Send one short mail to the owner. True when the mail server took it."""
    if not configured():
        return False
    member = " ".join(str(member or "").split())[:80] or "A member"
    note = " ".join(str(note or "").split())[:NOTE_MAX]
    subject = "License check change request: %s" % member
    text = _text(member, note, str(when or "").strip())
    return _send_owner_mail(subject, text, timeout=timeout)


def send_new_id_check(member, email="", link="", when="", timeout=15) -> bool:
    """Tell both owners a member sent a new license check, with a link to its details."""
    if not configured():
        return False
    member = " ".join(str(member or "").split())[:80] or "A member"
    email = " ".join(str(email or "").split())[:120]
    lines = ["%s sent a new license check for review." % member, ""]
    if email:
        lines.append("Email: %s" % email)
    when = str(when or "").strip() or _stamp()
    lines.append("Sent: %s UTC" % when)
    link = str(link or "").strip()
    if link:
        lines.extend(["", "Open the details page to see the license pictures and the filled form fields:", link])
    return _send_owner_mail("New license check: %s" % member, "\n".join(lines), timeout=timeout)


def _stamp(now=None) -> str:
    current = time.time() if now is None else float(now)
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(current))


def send_new_member(member, email="", until="", order_id="", when="", timeout=15,
                    trial_days=0) -> bool:
    """Tell both owners that one person paid for a membership pass or trial."""
    if not configured():
        return False
    member = " ".join(str(member or "").split())[:80] or "A new member"
    email = " ".join(str(email or "").split())[:120]
    if trial_days:
        from . import usage
        lines = ["%s paid for the $%d %d-day trial."
                 % (member, usage.TRIAL_PRICE_USD, int(trial_days)), ""]
    else:
        lines = ["%s paid for a new membership pass." % member, ""]
    if email:
        lines.append("Email: %s" % email)
    if until:
        lines.append("Pass active until: %s" % str(until).strip())
    if order_id:
        lines.append("Order: %s" % str(order_id).strip()[:80])
    when = str(when or "").strip() or _stamp()
    lines.append("Paid: %s UTC" % when)
    return _send_owner_mail("New paid membership: %s" % member, "\n".join(lines), timeout=timeout)


def send_member_burst(count, minutes=10, when="", timeout=15) -> bool:
    """Tell both owners the number of paid members in the last 10 minutes."""
    if not configured():
        return False
    try:
        count = int(count)
        minutes = max(1, int(minutes))
    except (TypeError, ValueError):
        return False
    lines = ["%d different members paid for a membership pass in the last %d minutes." % (count, minutes)]
    when = str(when or "").strip() or _stamp()
    lines.extend(["", "Time: %s UTC" % when])
    return _send_owner_mail("%d new paid memberships in %d minutes" % (count, minutes),
                            "\n".join(lines), timeout=timeout)


def _pulse_path():
    from . import accounts
    folder = accounts.root() / "alerts"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "membership_pulse.json"


def _read_pulse(target) -> dict:
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    events = []
    for item in data.get("events") if isinstance(data.get("events"), list) else []:
        if not isinstance(item, dict):
            continue
        try:
            stamp = float(item.get("t"))
        except (TypeError, ValueError):
            continue
        events.append({"t": stamp, "u": str(item.get("u") or "")})
    try:
        last_alert = float(data.get("last_alert") or 0.0)
    except (TypeError, ValueError):
        last_alert = 0.0
    return {"events": events, "last_alert": last_alert}


def note_paid_member(user_key, now=None, timeout=15) -> int:
    """Record one paid member for the 10-in-10-minutes alert.

    Returns the number of different members who paid in the last 10 minutes.
    When that number reaches 10, one mail with the count goes to both owners.
    A second mail goes out only after 10 quiet minutes.
    """
    from . import accounts
    current = time.time() if now is None else float(now)
    user_key = str(user_key or "")[:64]
    start = current - BURST_WINDOW
    count = 0
    with accounts._user_lock(_PULSE_LOCK):
        target = _pulse_path()
        data = _read_pulse(target)
        kept = {}
        for item in data["events"]:
            if item["t"] > start and item["t"] <= current:
                kept[item["u"] or ("anon-%s" % item["t"])] = item["t"]
        kept[user_key or ("anon-now-%s" % current)] = current
        count = len(kept)
        if count >= BURST_COUNT and data["last_alert"] <= start:
            if send_member_burst(count, BURST_WINDOW // 60, when=_stamp(current), timeout=timeout):
                data["last_alert"] = current
        data["events"] = [{"t": stamp, "u": key} for key, stamp in
                          sorted(kept.items(), key=lambda pair: pair[1])]
        temp = target.with_name(target.name + ".%d.tmp" % os.getpid())
        temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(temp, target)
    return count


# ---- New signed-in account counts every 3 hours ----

NEW_USER_WINDOW = 3 * 3600
NEW_USER_KEEP = 7 * 86400
_NEW_USERS_LOCK = hashlib.sha256(b"carder-new-users").hexdigest()[:32]


def _new_users_path():
    from . import accounts
    folder = accounts.root() / "alerts"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "new_users.json"


def _read_new_users(target) -> dict:
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    events = []
    for item in data.get("events") if isinstance(data.get("events"), list) else []:
        if not isinstance(item, dict):
            continue
        try:
            stamp = float(item.get("t"))
        except (TypeError, ValueError):
            continue
        events.append({"t": stamp, "u": str(item.get("u") or "")[:64]})
    try:
        last_check = float(data.get("last_check") or 0.0)
    except (TypeError, ValueError):
        last_check = 0.0
    return {"events": events, "last_check": last_check}


def _write_new_users(target, data: dict) -> None:
    temp = target.with_name(target.name + ".%d.tmp" % os.getpid())
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temp, target)


def note_new_user(user_key, now=None) -> None:
    """Record one newly created signed-in account for the 3-hour count."""
    from . import accounts
    current = time.time() if now is None else float(now)
    key = str(user_key or "")[:64]
    if not key:
        return
    with accounts._user_lock(_NEW_USERS_LOCK):
        target = _new_users_path()
        data = _read_new_users(target)
        cutoff = current - NEW_USER_KEEP
        events = [item for item in data["events"] if item["t"] > cutoff]
        if not any(item["u"] == key for item in events):
            events.append({"t": current, "u": key})
        data["events"] = events
        _write_new_users(target, data)


def send_new_user_count(count, total=0, hours=3, when="", timeout=15) -> bool:
    """Mail both owners and push owner phones with the new user count."""
    try:
        count = int(count)
        total = max(0, int(total))
        hours = max(1, int(hours))
    except (TypeError, ValueError):
        return False
    if count < 1:
        return False
    noun = "user" if count == 1 else "users"
    subject = "%d new %s in the last %d hours" % (count, noun, hours)
    lines = [
        "%d new %s joined The Card Game in the last %d hours."
        % (count, noun, hours),
    ]
    if total:
        lines.append("Signed-in accounts total: %d" % total)
    when = str(when or "").strip() or _stamp()
    lines.extend(["", "Time: %s UTC" % when, "", "Open the user counts: /users"])
    mail_sent = False
    if configured():
        try:
            mail_sent = _send_owner_mail(subject, "\n".join(lines), timeout=timeout)
        except Exception:
            mail_sent = False
    push_sent = 0
    try:
        from . import push
        push_body = "%d new %s joined. Total signed-in accounts: %d. Tap to open the user counts." % (
            count, noun, total)
        push_sent = int(push.send_owner_push(subject, push_body, "/users", timeout=timeout) or 0)
    except Exception:
        push_sent = 0
    return bool(mail_sent or push_sent > 0)


def run_new_user_notify(now=None, deliver=None, window=NEW_USER_WINDOW) -> dict:
    """Send the new user count when at least one account joined since the last check.

    The cron job calls this every 3 hours. With no new account it sends nothing
    and still moves the check time forward. If sending fails, the events stay
    for the next check.
    """
    from . import accounts, profiles, usage
    current = time.time() if now is None else float(now)
    try:
        window = max(60, int(window))
    except (TypeError, ValueError):
        window = NEW_USER_WINDOW
    with accounts._user_lock(_NEW_USERS_LOCK):
        target = _new_users_path()
        data = _read_new_users(target)
        last = data["last_check"]
        if last <= 0 or last > current:
            last = current - window
        keys = set()
        for item in data["events"]:
            if last < item["t"] <= current:
                keys.add(item["u"] or ("anon-%s" % item["t"]))
        count = len(keys)
        total = sum(1 for row in profiles.list_profiles()
                    if not usage.is_unlimited(row))
        sent = False
        if count > 0:
            sender = deliver or send_new_user_count
            hours = max(1, int(round(window / 3600.0)))
            try:
                sent = bool(sender(count, total=total, hours=hours,
                                   when=_stamp(current)))
            except Exception:
                sent = False
        keep_after = current if (count == 0 or sent) else current - NEW_USER_KEEP
        events = [item for item in data["events"] if item["t"] > keep_after]
        out = {"last_check": current if (count == 0 or sent) else last,
               "events": events}
        _write_new_users(target, out)
    return {"count": count, "total": total, "sent": sent,
            "since": last, "checked": current}
