"""First-party aggregate site analytics, one JSON file per UTC day."""

from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import accounts

_LOCK = threading.Lock()
_EVENT_RE = re.compile(r"^[a-z0-9_]{1,40}$")
# Pages that are not counted as views: assets, callbacks and the count pages.
_SKIP_PREFIXES = (
    "/static/", "/api/", "/auth/", "/paypal/", "/my-photo/",
    "/trade/photo/", "/favicon", "/analytics", "/users",
    "/cgstore/img/", "/wanted/image/", "/sw.js", "/manifest.webmanifest",
    "/robots.txt", "/sitemap.xml", "/BingSiteAuth.xml", "/forms/sample.pdf",
)

DEFAULT_DAYS = 30
MIN_DAYS = 1
MAX_DAYS = 90
MAX_KEY_LEN = 90
MAX_PATH_LEN = 90
TOP_PAGES = 12
PERCENT = 100.0
PERCENT_DIGITS = 1
DAY_FORMAT = "%Y-%m-%d"


def _now(now=None) -> datetime:
    if isinstance(now, datetime):
        return now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def folder() -> Path:
    path = accounts.root() / "analytics"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _day_path(day: str) -> Path:
    return folder() / (day + ".json")


def clean_path(value) -> str:
    """A page path without its query string, or empty for paths we do not count."""
    text = str(value or "/").split("?", 1)[0].split("#", 1)[0]
    if not text.startswith("/") or len(text) > MAX_PATH_LEN:
        return ""
    if any(text.startswith(prefix) for prefix in _SKIP_PREFIXES):
        return ""
    if text.startswith("/trade/card/"):
        return "/trade/card (card detail)"
    if text.startswith("/banner/"):
        # An invite token must never be written into the analytics files.
        return "/banner (store banner)"
    return text


def _empty(day: str) -> dict:
    return {"date": day, "pages": {}, "events": {}}


def _clean_bucket(bucket) -> dict:
    out = {}
    if not isinstance(bucket, dict):
        return out
    for key, value in bucket.items():
        if not isinstance(key, str) or len(key) > MAX_KEY_LEN:
            continue
        try:
            count = int(value)
        except (TypeError, ValueError):
            continue
        if count > 0:
            out[key] = count
    return out


def _read_day(day: str) -> dict:
    try:
        raw = json.loads(_day_path(day).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    data = _empty(day)
    if not isinstance(raw, dict):
        return data
    for section in ("pages", "events"):
        data[section] = _clean_bucket(raw.get(section))
    return data


def _write_day(day: str, data: dict) -> None:
    target = _day_path(day)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temp, target)


def _bump(day: str, section: str, key: str, amount: int = 1) -> None:
    with _LOCK:
        data = _read_day(day)
        data[section][key] = int(data[section].get(key) or 0) + int(amount)
        _write_day(day, data)


def record_page(path, now=None) -> None:
    """Count one page view by its path. Other paths are ignored."""
    key = clean_path(path)
    if not key:
        return
    _bump(_now(now).strftime(DAY_FORMAT), "pages", key)


def record_event(name: str, now=None) -> None:
    """Count one named action (fixed short name only)."""
    key = str(name or "").strip().lower()
    if not _EVENT_RE.match(key):
        return
    _bump(_now(now).strftime(DAY_FORMAT), "events", key)


def _window_days(days) -> int:
    try:
        value = int(days)
    except (TypeError, ValueError):
        value = DEFAULT_DAYS
    return max(MIN_DAYS, min(MAX_DAYS, value))


def _add_counts(page_totals: dict, event_totals: dict, data: dict) -> None:
    for key, count in data["pages"].items():
        page_totals[key] = page_totals.get(key, 0) + count
    for key, count in data["events"].items():
        event_totals[key] = event_totals.get(key, 0) + count


def _day_row(day: str, data: dict) -> dict:
    return {
        "date": day,
        "views": sum(data["pages"].values()),
        "events": sum(data["events"].values()),
        "pages": data["pages"],
        "events_map": data["events"],
    }


def _collect_days(today: datetime, days: int):
    page_totals: dict = {}
    event_totals: dict = {}
    daily = []
    with _LOCK:
        for offset in range(days - 1, -1, -1):
            day = (today - timedelta(days=offset)).strftime(DAY_FORMAT)
            data = _read_day(day)
            _add_counts(page_totals, event_totals, data)
            daily.append(_day_row(day, data))
    return daily, page_totals, event_totals


def _add_bars(rows: list) -> None:
    peak = max([row["views"] for row in rows] or [0])
    for row in rows:
        row["bar"] = round((row["views"] / peak * PERCENT) if peak else 0.0, PERCENT_DIGITS)


def _shares(counts: list, total_views: int) -> list:
    """Shares in tenths of a percent that add up to 100.0 (largest remainder)."""
    if not counts or not total_views:
        return [0.0 for _count in counts]
    exact = [count * 10 ** PERCENT_DIGITS * 100 / total_views for count in counts]
    tenths = [int(value) for value in exact]
    left = int(round(PERCENT * 10 ** PERCENT_DIGITS)) - sum(tenths)
    order = sorted(range(len(counts)), key=lambda index: (-(exact[index] - tenths[index]), index))
    for index in order[:max(0, left)]:
        tenths[index] += 1
    return [round(value / 10 ** PERCENT_DIGITS, PERCENT_DIGITS) for value in tenths]


def _top_pages(page_totals: dict, total_views: int) -> list:
    ordered = sorted(page_totals.items(), key=lambda item: (-item[1], item[0]))
    shown = ordered[:TOP_PAGES]
    counts = [count for _key, count in shown]
    other = total_views - sum(counts)
    if other > 0:
        shown = list(shown) + [("All other pages", other)]
        counts.append(other)
    shares = _shares(counts, total_views)
    rows = []
    for index, (key, count) in enumerate(shown):
        row = {"path": key, "views": count, "share": shares[index]}
        if key == "All other pages" and other > 0:
            row["other"] = True
        rows.append(row)
    return rows


def _event_rows(event_totals: dict) -> list:
    ordered = sorted(event_totals.items(), key=lambda item: (-item[1], item[0]))
    return [{"name": key, "count": count} for key, count in ordered]


def summary(days: int = DEFAULT_DAYS, now=None) -> dict:
    """Totals, top pages and a per-day series for the last ``days`` days."""
    today = _now(now)
    days = _window_days(days)
    daily, page_totals, event_totals = _collect_days(today, days)
    total_views = sum(row["views"] for row in daily)
    total_events = sum(row["events"] for row in daily)
    _add_bars(daily)
    last = daily[-1] if daily else {"views": 0, "events": 0}
    return {
        "days": days,
        "today": today.strftime(DAY_FORMAT),
        "total_views": total_views,
        "total_events": total_events,
        "today_views": last["views"],
        "today_events": last["events"],
        "daily": daily,
        "top_pages": _top_pages(page_totals, total_views),
        "events": _event_rows(event_totals),
    }
