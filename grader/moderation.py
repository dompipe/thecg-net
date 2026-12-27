"""User moderation: staff roles, account states, complaints and action history.

The owner account is the admin and is never stored here. The admin can make
other accounts moderators. Staff can suspend, revoke, ban and reinstate user
accounts, file complaints, record decisions and record outcomes.

Data lives in ``data/moderation/moderation.json``:
  staff      moderator accounts
  states     suspended or banned accounts
  actions    every staff action with the decision note and outcome
  complaints user complaints with the other accounts named on each one
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import time

from . import accounts

ACTIONS = ("suspend", "revoke", "ban", "reinstate")
ACTION_LABELS = {
    "suspend": "Suspend",
    "revoke": "Revoke membership",
    "ban": "Ban",
    "reinstate": "Reinstate",
}
DEFAULT_OUTCOMES = {
    "suspend": "Account suspended.",
    "revoke": "Paid membership and pass revoked.",
    "ban": "Account banned.",
    "reinstate": "Account reinstated.",
}
STATUS_ACTIVE = "active"
STATUS_SUSPENDED = "suspended"
STATUS_BANNED = "banned"
BLOCKED_STATUSES = (STATUS_SUSPENDED, STATUS_BANNED)
COMPLAINT_OPEN = "open"
COMPLAINT_REVIEWING = "reviewing"
COMPLAINT_RESOLVED = "resolved"
COMPLAINT_DISMISSED = "dismissed"
COMPLAINT_DECISIONS = ("upheld", "dismissed", "no_action")
COMPLAINT_DECISION_LABELS = {
    "upheld": "Upheld",
    "dismissed": "Dismissed",
    "no_action": "No action",
}
KIND_USER = "user"
KIND_TRANSACTION = "transaction"
KIND_IMAGE = "image"
KINDS = (KIND_USER, KIND_TRANSACTION, KIND_IMAGE)
REPORTER_ROLES = ("", "buyer", "seller")
TEXT_MAX = 2000
NOTE_MAX = 500
OUTCOME_MAX = 300
NAME_MAX = 80
ACTIONS_KEEP = 5000
_LOCK_KEY = hashlib.sha256(b"carder-moderation").hexdigest()[:32]
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _now() -> str:
    return time.strftime(STAMP_FORMAT, time.gmtime())


def _clean(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def valid_key(value) -> bool:
    text = str(value or "")
    return len(text) == 32 and all(ch in "0123456789abcdef" for ch in text)


def folder():
    path = accounts.root() / "moderation"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _path():
    return folder() / "moderation.json"


def _empty() -> dict:
    return {"staff": [], "states": {}, "actions": [], "complaints": [], "next_complaint": 1}


def _clean_staff(raw) -> list:
    rows = []
    seen = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "")
        if not valid_key(key) or key in seen:
            continue
        seen.add(key)
        rows.append({
            "key": key,
            "name": _clean(item.get("name"), NAME_MAX) or "Moderator",
            "added_by": str(item.get("added_by") or "")[:32],
            "added_by_name": _clean(item.get("added_by_name"), NAME_MAX),
            "added_at": str(item.get("added_at") or "")[:32],
        })
    return rows


def _clean_states(raw) -> dict:
    out = {}
    if not isinstance(raw, dict):
        return out
    for key, item in raw.items():
        key = str(key or "")
        if not valid_key(key) or not isinstance(item, dict):
            continue
        status = str(item.get("status") or "")
        if status not in BLOCKED_STATUSES:
            continue
        out[key] = {
            "status": status,
            "reason": _clean(item.get("reason"), NOTE_MAX),
            "updated_at": str(item.get("updated_at") or "")[:32],
            "updated_by": str(item.get("updated_by") or "")[:32],
            "updated_by_name": _clean(item.get("updated_by_name"), NAME_MAX),
        }
    return out


def _clean_actions(raw) -> list:
    rows = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        action = str(item.get("action") or "")
        if action not in ACTIONS:
            continue
        rows.append({
            "id": str(item.get("id") or "")[:24],
            "user_key": str(item.get("user_key") or "")[:32],
            "user_name": _clean(item.get("user_name"), NAME_MAX) or "User",
            "action": action,
            "marker": _clean(item.get("marker"), 60) or action,
            "decision": _clean(item.get("decision"), NOTE_MAX),
            "outcome": _clean(item.get("outcome"), OUTCOME_MAX),
            "complaint_id": str(item.get("complaint_id") or "")[:24],
            "by_key": str(item.get("by_key") or "")[:32],
            "by_name": _clean(item.get("by_name"), NAME_MAX) or "Staff",
            "at": str(item.get("at") or "")[:32],
        })
    return rows


def _clean_others(raw) -> list:
    rows = []
    seen = set()
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict):
            key = str(item.get("key") or "")
            name = _clean(item.get("name"), NAME_MAX)
        else:
            key = str(item or "")
            name = ""
        if not valid_key(key) or key in seen:
            continue
        seen.add(key)
        rows.append({"key": key, "name": name or "User"})
    return rows


def _clean_complaints(raw) -> list:
    rows = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("id") or "")[:24]
        reporter_key = str(item.get("reporter_key") or "")[:32]
        target_key = str(item.get("target_key") or "")[:32]
        if not cid or not valid_key(reporter_key) or not valid_key(target_key):
            continue
        status = str(item.get("status") or "")
        if status not in (COMPLAINT_OPEN, COMPLAINT_REVIEWING,
                          COMPLAINT_RESOLVED, COMPLAINT_DISMISSED):
            status = COMPLAINT_OPEN
        decision = str(item.get("decision") or "")
        if decision not in COMPLAINT_DECISIONS:
            decision = ""
        kind = str(item.get("kind") or KIND_USER)
        if kind not in KINDS:
            kind = KIND_USER
        role = str(item.get("reporter_role") or "")
        if role not in REPORTER_ROLES:
            role = ""
        rows.append({
            "id": cid,
            "kind": kind,
            "order_id": str(item.get("order_id") or "")[:40],
            "transaction_title": _clean(item.get("transaction_title"), 160),
            "transaction_amount": _clean(item.get("transaction_amount"), 32),
            "photo_id": str(item.get("photo_id") or "")[:32],
            "message_id": str(item.get("message_id") or "")[:32],
            "reporter_role": role,
            "reporter_key": reporter_key,
            "reporter_name": _clean(item.get("reporter_name"), NAME_MAX) or "Member",
            "target_key": target_key,
            "target_name": _clean(item.get("target_name"), NAME_MAX) or "User",
            "other_users": _clean_others(item.get("other_users")),
            "other_text": _clean(item.get("other_text"), 400),
            "text": _clean(item.get("text"), TEXT_MAX),
            "status": status,
            "created": str(item.get("created") or "")[:32],
            "updated": str(item.get("updated") or "")[:32],
            "decision": decision,
            "outcome": _clean(item.get("outcome"), OUTCOME_MAX),
            "decided_by": str(item.get("decided_by") or "")[:32],
            "decided_by_name": _clean(item.get("decided_by_name"), NAME_MAX),
            "decided_at": str(item.get("decided_at") or "")[:32],
        })
    return rows


def _read() -> dict:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty()
    if not isinstance(data, dict):
        return _empty()
    try:
        next_id = max(1, int(data.get("next_complaint") or 1))
    except (TypeError, ValueError):
        next_id = 1
    return {
        "staff": _clean_staff(data.get("staff")),
        "states": _clean_states(data.get("states")),
        "actions": _clean_actions(data.get("actions")),
        "complaints": _clean_complaints(data.get("complaints")),
        "next_complaint": next_id,
    }


def _write(data: dict) -> None:
    target = _path()
    temp = target.with_name(target.name + ".%d.tmp" % os.getpid())
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, target)


# ---- staff (moderators) ----

def is_moderator(user_key: str) -> bool:
    """True when this account key was made a moderator by the admin."""
    key = str(user_key or "")
    if not valid_key(key):
        return False
    return any(row.get("key") == key for row in _read()["staff"])


def moderators() -> list:
    """Every moderator account, oldest first."""
    return _read()["staff"]


def add_moderator(user_key: str, name: str, by_key: str, by_name: str) -> dict:
    """Make one account a moderator. Only the admin calls this."""
    key = str(user_key or "")
    if not valid_key(key):
        raise ValueError("choose a valid account")
    with accounts._user_lock(_LOCK_KEY):
        data = _read()
        if any(row.get("key") == key for row in data["staff"]):
            raise ValueError("this account is already a moderator")
        row = {
            "key": key,
            "name": _clean(name, NAME_MAX) or "Moderator",
            "added_by": str(by_key or "")[:32],
            "added_by_name": _clean(by_name, NAME_MAX),
            "added_at": _now(),
        }
        data["staff"].append(row)
        _write(data)
        return row


def remove_moderator(user_key: str) -> bool:
    """Remove one moderator. Only the admin calls this."""
    key = str(user_key or "")
    if not valid_key(key):
        return False
    with accounts._user_lock(_LOCK_KEY):
        data = _read()
        kept = [row for row in data["staff"] if row.get("key") != key]
        if len(kept) == len(data["staff"]):
            return False
        data["staff"] = kept
        _write(data)
        return True


# ---- account states ----

def state_of(user_key: str) -> dict:
    """Current moderation state of one account key."""
    key = str(user_key or "")
    row = _read()["states"].get(key) if valid_key(key) else None
    if not isinstance(row, dict):
        return {"status": STATUS_ACTIVE, "reason": "", "updated_at": "",
                "updated_by": "", "updated_by_name": ""}
    return dict(row)


def status_of(user_key: str) -> str:
    return str(state_of(user_key).get("status") or STATUS_ACTIVE)


def blocked_keys() -> set:
    """Account keys that are suspended or banned."""
    return set(_read()["states"].keys())


def blocked_key(user_key: str) -> bool:
    """True when this account is suspended or banned."""
    key = str(user_key or "")
    return bool(valid_key(key)) and key in _read()["states"]


def blocked_message(state: dict) -> str:
    """Short message for a suspended or banned account."""
    status = str((state or {}).get("status") or "")
    if status == STATUS_BANNED:
        return "This account is banned."
    if status == STATUS_SUSPENDED:
        return "This account is suspended."
    return ""


# ---- actions and history ----

def _revoke_membership(user_key: str) -> None:
    """Remove the paid pass, trial and legacy paid month of one account."""
    from . import profiles, sellers, usage
    profile = profiles.read_by_key(user_key) or {}
    email = str(profile.get("email") or "").strip()
    if email:
        try:
            usage.revoke_pass_by_email(email)
        except (OSError, ValueError):
            pass
    try:
        sellers.revoke_month(user_key)
    except (OSError, ValueError):
        pass


def record_action(user_key: str, user_name: str, action: str, by_key: str,
                  by_name: str, decision: str = "", outcome: str = "",
                  complaint_id: str = "") -> dict:
    """Apply one staff action, keep its marker/outcome and return the record."""
    action = str(action or "").strip().lower()
    key = str(user_key or "")
    if action not in ACTIONS:
        raise ValueError("choose suspend, revoke, ban or reinstate")
    if not valid_key(key):
        raise ValueError("choose a valid account")
    decision = _clean(decision, NOTE_MAX)
    outcome = _clean(outcome, OUTCOME_MAX) or DEFAULT_OUTCOMES[action]
    complaint_id = str(complaint_id or "")[:24]
    stamp = _now()
    with accounts._user_lock(_LOCK_KEY):
        data = _read()
        current = dict(data["states"].get(key) or {})
        if action == "reinstate":
            if current.get("status") not in BLOCKED_STATUSES:
                raise ValueError("this account is not suspended or banned")
            data["states"].pop(key, None)
        elif action in ("suspend", "ban"):
            data["states"][key] = {
                "status": STATUS_SUSPENDED if action == "suspend" else STATUS_BANNED,
                "reason": decision,
                "updated_at": stamp,
                "updated_by": str(by_key or "")[:32],
                "updated_by_name": _clean(by_name, NAME_MAX),
            }
        entry = {
            "id": secrets.token_hex(6),
            "user_key": key,
            "user_name": _clean(user_name, NAME_MAX) or "User",
            "action": action,
            "marker": action,
            "decision": decision,
            "outcome": outcome,
            "complaint_id": complaint_id,
            "by_key": str(by_key or "")[:32],
            "by_name": _clean(by_name, NAME_MAX) or "Staff",
            "at": stamp,
        }
        data["actions"].append(entry)
        data["actions"] = data["actions"][-ACTIONS_KEEP:]
        if complaint_id:
            for complaint in data["complaints"]:
                if complaint.get("id") == complaint_id:
                    if complaint.get("status") in (COMPLAINT_OPEN, COMPLAINT_REVIEWING):
                        complaint["status"] = COMPLAINT_REVIEWING
                    complaint["updated"] = stamp
                    break
        _write(data)
    if action == "revoke":
        _revoke_membership(key)
    return entry


def actions_for_complaint(complaint_id: str) -> list:
    """Every staff action linked to one complaint, oldest first."""
    cid = str(complaint_id or "")
    return [row for row in _read()["actions"] if row.get("complaint_id") == cid]


def actions_for_user(user_key: str) -> list:
    """Every staff action on one account, newest first."""
    key = str(user_key or "")
    rows = [row for row in _read()["actions"] if row.get("user_key") == key]
    return list(reversed(rows))


def recent_actions(limit: int = 100) -> list:
    """Newest staff actions first."""
    try:
        count = max(1, min(int(limit or 100), 500))
    except (TypeError, ValueError):
        count = 100
    return list(reversed(_read()["actions"]))[:count]


# ---- complaints ----

def file_complaint(reporter_key: str, reporter_name: str, target_key: str,
                   target_name: str, text: str, other_text: str = "",
                   other_users: list | None = None, kind: str = KIND_USER,
                   order_id: str = "", transaction_title: str = "",
                   transaction_amount: str = "", reporter_role: str = "",
                   photo_id: str = "", message_id: str = "") -> dict:
    """Save one complaint (user, transaction or flagged picture) and return it."""
    reporter_key = str(reporter_key or "")
    target_key = str(target_key or "")
    if not valid_key(reporter_key) or not valid_key(target_key):
        raise ValueError("choose the account this complaint is about")
    if reporter_key == target_key:
        raise ValueError("you cannot file a complaint about your own account")
    clean_text = _clean(text, TEXT_MAX)
    if len(clean_text) < 5:
        raise ValueError("write what happened in a few words")
    others = [row for row in _clean_others(other_users)
              if row["key"] not in (reporter_key, target_key)]
    kind = str(kind or KIND_USER)
    if kind not in KINDS:
        raise ValueError("unknown complaint kind")
    reporter_role = str(reporter_role or "")
    if reporter_role not in REPORTER_ROLES:
        raise ValueError("unknown reporter role")
    with accounts._user_lock(_LOCK_KEY):
        data = _read()
        number = int(data.get("next_complaint") or 1)
        cid = "c%d" % number
        data["next_complaint"] = number + 1
        stamp = _now()
        row = {
            "id": cid,
            "kind": kind,
            "order_id": str(order_id or "")[:40],
            "transaction_title": _clean(transaction_title, 160),
            "transaction_amount": _clean(transaction_amount, 32),
            "photo_id": str(photo_id or "")[:32],
            "message_id": str(message_id or "")[:32],
            "reporter_role": reporter_role,
            "reporter_key": reporter_key,
            "reporter_name": _clean(reporter_name, NAME_MAX) or "Member",
            "target_key": target_key,
            "target_name": _clean(target_name, NAME_MAX) or "User",
            "other_users": others,
            "other_text": _clean(other_text, 400),
            "text": clean_text,
            "status": COMPLAINT_OPEN,
            "created": stamp,
            "updated": stamp,
            "decision": "",
            "outcome": "",
            "decided_by": "",
            "decided_by_name": "",
            "decided_at": "",
        }
        data["complaints"].append(row)
        _write(data)
        return row


def list_complaints(status: str = "") -> list:
    """Complaints, newest first, optionally only one status."""
    wanted = str(status or "")
    rows = _read()["complaints"]
    if wanted:
        rows = [row for row in rows if row.get("status") == wanted]
    return sorted(rows, key=lambda row: (str(row.get("created") or ""),
                                         str(row.get("id") or "")), reverse=True)


def get_complaint(complaint_id: str) -> dict | None:
    cid = str(complaint_id or "")
    return next((row for row in _read()["complaints"] if row.get("id") == cid), None)


def add_complaint_other(complaint_id: str, user_key: str, user_name: str) -> dict | None:
    """Add one other account to a complaint and return the complaint."""
    cid = str(complaint_id or "")
    key = str(user_key or "")
    if not valid_key(key):
        raise ValueError("choose a valid account")
    with accounts._user_lock(_LOCK_KEY):
        data = _read()
        row = next((item for item in data["complaints"] if item.get("id") == cid), None)
        if row is None:
            return None
        if key in (row.get("reporter_key"), row.get("target_key")):
            raise ValueError("this account is already on the complaint")
        if not any(item.get("key") == key for item in row.get("other_users") or []):
            row["other_users"].append({"key": key,
                                       "name": _clean(user_name, NAME_MAX) or "User"})
            row["updated"] = _now()
            _write(data)
        return row


def close_complaint(complaint_id: str, decision: str, outcome: str,
                    by_key: str, by_name: str) -> dict | None:
    """Close a complaint with a decision marker and an outcome."""
    decision = str(decision or "").strip().lower()
    if decision not in COMPLAINT_DECISIONS:
        raise ValueError("choose upheld, dismissed or no action")
    cid = str(complaint_id or "")
    stamp = _now()
    with accounts._user_lock(_LOCK_KEY):
        data = _read()
        row = next((item for item in data["complaints"] if item.get("id") == cid), None)
        if row is None:
            return None
        row["decision"] = decision
        row["outcome"] = _clean(outcome, OUTCOME_MAX)
        row["decided_by"] = str(by_key or "")[:32]
        row["decided_by_name"] = _clean(by_name, NAME_MAX) or "Staff"
        row["decided_at"] = stamp
        row["updated"] = stamp
        row["status"] = COMPLAINT_DISMISSED if decision == "dismissed" else COMPLAINT_RESOLVED
        _write(data)
        return row
