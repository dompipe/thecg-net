"""Live user counts: concurrent users per 10-minute slot and users per hour."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows has no fcntl; one process is enough for tests.
    fcntl = None

from . import accounts, clock

WINDOW_SECONDS = 600         # concurrent users: seen in the last 10 minutes
HOUR_WINDOW_SECONDS = 3600   # users in the last hour
SLOT_SECONDS = 600           # one concurrent-users sample every 10 minutes
KEEP_SLOTS = 144             # 24 hours of 10-minute samples kept on disk
KEEP_HOURS = 168             # 7 days of hourly counts kept on disk
SHOW_SLOTS = 24              # the page shows the last 4 hours, by 10 minutes
SHOW_HOURS = 24              # ... and the last 24 hours, by hour
PEAK_WINDOW_SECONDS = KEEP_SLOTS * SLOT_SECONDS   # busiest slot in the last day

SALT_BYTES = 16
SALT_FILE_MODE = 0o600
VISITOR_AGENT_MAX = 300
VISITOR_CODE_LEN = 16
SLOT_FORMAT = "%Y-%m-%dT%H:%M"
HOUR_FORMAT = "%Y-%m-%dT%H"
PERCENT = 100.0
PERCENT_DIGITS = 1

_LOCK = threading.Lock()
_SALTS: dict = {}                 # data folder -> secret key for visitor codes


def folder() -> Path:
    path = accounts.root() / "presence"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _path() -> Path:
    return folder() / "history.json"


def _live_path() -> Path:
    return folder() / "live.json"


def _now(now=None) -> float:
    if now is None:
        return time.time()
    if isinstance(now, datetime):
        return (now.astimezone(timezone.utc) if now.tzinfo
                else now.replace(tzinfo=timezone.utc)).timestamp()
    return float(now)


def _utc(t: float) -> datetime:
    return datetime.fromtimestamp(t, timezone.utc)


def slot_key(t) -> str:
    """The 10-minute UTC slot that holds ``t``: YYYY-MM-DDTHH:MM at its start."""
    if isinstance(t, datetime):
        t = _now(t)
    dt = _utc(float(t))
    return dt.strftime("%Y-%m-%dT%H:") + "%02d" % ((dt.minute // 10) * 10)


def hour_key(t) -> str:
    """The UTC clock hour that holds ``t``: YYYY-MM-DDTHH."""
    if isinstance(t, datetime):
        t = _now(t)
    return _utc(float(t)).strftime(HOUR_FORMAT)


def _parse_stamp(key, fmt: str) -> float | None:
    try:
        return datetime.strptime(key, fmt).replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def _parse_slot(key) -> float | None:
    return _parse_stamp(key, SLOT_FORMAT)


def _parse_hour(key) -> float | None:
    return _parse_stamp(key, HOUR_FORMAT)


def _write_json(target: Path, data: dict, **dump) -> None:
    temp = target.with_name(target.name + ".tmp")
    try:
        temp.write_text(json.dumps(data, **dump), encoding="utf-8")
        os.replace(temp, target)
    except OSError:
        temp.unlink(missing_ok=True)
        raise


def _load_live() -> dict:
    """The live visitor times from the last run, so a restart keeps the counts."""
    state = {"active": {}, "slot_of": {}, "hour_of": {}}
    try:
        raw = json.loads(_live_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return state
    if not isinstance(raw, dict):
        return state
    active = raw.get("active")
    if isinstance(active, dict):
        for code, seen in active.items():
            if (isinstance(code, str) and isinstance(seen, (int, float))
                    and not isinstance(seen, bool)):
                state["active"][code] = float(seen)
    for name, parse in (("slot_of", _parse_slot), ("hour_of", _parse_hour)):
        bucket = raw.get(name)
        if not isinstance(bucket, dict):
            continue
        for code, key in bucket.items():
            if (code in state["active"] and isinstance(key, str)
                    and parse(key) is not None):
                state[name][code] = key
    return state


def _save_live(state: dict, t: float) -> None:
    """Write the live visitor times, first dropping anyone not seen for an hour."""
    _prune(state, t)
    live = state["active"]
    data = {
        "active": {code: round(seen, 3) for code, seen in live.items()},
        "slot_of": {code: state["slot_of"][code] for code in live if code in state["slot_of"]},
        "hour_of": {code: state["hour_of"][code] for code in live if code in state["hour_of"]},
    }
    _write_json(_live_path(), data, separators=(",", ":"), sort_keys=True)


@contextmanager
def _file_lock():
    """Let the web workers take turns on the presence files on disk."""
    path = folder() / "lock"
    with open(path, "a+", encoding="ascii") as handle:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _clean_history(raw: dict, section: str, parse) -> dict:
    bucket = raw.get(section)
    out = {}
    if not isinstance(bucket, dict):
        return out
    for key, value in bucket.items():
        if not isinstance(key, str) or parse(key) is None:
            continue
        try:
            count = int(value)
        except (TypeError, ValueError):
            continue
        if count > 0:
            out[key] = count
    return out


def _load() -> dict:
    """The saved counts: one number per 10-minute slot and per clock hour."""
    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    return {
        "slots": _clean_history(raw, "slots", _parse_slot),
        "hours": _clean_history(raw, "hours", _parse_hour),
    }


def _kept_entries(bucket: dict, parse, t: float, span: float) -> dict:
    out = {}
    for key, count in bucket.items():
        start = parse(key)
        if start is not None and t - span < start <= t + span:
            out[key] = int(count)
    return out


def _save(data: dict, t: float) -> None:
    """Write the count history, first dropping entries older than the kept span."""
    data["slots"] = _kept_entries(data["slots"], _parse_slot, t, KEEP_SLOTS * SLOT_SECONDS)
    data["hours"] = _kept_entries(data["hours"], _parse_hour, t, KEEP_HOURS * HOUR_WINDOW_SECONDS)
    _write_json(_path(), data, indent=2, sort_keys=True)


def _read_salt(path: Path) -> bytes | None:
    try:
        raw = bytes.fromhex(path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None
    return raw if len(raw) >= SALT_BYTES else None


def _write_salt(path: Path, salt: bytes) -> None:
    try:
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(salt.hex(), encoding="ascii")
        os.chmod(temp, SALT_FILE_MODE)
        os.replace(temp, path)
    except OSError:
        pass


def _salt() -> bytes:
    """The secret key for visitor codes, saved once in data/presence/salt."""
    key = str(folder().resolve())
    with _LOCK:
        salt = _SALTS.get(key)
        if salt is not None:
            return salt
        with _file_lock():
            path = folder() / "salt"
            salt = _read_salt(path)
            if salt is None:
                salt = secrets.token_bytes(SALT_BYTES)
                _write_salt(path, salt)
        _SALTS[key] = salt
        return salt


def _visitor_basis(user_id, ip: str, user_agent: str) -> str:
    if user_id:
        return "account|" + str(user_id)
    agent = " ".join(str(user_agent or "").split())[:VISITOR_AGENT_MAX]
    return "visit|" + str(ip or "") + "|" + agent


def visitor_code(user_id=None, ip: str = "", user_agent: str = "") -> str:
    """A short one-way code for one signed-in account or anonymous visitor."""
    basis = _visitor_basis(user_id, ip, user_agent)
    return hmac.new(_salt(), basis.encode("utf-8"), hashlib.sha256).hexdigest()[:VISITOR_CODE_LEN]


def _prune(state: dict, t: float) -> None:
    """Forget visitors not seen for an hour, so the memory stays small."""
    active, slot_of, hour_of = state["active"], state["slot_of"], state["hour_of"]
    for key in [k for k, seen in active.items() if seen < t - HOUR_WINDOW_SECONDS]:
        active.pop(key, None)
        slot_of.pop(key, None)
        hour_of.pop(key, None)


def _count_visit(data: dict, code: str, slot: str, hour: str,
                 slot_of: dict, hour_of: dict) -> bool:
    changed = False
    if slot_of.get(code) != slot:
        data["slots"][slot] = int(data["slots"].get(slot, 0)) + 1
        slot_of[code] = slot
        changed = True
    if hour_of.get(code) != hour:
        data["hours"][hour] = int(data["hours"].get(hour, 0)) + 1
        hour_of[code] = hour
        changed = True
    return changed


def record(user_id=None, ip: str = "", user_agent: str = "", now=None) -> None:
    """Mark one visitor as active at ``now`` and keep the counts up to date."""
    t = _now(now)
    code = visitor_code(user_id, ip, user_agent)
    slot = slot_key(t)
    hour = hour_key(t)
    with _LOCK, _file_lock():
        state = _load_live()
        _prune(state, t)
        active, slot_of, hour_of = state["active"], state["slot_of"], state["hour_of"]
        data = _load()
        changed = _count_visit(data, code, slot, hour, slot_of, hour_of)
        active[code] = max(t, float(active.get(code, 0.0)))
        if changed:
            _save(data, t)
        _save_live(state, t)


def _live_counts(state: dict, t: float, current_slot: str, current_hour: str) -> dict:
    active = state["active"]
    return {
        "concurrent": sum(1 for seen in active.values() if seen >= t - WINDOW_SECONDS),
        "last_hour": sum(1 for seen in active.values() if seen >= t - HOUR_WINDOW_SECONDS),
        "slot": sum(1 for code in active if state["slot_of"].get(code) == current_slot),
        "hour": sum(1 for code in active if state["hour_of"].get(code) == current_hour),
    }


def _slot_rows(slots_map: dict, current_slot: str, slot_start: float) -> list:
    rows = []
    for back in range(SHOW_SLOTS - 1, -1, -1):
        key = slot_key(slot_start - back * SLOT_SECONDS)
        local = clock.to_detroit(key + ":00Z")
        rows.append({
            "start": key,
            "label": local.strftime("%H:%M") if local else key[11:],
            "date": local.strftime("%m-%d") if local else key[5:10],
            "users": int(slots_map.get(key, 0)),
            "current": key == current_slot,
        })
    return rows


def _hour_rows(hours_map: dict, current_hour: str, hour_start: float) -> list:
    rows = []
    for back in range(SHOW_HOURS - 1, -1, -1):
        key = hour_key(hour_start - back * HOUR_WINDOW_SECONDS)
        local = clock.to_detroit(key + ":00:00Z")
        rows.append({
            "hour": key,
            "label": local.strftime("%H:00") if local else key[11:] + ":00",
            "date": local.strftime("%m-%d") if local else key[5:10],
            "users": int(hours_map.get(key, 0)),
            "current": key == current_hour,
        })
    return rows


def _set_bars(rows: list) -> None:
    peak = max([row["users"] for row in rows] + [0])
    for row in rows:
        row["bar"] = round((row["users"] / peak * PERCENT) if peak else 0.0, PERCENT_DIGITS)


def _peak_slot(slots_map: dict, t: float) -> tuple[str, int]:
    day_ago = t - PEAK_WINDOW_SECONDS
    candidates = {key: int(count) for key, count in slots_map.items()
                  if (_parse_slot(key) or 0.0) > day_ago}
    peak_key = max(candidates, key=lambda key: (candidates[key], key))
    return peak_key, candidates[peak_key]


def summary(now=None) -> dict:
    """The live counts, the last 10-minute samples and the last hourly counts."""
    t = _now(now)
    current_slot = slot_key(t)
    current_hour = hour_key(t)
    with _LOCK, _file_lock():
        state = _load_live()
        _prune(state, t)
        counts = _live_counts(state, t, current_slot, current_hour)
        data = _load()
    slots_map = data["slots"]
    hours_map = data["hours"]
    # The slot and hour in progress show the live number when it is higher.
    slots_map[current_slot] = max(int(slots_map.get(current_slot, 0)), counts["slot"])
    hours_map[current_hour] = max(int(hours_map.get(current_hour, 0)), counts["hour"])
    slot_start = _parse_slot(current_slot) or t
    hour_start = _parse_hour(current_hour) or t
    slots = _slot_rows(slots_map, current_slot, slot_start)
    hours = _hour_rows(hours_map, current_hour, hour_start)
    _set_bars(slots)
    _set_bars(hours)
    peak_key, peak_users = _peak_slot(slots_map, t)
    peak_local = clock.to_detroit(peak_key + ":00Z")
    return {
        "concurrent": int(counts["concurrent"]),
        "last_hour": int(counts["last_hour"]),
        "window_minutes": WINDOW_SECONDS // 60,
        "hour_minutes": HOUR_WINDOW_SECONDS // 60,
        "slot_minutes": SLOT_SECONDS // 60,
        "slots": slots,
        "hours": hours,
        "peak_slot": {
            "start": peak_key,
            "label": peak_local.strftime("%H:%M") if peak_local else peak_key[11:],
            "date": peak_local.strftime("%m-%d") if peak_local else peak_key[5:10],
            "users": int(peak_users),
        },
        "current_slot": current_slot,
        "updated": clock.text(t, "%H:%M:%S"),
    }
