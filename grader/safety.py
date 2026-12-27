"""PhotoDNA screening for every uploaded picture.

The site checks uploaded pictures against Microsoft PhotoDNA Cloud Service,
which compares a picture with hashes of known child sexual abuse material.
PhotoDNA is free for qualified organizations, but Microsoft must approve the
site and issue a subscription key first. Set ``PHOTODNA_API_KEY`` or
``PHOTODNA_API_KEY_FILE`` on the server to turn screening on; without a key
``scan()`` does nothing and reports state ``off``.

``PHOTODNA_ENDPOINT`` changes the Match URL. ``PHOTODNA_FAIL_CLOSED=1`` refuses
an upload when the service cannot be reached or gives no clean answer. Without
it, an error lets the upload continue and is logged.

A match is never served to users. The original upload is kept in a private
quarantine folder under ``data/safety/quarantine`` for investigators, a record
is written to ``data/safety/incidents.json``, and the owners get a mail and a
phone push. The records show on the moderation page for staff review.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from PIL import Image, ImageOps

from . import accounts, notify, profiles, push

PHOTODNA_ENDPOINT = "https://api.microsoftmoderator.com/photodna/v1.0/Match?enhance=false"
TIMEOUT_SECONDS = 20
MAX_SEND_BYTES = 4_000_000
MAX_SEND_SIDE = 1600
MAX_PIXELS = 60_000_000
# PhotoDNA accepts these formats directly. Other formats are changed to PNG.
ACCEPTED = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "GIF": "image/gif",
    "BMP": "image/bmp",
    "TIFF": "image/tiff",
}
EXTENSIONS = {
    "JPEG": "jpg",
    "PNG": "png",
    "GIF": "gif",
    "BMP": "bmp",
    "TIFF": "tif",
    "WEBP": "webp",
}
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_LOCK = threading.Lock()
_LOG = logging.getLogger(__name__)


def _env(name: str, default: str = "") -> str:
    return str(os.environ.get(name) or default).strip()


def api_key() -> str:
    """PhotoDNA subscription key from the environment or key file."""
    key = _env("PHOTODNA_API_KEY")
    if key:
        return key
    target = _env("PHOTODNA_API_KEY_FILE")
    if target:
        try:
            return Path(target).read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    return ""


def endpoint() -> str:
    return _env("PHOTODNA_ENDPOINT", PHOTODNA_ENDPOINT) or PHOTODNA_ENDPOINT


def enabled() -> bool:
    return bool(api_key())


def fail_closed() -> bool:
    return _env("PHOTODNA_FAIL_CLOSED").lower() in ("1", "true", "yes", "on")


def status() -> dict:
    """Public status for the moderation page; never includes the key."""
    return {"on": enabled(), "fail_closed": fail_closed()}


def _folder() -> Path:
    path = accounts.root() / "safety"
    path.mkdir(parents=True, exist_ok=True)
    return path


def quarantine_folder() -> Path:
    path = _folder() / "quarantine"
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _incidents_path() -> Path:
    return _folder() / "incidents.json"


def _load_incidents() -> list[dict]:
    try:
        data = json.loads(_incidents_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict)]


def _save_incidents(rows: list[dict]) -> None:
    target = _incidents_path()
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, target)


def incidents(limit: int = 200) -> list[dict]:
    """PhotoDNA match records, newest first."""
    with _LOCK:
        rows = _load_incidents()
    rows.sort(key=lambda row: (str(row.get("at") or ""), str(row.get("id") or "")),
              reverse=True)
    return rows[:max(1, int(limit or 200))]


def incident(incident_id: str) -> dict | None:
    wanted = str(incident_id or "")
    return next((row for row in _load_incidents() if row.get("id") == wanted), None)


def quarantine_path(incident_id: str) -> Path | None:
    """Path of the preserved upload for one incident, when it exists."""
    row = incident(incident_id)
    if not row:
        return None
    name = Path(str(row.get("file") or "")).name
    if not name:
        return None
    target = quarantine_folder() / name
    return target if target.is_file() else None


def _get(data: dict, name: str):
    for key, value in data.items():
        if str(key).lower() == name.lower():
            return value
    return None


def parse_response(text: str) -> dict:
    """Read a PhotoDNA Match reply. A clean answer has status 3000 and IsMatch."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return {"state": "error", "detail": "empty or unreadable response"}
    if not isinstance(data, dict):
        return {"state": "error", "detail": "unreadable response"}
    status = _get(data, "status")
    code = _get(status, "code") if isinstance(status, dict) else None
    is_match = _get(data, "ismatch")
    tracking = str(_get(data, "trackingid") or "")
    if str(code) != "3000" or not isinstance(is_match, bool):
        return {"state": "error", "tracking_id": tracking,
                "detail": str(text or "")[:500]}
    if not is_match:
        return {"state": "no_match", "tracking_id": tracking}
    match_id = ""
    details = _get(data, "matchdetails")
    flags = _get(details, "matchflags") if isinstance(details, dict) else None
    for flag in flags if isinstance(flags, list) else []:
        info = _get(flag, "advancedinfo") if isinstance(flag, dict) else None
        for item in info if isinstance(info, list) else []:
            if isinstance(item, dict) and str(_get(item, "key") or "").lower() == "matchid":
                match_id = str(_get(item, "value") or "")
    return {"state": "match", "match_id": match_id, "tracking_id": tracking,
            "detail": str(text or "")[:500]}


def _prepare(raw: bytes) -> tuple[bytes, str]:
    """Bytes and MIME type to send: original accepted image, or a bounded copy."""
    try:
        image = Image.open(io.BytesIO(raw))
        fmt = str(image.format or "").upper()
        if fmt in ACCEPTED and len(raw) <= MAX_SEND_BYTES:
            return raw, ACCEPTED[fmt]
        if image.width * image.height > MAX_PIXELS:
            raise ValueError("picture too large")
        image.load()
    except Exception as exc:
        raise ValueError("picture could not be read") from exc
    image = ImageOps.exif_transpose(image)
    if image.mode != "RGB":
        if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
            rgba = image.convert("RGBA")
            flat = Image.new("RGB", rgba.size, (0, 0, 0))
            flat.paste(rgba, mask=rgba.split()[3])
            image = flat
        else:
            image = image.convert("RGB")
    width, height = image.size
    longest = max(width, height)
    if longest > MAX_SEND_SIDE:
        scale = MAX_SEND_SIDE / float(longest)
        image = image.resize((max(1, int(round(width * scale))),
                              max(1, int(round(height * scale)))), Image.LANCZOS)
    out = io.BytesIO()
    image.save(out, "PNG")
    body = out.getvalue()
    if len(body) > MAX_SEND_BYTES:
        out = io.BytesIO()
        image.save(out, "JPEG", quality=90)
        body = out.getvalue()
        return body, "image/jpeg"
    return body, "image/png"


def _match(raw: bytes) -> dict:
    """Send one picture to PhotoDNA and return its parsed answer."""
    try:
        body, mime = _prepare(raw)
    except ValueError:
        return {"state": "error", "detail": "picture could not be prepared for scanning"}
    request = urllib.request.Request(
        endpoint(), data=body, method="POST",
        headers={
            "Ocp-Apim-Subscription-Key": api_key(),
            "Content-Type": mime,
            "Accept": "application/json",
            "User-Agent": "thecg.net PhotoDNA screening",
        })
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            text = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return {"state": "error", "detail": "HTTP %s" % exc.code}
    except Exception:
        return {"state": "error", "detail": "request failed"}
    return parse_response(text)


def _person(user) -> tuple[str, str, str]:
    """Account key, name and email of the uploader when they are signed in."""
    if not isinstance(user, dict) or not user.get("id"):
        return "", "", ""
    key = ""
    try:
        key = profiles.key(str(user["id"]))
    except Exception:
        key = ""
    return key, str(user.get("name") or "").strip()[:80], str(user.get("email") or "").strip()[:120]


def _context_text(context) -> str:
    if isinstance(context, dict):
        parts = []
        for key in sorted(context):
            value = " ".join(str(context[key] or "").split())[:120]
            if value:
                parts.append("%s=%s" % (key, value))
        return "; ".join(parts)[:400]
    return " ".join(str(context or "").split())[:400]


def _extension(raw: bytes) -> str:
    try:
        with Image.open(io.BytesIO(raw)) as picture:
            fmt = str(picture.format or "").upper()
        return EXTENSIONS.get(fmt, "bin")
    except Exception:
        return "bin"


def _record(source: str, user, raw: bytes, result: dict, context, ip: str) -> dict:
    key, name, email = _person(user)
    context_text = _context_text(context)
    if ip:
        context_text = (context_text + "; " if context_text else "") + "ip=" + str(ip)[:60]
    digest = hashlib.sha256(raw).hexdigest()
    stamp = time.strftime(STAMP_FORMAT, time.gmtime())
    with _LOCK:
        rows = _load_incidents()
        number = 1
        for row in rows:
            found = re.match(r"^s(\d+)$", str(row.get("id") or ""))
            if found:
                number = max(number, int(found.group(1)) + 1)
        ident = "s%d" % number
        filename = ident + "." + _extension(raw)
        target = quarantine_folder() / filename
        temp = target.with_name(target.name + ".tmp")
        temp.write_bytes(raw)
        try:
            os.chmod(temp, 0o600)
        except OSError:
            pass
        os.replace(temp, target)
        row = {
            "id": ident,
            "at": stamp,
            "source": " ".join(str(source or "upload").split())[:80] or "upload",
            "user_key": key,
            "user_name": name or ("Visitor" if not key else "Member"),
            "user_email": email,
            "context": context_text,
            "sha256": digest,
            "size": len(raw),
            "match_id": str(result.get("match_id") or "")[:80],
            "tracking_id": str(result.get("tracking_id") or "")[:120],
            "detail": str(result.get("detail") or "")[:500],
            "file": filename,
            "status": "quarantined",
        }
        rows.append(row)
        _save_incidents(rows)
    return row


def _alert(row: dict) -> None:
    """Tell the owners about a match. The message never carries the picture."""
    who = row.get("user_name") or "Unknown"
    if row.get("user_email"):
        who += " <%s>" % row.get("user_email")
    text = "\n".join([
        "PhotoDNA found a match with known child sexual abuse material.",
        "",
        "Incident: %s" % row.get("id"),
        "Time: %s UTC" % row.get("at"),
        "Source: %s" % row.get("source"),
        "Uploader: %s" % who,
        "Account key: %s" % (row.get("user_key") or "none"),
        "Match ID: %s" % (row.get("match_id") or "unknown"),
        "Tracking ID: %s" % (row.get("tracking_id") or "unknown"),
        "SHA-256: %s" % row.get("sha256"),
        "Details: %s" % row.get("context"),
        "",
        "The upload was blocked and the original file is kept in the private quarantine folder.",
        "Do not copy or share the picture. Review it on /moderation and report the match",
        "to NCMEC (CyberTipline) or your local authority. Keep the quarantined file for investigators.",
    ])
    try:
        notify._send_owner_mail("URGENT: PhotoDNA match on thecg.net (%s)" % row.get("id"), text)
    except Exception:
        _LOG.warning("PhotoDNA owner mail failed", exc_info=True)
    try:
        push.send_owner_push(
            "URGENT: PhotoDNA match %s" % row.get("id"),
            "Source %s by %s. Review on Moderation." % (row.get("source"), who),
            "/moderation")
    except Exception:
        _LOG.warning("PhotoDNA owner push failed", exc_info=True)


def scan(raw: bytes, source: str, user=None, context=None, ip: str = "") -> dict:
    """Check one uploaded picture. Returns state and whether to block the upload.

    ``state`` is ``match`` (blocked), ``no_match``, ``error`` (blocked only
    when ``PHOTODNA_FAIL_CLOSED`` is set) or ``off`` (no API key).
    """
    if not enabled():
        return {"blocked": False, "state": "off", "matched": False}
    if not raw:
        return {"blocked": False, "state": "no_match", "matched": False}
    result = _match(raw)
    state = result.get("state")
    if state == "match":
        row = _record(source, user, raw, result, context, ip)
        _alert(row)
        return {"blocked": True, "state": "match", "matched": True,
                "incident_id": row["id"], "match_id": row.get("match_id") or ""}
    if state == "no_match":
        return {"blocked": False, "state": "no_match", "matched": False,
                "tracking_id": result.get("tracking_id") or ""}
    _LOG.warning("PhotoDNA check failed for %s: %s", source, result.get("detail") or "unknown error")
    return {"blocked": fail_closed(), "state": "error", "matched": False,
            "detail": result.get("detail") or "unknown error"}
