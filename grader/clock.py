"""Detroit time for the site: displayed times and the daily free-card reset.

Stored timestamps stay in UTC. Pages show them in Detroit time, and a new
free-card day starts at midnight in Detroit.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

try:
    DETROIT = ZoneInfo("America/Detroit")
except Exception:  # no tz database: Detroit standard time
    DETROIT = timezone(timedelta(hours=-5), "Detroit")

UTC = timezone.utc
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def as_utc(value=None) -> datetime | None:
    """A UTC datetime from a timestamp, ISO text or datetime, or None."""
    if value is None:
        return datetime.now(UTC)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), UTC)
    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value or "").strip()
        if not text:
            return None
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def to_detroit(value=None) -> datetime | None:
    """The Detroit local datetime for a UTC timestamp, or None."""
    moment = as_utc(value)
    return moment.astimezone(DETROIT) if moment else None


def text(value=None, fmt: str = "%Y-%m-%d %H:%M") -> str:
    """Detroit time text for a timestamp, or an empty string."""
    moment = to_detroit(value)
    return moment.strftime(fmt) if moment else ""


def date(value=None) -> str:
    """Detroit date (YYYY-MM-DD) for a timestamp, or an empty string."""
    return text(value, "%Y-%m-%d")


def day(now=None) -> str:
    """The Detroit calendar day key (YYYY-MM-DD) for a UTC time."""
    moment = as_utc(now if now is not None else datetime.now(UTC))
    return moment.astimezone(DETROIT).strftime("%Y-%m-%d") if moment else ""
