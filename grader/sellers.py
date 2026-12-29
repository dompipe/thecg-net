"""The $10 month pass, legacy seller months and pending PayPal orders."""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from . import accounts

PLAN_PRICE_USD = "10.00"
PLAN_PRICE_CENTS = 1000
PLAN_DAYS = 30
# Compatibility aliases used by callers and old records.
SELLER_FEE_USD = PLAN_PRICE_USD
SELLER_FEE_CENTS = PLAN_PRICE_CENTS
PASS_PRICE_USD = PLAN_PRICE_USD
PASS_DAYS = PLAN_DAYS
# Legacy $5 minute block, kept to finish orders opened before the price change.
LEGACY_MINUTES_PRICE_USD = "5.00"
LEGACY_MINUTES_SECONDS = 100 * 60
ORDER_MAX_AGE = 24 * 60 * 60  # seconds
SALES_LIMIT = 100
SALES_SCAN_LIMIT = 1000
_ORDER_ID_MIN = 6
_ORDER_ID_MAX = 80
_ORDER_ID = re.compile(r"^[A-Za-z0-9_-]{%d,%d}$" % (_ORDER_ID_MIN, _ORDER_ID_MAX))


def _month(now=None) -> str:
    now = now or datetime.now(timezone.utc)
    return now.strftime("%Y-%m")


def _now_text() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _folder(name: str) -> Path:
    path = accounts.root() / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def folder() -> Path:
    return _folder("sellers")


def key(user_id: str) -> str:
    return accounts.key(user_id)


def path(user_id: str) -> Path:
    return folder() / (key(user_id) + ".json")


def _read_json(target: Path) -> dict:
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(target: Path, data: dict) -> None:
    temp = target.with_name(target.name + ".%d.tmp" % os.getpid())
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temp, target)


def _valid_order_id(order_id: str) -> bool:
    return bool(_ORDER_ID.match(str(order_id or "")))


def _limit(value, default: int) -> int:
    try:
        return max(1, int(value or default))
    except (TypeError, ValueError):
        return default


def read(user_id: str) -> dict:
    return _read_json(path(user_id))


def month_paid(user, now=None) -> bool:
    """True when a legacy or manual seller month is paid for this UTC month."""
    user_id = user.get("id") if isinstance(user, dict) else user
    data = read(str(user_id or ""))
    return str(data.get("month") or "") == _month(now)


def is_paid(user, now=None) -> bool:
    """True when selling is unlocked: owner, active month pass or paid month."""
    if month_paid(user, now):
        return True
    if not (isinstance(user, dict) and user.get("id")):
        return False
    try:
        from . import usage
        return usage.is_unlimited(user) or usage.pass_active(user, now)
    except Exception:
        return False


def _valid_key(user_key: str) -> bool:
    return len(user_key) == 32 and all(ch in "0123456789abcdef" for ch in user_key)


def mark_paid_key(user_key: str, order_id: str = "manual", now=None) -> dict:
    """Mark the current month paid for one account hash (owner tool/fallback)."""
    user_key = str(user_key or "")
    if not _valid_key(user_key):
        raise ValueError("bad user key")
    data = {
        "month": _month(now),
        "paid_at": _now_text(),
        "order_id": str(order_id or "")[:_ORDER_ID_MAX],
    }
    _write_json(folder() / (user_key + ".json"), data)
    return status_key(user_key, now)


def mark_paid(user: dict, order_id: str, now=None) -> dict:
    return mark_paid_key(key((user or {}).get("id")), order_id, now)


def revoke_month(user_key: str) -> bool:
    """Remove the legacy paid seller month of one account key."""
    user_key = str(user_key or "")
    if not _valid_key(user_key):
        return False
    target = folder() / (user_key + ".json")
    data = _read_json(target)
    if not data.get("month"):
        return False
    data["month"] = ""
    data["revoked_at"] = _now_text()
    _write_json(target, data)
    return True


def _month_record(user_key: str) -> dict:
    if not _valid_key(user_key):
        return {}
    return _read_json(folder() / (user_key + ".json"))


def status_key(user_key: str, now=None) -> dict:
    month = _month(now)
    user_key = str(user_key or "")
    data = _month_record(user_key)
    paid = str(data.get("month") or "") == month
    return {
        "paid": paid,
        "month": month,
        "fee_usd": SELLER_FEE_USD,
        "fee_cents": SELLER_FEE_CENTS,
        "paid_at": data.get("paid_at") if paid else "",
    }


def _apply_pass(status: dict, user: dict, now) -> dict:
    from . import usage
    if usage.is_unlimited(user):
        status["owner"] = True
        status["paid"] = True
    end = usage.pass_end(user, now)
    if end:
        status["plan_active"] = True
        status["paid"] = True
        status["until"] = end.strftime("%Y-%m-%dT%H:%M:%SZ")
    return status


def status(user, now=None) -> dict:
    """Selling status for the page: owner, month pass, legacy month paid."""
    user_id = (user or {}).get("id") if isinstance(user, dict) else None
    data = status_key(key(str(user_id or "")), now)
    data["month_paid"] = bool(data["paid"])
    data["plan_active"] = False
    data["owner"] = False
    data["until"] = ""
    if user_id:
        try:
            _apply_pass(data, user, now)
        except Exception:
            pass
    return data


def orders_folder() -> Path:
    return _folder("orders")


def _order_path(order_id: str) -> Path:
    return orders_folder() / (order_id + ".json")


def save_order(order: dict) -> dict:
    order_id = str(order.get("order_id") or "")
    if not _valid_order_id(order_id):
        raise ValueError("bad order id")
    data = dict(order)
    data["created"] = time.time()
    _write_json(_order_path(order_id), data)
    return data


def read_order(order_id: str) -> dict | None:
    order_id = str(order_id or "")
    if not _valid_order_id(order_id):
        return None
    data = _read_json(_order_path(order_id))
    if not data:
        return None
    try:
        created = float(data.get("created") or 0.0)
    except (TypeError, ValueError):
        return None
    if time.time() - created > ORDER_MAX_AGE:
        return None
    return data


def delete_order(order_id: str) -> None:
    order_id = str(order_id or "")
    if not _valid_order_id(order_id):
        return
    try:
        _order_path(order_id).unlink()
    except OSError:
        pass


def sales_folder() -> Path:
    return _folder("sales")


def save_sale(order_id: str, sale: dict) -> dict:
    """Keep a record of one paid card sale."""
    order_id = str(order_id or "")
    if not _valid_order_id(order_id):
        raise ValueError("bad order id")
    data = dict(sale)
    data["order_id"] = order_id
    _write_json(sales_folder() / (order_id + ".json"), data)
    return data


def read_sale(order_id: str) -> dict | None:
    order_id = str(order_id or "")
    if not _valid_order_id(order_id):
        return None
    try:
        data = json.loads((sales_folder() / (order_id + ".json")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def update_sale(order_id: str, changes: dict) -> dict | None:
    """Change fields on one paid card sale record, or return None."""
    order_id = str(order_id or "")
    if not _valid_order_id(order_id) or not isinstance(changes, dict):
        return None
    sale = read_sale(order_id)
    if not sale:
        return None
    sale.update(changes)
    sale["order_id"] = order_id
    _write_json(sales_folder() / (order_id + ".json"), sale)
    return sale


def _sale_row(target: Path) -> dict | None:
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def list_sales(limit: int = 100) -> list:
    """Paid card sale records, newest first."""
    rows = []
    try:
        targets = sorted(sales_folder().glob("*.json"), reverse=True)
    except OSError:
        return []
    for target in targets:
        row = _sale_row(target)
        if row:
            rows.append(row)
    rows.sort(key=lambda row: str(row.get("paid_at") or ""), reverse=True)
    return rows[:_limit(limit, SALES_LIMIT)]


def _sale_matches(sale: dict, seller_key: str, buyer_key: str) -> bool:
    if seller_key and sale.get("seller_key") != seller_key:
        return False
    if buyer_key and sale.get("buyer_key") != buyer_key:
        return False
    return True


def sales_for(seller_key: str = "", buyer_key: str = "", limit: int = 5) -> list:
    """Paid card sales for one seller hash or one buyer hash."""
    wanted = _limit(limit, 5)
    rows = []
    for sale in list_sales(limit=SALES_SCAN_LIMIT):
        if not _sale_matches(sale, seller_key, buyer_key):
            continue
        rows.append(sale)
        if len(rows) >= wanted:
            break
    return rows
