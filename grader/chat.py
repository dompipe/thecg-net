"""Private chat between two signed-in users; contact details are refused."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from PIL import Image, ImageOps

from . import accounts

TEXT_MAX = 1000          # characters in one message
MESSAGE_CAP = 500        # messages kept per conversation
HEX_KEY_LENGTH = 32      # hash characters in a conversation file name
PREVIEW_CHARS = 80       # characters shown in the thread list
NAME_CHARS = 80          # sender display-name limit
PRESENT_SECONDS = 15     # a chat page counts as open while it polls within this time
PHOTO_MAX = 4            # pictures in one message
PHOTO_MAX_BYTES = 8 * 1024 * 1024
PHOTO_SIDE = 1600        # longest side of a stored chat picture, in pixels
PHOTO_MAX_PIXELS = 40_000_000
PHOTO_QUALITY = 82
PHOTO_ID_CHARS = 16
_LOCK = threading.Lock()
CONTACT_ERROR = (
    "Do not share email, phone numbers, links, or other contact details here. "
    "Use this chat only."
)

EMAIL_RE = re.compile(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}", re.I)
URL_RE = re.compile(r"(?:https?://|www\.|mailto:)\S+", re.I)
DOMAIN_RE = re.compile(
    r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|io|co|me|gg|info|biz|us|uk|ca|au|de|fr|"
    r"xyz|shop|store|app|dev|link|club|live|email|tv|cc|ly|to)\b",
    re.I,
)
PHONE_RE = re.compile(r"(?<!\d)(?:\+?\d[\s().-]?){9,14}\d(?!\d)")
SHORT_PHONE_RE = re.compile(
    r"(?<!\d)(?:\d{3}[-.\s]\d{2}[-.\s]\d{4}|\d{3}[-.\s]\d{4})(?!\d)"
)
HANDLE_RE = re.compile(r"(?<![\w.])@[a-z0-9_]{2,}", re.I)
CONTACT_WORDS = (
    "whatsapp", "whats app", "telegram", "discord", "snapchat", "snap chat",
    "instagram", "facebook", "messenger", "skype", "venmo", "cash app", "cashapp",
    "zelle", "wechat", "viber", "tiktok", "twitter", "linkedin", "paypal.me",
    "email me", "e-mail me", "mail me", "call me", "text me", "phone me", "ring me",
    "dm me", "message me on", "contact me at", "contact me on", "my email",
    "my e-mail", "my phone", "my phone number", "my cell number", "phone number",
    "cell number", "mobile number", "telephone number", "send me your email",
    "send me your number", "whats your email", "what's your email",
    "whats your number", "what's your number",
)


def key(user_a: str, user_b: str) -> str:
    """Stable 32-hex conversation file name for two users."""
    first, second = sorted((str(user_a), str(user_b)))
    seed = "carder-chat:%s:%s" % (first, second)
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:HEX_KEY_LENGTH]


def folder() -> Path:
    path = accounts.root() / "chats"
    path.mkdir(parents=True, exist_ok=True)
    return path


def path(user_a: str, user_b: str) -> Path:
    return folder() / (key(user_a, user_b) + ".json")


def valid_key(user_key: str) -> bool:
    """True for a 32-character lowercase hex conversation key."""
    text = str(user_key or "")
    return len(text) == HEX_KEY_LENGTH and all(ch in "0123456789abcdef" for ch in text)


def _flat(text: str) -> str:
    """Normalise common address disguises so the checks can see them."""
    text = text.lower()
    text = re.sub(r"\[\s*at\s*\]|\(\s*at\s*\)|\{\s*at\s*\}", "@", text)
    text = re.sub(r"\[\s*dot\s*\]|\(\s*dot\s*\)|\{\s*dot\s*\}", ".", text)
    text = re.sub(
        r"\b([a-z0-9._%+-]+)\s+at\s+([a-z0-9-]+)\s+dot\s+([a-z]{2,})\b",
        r"\1@\2.\3", text,
    )
    text = re.sub(r"\b([a-z0-9._%+-]+)\s+at\s+([a-z0-9-]+\.[a-z]{2,})\b", r"\1@\2", text)
    text = re.sub(r"(?<=\w)\s*@\s*(?=\w)", "@", text)
    return text


def _has_contact_word(text: str) -> bool:
    return any(word in text for word in CONTACT_WORDS)


def contact_reason(text: str) -> str:
    """Why a message is refused, or an empty string when it is clean."""
    checked = _flat(str(text or ""))
    if "@" in checked or EMAIL_RE.search(checked) or URL_RE.search(checked) or DOMAIN_RE.search(checked):
        return CONTACT_ERROR
    if HANDLE_RE.search(checked) or PHONE_RE.search(checked) or SHORT_PHONE_RE.search(checked):
        return CONTACT_ERROR
    if _has_contact_word(checked):
        return CONTACT_ERROR
    return ""


def clean_text(text) -> str:
    """One stored chat message, or ValueError when it is not allowed."""
    value = " ".join(str(text or "").split())
    if not value:
        raise ValueError("type a message first")
    if len(value) > TEXT_MAX:
        raise ValueError("the message is too long (up to %d characters)" % TEXT_MAX)
    reason = contact_reason(value)
    if reason:
        raise ValueError(reason)
    return value


def _empty_thread() -> dict:
    return {"users": [], "messages": []}


def _message_list(raw) -> list[dict]:
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _user_list(raw) -> list[str]:
    if not isinstance(raw, list):
        return []
    return [str(user) for user in raw if isinstance(user, str)]


def _read_file(target: Path) -> dict:
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty_thread()
    if not isinstance(data, dict):
        return _empty_thread()
    return {
        "users": _user_list(data.get("users")),
        "messages": _message_list(data.get("messages")),
    }


def _write(user_a: str, user_b: str, data: dict) -> None:
    target = path(user_a, user_b)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, target)


def messages(user_a: str, user_b: str, limit: int = 200) -> list:
    """Newest messages of one conversation, oldest first."""
    with _LOCK:
        data = _read_file(path(user_a, user_b))
    count = max(1, min(int(limit or 200), MESSAGE_CAP))
    return data["messages"][-count:]


def has_thread(user_a: str, user_b: str) -> bool:
    """True when the two users have at least one message."""
    with _LOCK:
        data = _read_file(path(user_a, user_b))
    return bool(data["messages"])


def _present_file(user_a: str, user_b: str, user_key: str) -> Path:
    folder_path = folder() / "present" / key(user_a, user_b)
    folder_path.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(str(user_key or "").encode("utf-8")).hexdigest()[:32]
    return folder_path / name


def mark_present(user_a: str, user_b: str, user_key: str, now=None) -> None:
    """Remember that this user has the chat page open now."""
    stamp = time.time() if now is None else float(now)
    try:
        _present_file(user_a, user_b, user_key).write_text("%.6f" % stamp, encoding="ascii")
    except OSError:
        pass


def present(user_a: str, user_b: str, user_key: str, now=None,
            window: float = PRESENT_SECONDS) -> bool:
    """True when this user's chat page polled the conversation very recently."""
    try:
        seen = float(_present_file(user_a, user_b, user_key).read_text(encoding="ascii"))
    except (OSError, ValueError):
        return False
    current = time.time() if now is None else float(now)
    return current - seen <= window


def _thread_row(user_key: str, data: dict) -> dict | None:
    users = data["users"]
    if user_key not in users or len(users) != 2 or not data["messages"]:
        return None
    other = users[0] if users[1] == user_key else users[1]
    if other == user_key:
        return None
    last = data["messages"][-1]
    preview = str(last.get("text") or "")[:PREVIEW_CHARS]
    if not preview and isinstance(last.get("card"), dict):
        preview = "[card photo]"
    if not preview and last.get("photos"):
        preview = "[picture]"
    return {
        "key": other,
        "ts": str(last.get("ts") or ""),
        "last": preview,
    }


def threads(user_key: str) -> list:
    """Other users with a stored chat, newest first."""
    base = accounts.root() / "chats"
    if not base.is_dir():
        return []
    rows = []
    with _LOCK:
        for target in base.glob("*.json"):
            row = _thread_row(user_key, _read_file(target))
            if row:
                rows.append(row)
    rows.sort(key=lambda row: (row["ts"], row["key"]), reverse=True)
    return rows


def _clean_sender(user_a: str, user_b: str, sender_key: str) -> None:
    if sender_key not in (user_a, user_b) or user_a == user_b:
        raise ValueError("a chat needs two different people")


def _clean_card(raw) -> dict | None:
    """One card reference kept with a chat message, or None."""
    if not isinstance(raw, dict):
        return None
    owner = str(raw.get("owner") or "").strip()
    item = str(raw.get("id") or "").strip()
    if not valid_key(owner) or not item or len(item) > 64:
        return None
    if any(ch not in "0123456789abcdef" for ch in item):
        return None
    return {"owner": owner, "id": item}


def valid_photo_id(value) -> bool:
    """True for a 16-character lowercase hex chat picture id."""
    text = str(value or "")
    return len(text) == PHOTO_ID_CHARS and all(ch in "0123456789abcdef" for ch in text)


def _photo_folder(user_a: str, user_b: str) -> Path:
    target = folder() / "attachments" / key(user_a, user_b)
    target.mkdir(parents=True, exist_ok=True)
    return target


def photo_path(user_a: str, user_b: str, photo_id: str) -> Path | None:
    """Path of one chat picture, or None when its id is not valid."""
    if not valid_photo_id(photo_id):
        return None
    return folder() / "attachments" / key(user_a, user_b) / (str(photo_id) + ".webp")


def save_photo(user_a: str, user_b: str, raw: bytes) -> str:
    """Store one chat picture as WebP with no metadata and return its id."""
    if not raw:
        raise ValueError("Choose a picture first.")
    if len(raw) > PHOTO_MAX_BYTES:
        raise ValueError("Each picture must be 8 MB or smaller.")
    try:
        image = Image.open(io.BytesIO(raw))
    except Exception as exc:
        raise ValueError("That file is not a picture the chat can use.") from exc
    if image.width * image.height > PHOTO_MAX_PIXELS:
        raise ValueError("That picture is too large. Choose a smaller picture.")
    try:
        image.load()
    except Exception as exc:
        raise ValueError("That file is not a picture the chat can use.") from exc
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
    if longest > PHOTO_SIDE:
        scale = PHOTO_SIDE / float(longest)
        image = image.resize((max(1, int(round(width * scale))),
                              max(1, int(round(height * scale)))), Image.LANCZOS)
    ident = secrets.token_hex(PHOTO_ID_CHARS // 2)
    target = _photo_folder(user_a, user_b) / (ident + ".webp")
    temp = target.with_name(target.name + ".tmp")
    try:
        image.save(temp, "WEBP", quality=PHOTO_QUALITY, method=4)
        os.replace(temp, target)
    except OSError as exc:
        try:
            temp.unlink()
        except OSError:
            pass
        raise ValueError("That picture could not be saved.") from exc
    return ident


def delete_photo(user_a: str, user_b: str, photo_id: str) -> None:
    """Remove one stored chat picture (used when its message is refused)."""
    target = photo_path(user_a, user_b, photo_id)
    if target is None:
        return
    try:
        target.unlink()
    except OSError:
        pass


def _clean_photos(raw) -> list[str]:
    """Checked picture ids for one message, without repeats."""
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise ValueError("that picture is not available")
    out = []
    for item in raw:
        if not valid_photo_id(item):
            raise ValueError("that picture is not available")
        if item not in out:
            out.append(item)
    if len(out) > PHOTO_MAX:
        raise ValueError("You can attach up to %d pictures in one message." % PHOTO_MAX)
    return out


def photo_message(user_a: str, user_b: str, photo_id: str) -> dict | None:
    """The stored message that holds one chat picture, or None."""
    if not valid_photo_id(photo_id):
        return None
    with _LOCK:
        data = _read_file(path(user_a, user_b))
    for row in reversed(data["messages"]):
        photos = row.get("photos")
        if isinstance(photos, list) and photo_id in photos:
            return row
    return None


def flag_photo(user_a: str, user_b: str, photo_id: str, reporter_key: str) -> dict | None:
    """Mark one chat picture as flagged and return its message."""
    if not valid_photo_id(photo_id):
        return None
    with _LOCK:
        data = _read_file(path(user_a, user_b))
        found = None
        for row in reversed(data["messages"]):
            photos = row.get("photos")
            if isinstance(photos, list) and photo_id in photos:
                found = row
                break
        if found is None:
            return None
        flags = found.get("photo_flags")
        if not isinstance(flags, dict):
            flags = {}
        flags[photo_id] = str(reporter_key or "")[:32]
        found["photo_flags"] = flags
        _write(user_a, user_b, data)
        return found


def _new_message(sender_key: str, sender_name: str, value: str,
                 card: dict | None = None, photos: list[str] | None = None) -> dict:
    stamp = time.time()
    name = " ".join(str(sender_name or "User").split())[:NAME_CHARS] or "User"
    seed = value
    if card:
        seed = "%s|%s" % (seed, json.dumps(card, sort_keys=True))
    if photos:
        seed = "%s|%s" % (seed, ",".join(photos))
    out = {
        "id": hashlib.sha1(("%s|%s|%.6f" % (sender_key, seed, stamp)).encode("utf-8")).hexdigest()[:16],
        "from": sender_key,
        "name": name,
        "text": value,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if card:
        out["card"] = card
    if photos:
        out["photos"] = list(photos)
    return out


def send(user_a: str, user_b: str, sender_key: str, sender_name: str, text: str = "",
         card: dict | None = None, photos: list[str] | None = None) -> dict:
    """Store one clean message, card photo or attached pictures, and return it."""
    _clean_sender(user_a, user_b, sender_key)
    value = clean_text(text) if str(text or "").strip() else ""
    ref = None
    if card is not None:
        ref = _clean_card(card)
        if ref is None:
            raise ValueError("that card photo is not available")
    picture_ids = _clean_photos(photos)
    if not value and ref is None and not picture_ids:
        raise ValueError("type a message first")
    message = _new_message(sender_key, sender_name, value, ref, picture_ids or None)
    with _LOCK:
        data = _read_file(path(user_a, user_b))
        data["users"] = sorted((str(user_a), str(user_b)))
        data["messages"].append(message)
        data["messages"] = data["messages"][-MESSAGE_CAP:]
        _write(user_a, user_b, data)
    return message
