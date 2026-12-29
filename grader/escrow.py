"""Held PayPal money for card sales.

The seller marks the card shipped. The money stays held for 3 days. After
that, the site releases it to the seller through PayPal Referenced Payouts.
A buyer problem report stops the release until the moderation team resolves it.
"""

from __future__ import annotations

import threading
from datetime import timedelta

from . import clock, paypal, sellers

RELEASE_DELAY_SECONDS = 3 * 24 * 60 * 60
RELEASE_RETRY_SECONDS = 60 * 60
STATE_WAITING = "waiting"
STATE_HELD = "held"
STATE_RELEASED = "released"
STATE_REFUNDED = "refunded"
_RELEASE_LOCK = threading.Lock()


def _now(now=None):
    moment = clock.as_utc(now if now is not None else None)
    return moment


def _stamp(now=None) -> str:
    return _now(now).strftime(clock.STAMP_FORMAT)


def is_held(sale: dict) -> bool:
    """True when this sale has money held by PayPal delayed disbursement."""
    if not isinstance(sale, dict):
        return False
    mode = str(sale.get("disbursement_mode") or "").upper()
    held = bool(sale.get("escrow")) or mode == "DELAYED"
    return held and bool(str(sale.get("capture_id") or "").strip())


def is_refunded(sale: dict) -> bool:
    """True when the seller refunded this sale through PayPal."""
    if not isinstance(sale, dict):
        return False
    return bool(str(sale.get("refund_id") or "").strip()
                or str(sale.get("refunded_at") or "").strip()
                or str(sale.get("release_status") or "") == STATE_REFUNDED)


def mark_shipped(order_id: str, now=None) -> tuple[dict | None, bool]:
    """Record shipping. Returns (sale, changed)."""
    sale = sellers.read_sale(order_id)
    if not sale:
        return None, False
    if is_refunded(sale):
        return sale, False
    if sale.get("shipped_at"):
        return sale, False
    moment = _now(now)
    changes = {"shipped_at": moment.strftime(clock.STAMP_FORMAT)}
    if is_held(sale):
        state = str(sale.get("release_status") or "")
        if state not in (STATE_HELD, STATE_RELEASED):
            state = STATE_WAITING
            changes["release_status"] = state
            changes["release_due_at"] = (moment + timedelta(
                seconds=RELEASE_DELAY_SECONDS)).strftime(clock.STAMP_FORMAT)
    return sellers.update_sale(order_id, changes), True


def hold_for_problem(order_id: str, complaint_id: str = "", now=None) -> dict | None:
    """Stop the release when the buyer reports a problem."""
    sale = sellers.read_sale(order_id)
    if not sale or not is_held(sale):
        return sale
    if is_refunded(sale):
        return sale
    if str(sale.get("release_status") or "") == STATE_RELEASED:
        return sale
    changes = {
        "release_status": STATE_HELD,
        "problem_at": _stamp(now),
    }
    if complaint_id:
        changes["problem_complaint_id"] = str(complaint_id)
    return sellers.update_sale(order_id, changes)


def status_for(sale: dict, now=None) -> dict:
    """View fields for the held-funds status of one sale."""
    if not isinstance(sale, dict) or not sale:
        return {}
    refunded = is_refunded(sale)
    if not is_held(sale):
        if refunded:
            return {
                "held": False, "state": STATE_REFUNDED, "label": "Refunded",
                "detail": "The seller refunded the buyer through PayPal.",
                "can_ship": False, "shipped": bool(sale.get("shipped_at")),
                "refunded": True,
                "refund_text": clock.text(clock.as_utc(sale.get("refunded_at")))
                               if sale.get("refunded_at") else "",
            }
        return {
            "held": False, "state": "instant", "label": "Paid directly",
            "detail": "The seller got the payment directly. No money is held.",
            "can_ship": False, "shipped": bool(sale.get("shipped_at")),
        }
    moment = _now(now)
    if refunded:
        refunded_at = (clock.as_utc(sale.get("refunded_at"))
                       if sale.get("refunded_at") else None)
        return {
            "held": True, "state": STATE_REFUNDED, "label": "Refunded",
            "detail": "The seller refunded the buyer through PayPal. The site will not release this payment.",
            "can_ship": False, "shipped": bool(sale.get("shipped_at")),
            "shipped_text": (clock.text(clock.as_utc(sale.get("shipped_at")))
                             if sale.get("shipped_at") else ""),
            "due_text": "", "due_passed": False, "released_text": "",
            "problem_text": "", "error": "", "refunded": True,
            "refund_text": clock.text(refunded_at) if refunded_at else "",
        }
    state = str(sale.get("release_status") or STATE_WAITING)
    if state not in (STATE_WAITING, STATE_HELD, STATE_RELEASED):
        state = STATE_WAITING
    shipped = clock.as_utc(sale.get("shipped_at")) if sale.get("shipped_at") else None
    due = clock.as_utc(sale.get("release_due_at")) if sale.get("release_due_at") else None
    released = clock.as_utc(sale.get("released_at")) if sale.get("released_at") else None
    problem = clock.as_utc(sale.get("problem_at")) if sale.get("problem_at") else None
    due_passed = bool(due and moment >= due)
    can_ship = bool(state == STATE_WAITING and not shipped)
    if state == STATE_RELEASED:
        label = "Released"
        detail = "The site released the money to the seller."
        if released:
            detail += " Released %s (Detroit time)." % clock.text(released)
    elif state == STATE_HELD:
        label = "On hold"
        detail = "The buyer reported a problem. The money will not release while the team reviews it."
        if problem:
            detail += " Report date: %s (Detroit time)." % clock.date(problem)
    elif not shipped:
        label = "Held"
        detail = "The seller has not marked the card shipped yet."
    elif due_passed:
        label = "Release due"
        detail = "The 3-day wait is over. The site will release the money to the seller."
    else:
        label = "Held until delivery"
        detail = "The seller marked the card shipped. The site releases the money 3 days later if the buyer does not report a problem."
        if due:
            detail += " Release date: %s (Detroit time)." % clock.text(due)
    return {
        "held": True,
        "state": state,
        "label": label,
        "detail": detail,
        "can_ship": can_ship,
        "shipped": bool(shipped),
        "shipped_text": clock.text(shipped) if shipped else "",
        "due_text": clock.text(due) if due else "",
        "due_passed": due_passed,
        "released_text": clock.text(released) if released else "",
        "problem_text": clock.text(problem) if problem else "",
        "error": str(sale.get("release_error") or ""),
    }


def release_due(now=None, release_func=None, max_attempts: int = 20) -> dict:
    """Release every held sale whose 3-day wait is over and has no problem hold."""
    with _RELEASE_LOCK:
        return _release_due_locked(now=now, release_func=release_func,
                                   max_attempts=max_attempts)


def _release_due_locked(now=None, release_func=None, max_attempts: int = 20) -> dict:
    moment = _now(now)
    do_release = release_func or paypal.release_funds
    outcome = {"released": [], "failed": []}
    attempts = 0
    for sale in sellers.list_sales(limit=sellers.SALES_SCAN_LIMIT):
        if not is_held(sale) or is_refunded(sale):
            continue
        if str(sale.get("release_status") or STATE_WAITING) != STATE_WAITING:
            continue
        due = clock.as_utc(sale.get("release_due_at")) if sale.get("release_due_at") else None
        if not due or moment < due:
            continue
        last_try = (clock.as_utc(sale.get("release_last_try"))
                    if sale.get("release_last_try") else None)
        if last_try and (moment - last_try).total_seconds() < RELEASE_RETRY_SECONDS:
            continue
        order_id = str(sale.get("order_id") or "")
        capture_id = str(sale.get("capture_id") or "").strip()
        if not order_id or not capture_id:
            continue
        if attempts >= max_attempts:
            break
        attempts += 1
        try:
            payout = do_release(capture_id)
        except Exception as exc:
            outcome["failed"].append((order_id, str(exc)))
            try:
                sellers.update_sale(order_id, {
                    "release_last_try": moment.strftime(clock.STAMP_FORMAT),
                    "release_error": str(exc)[:240],
                })
            except OSError:
                pass
            continue
        payout = payout if isinstance(payout, dict) else {}
        payout_id = str(payout.get("payout_item_id")
                        or payout.get("transaction_id")
                        or payout.get("payout_batch_id") or "")
        sellers.update_sale(order_id, {
            "release_status": STATE_RELEASED,
            "released_at": moment.strftime(clock.STAMP_FORMAT),
            "release_payout_id": payout_id,
            "release_error": "",
        })
        outcome["released"].append(order_id)
    return outcome


def refund_sale(order_id: str, now=None, refund_func=None, note: str = "") -> tuple[dict | None, bool]:
    """Refund one captured sale through PayPal and stop its release."""
    sale = sellers.read_sale(order_id)
    if not sale:
        return None, False
    if is_refunded(sale):
        return sale, False
    capture_id = str(sale.get("capture_id") or "").strip()
    if not capture_id:
        raise ValueError("sale has no capture id")
    do_refund = refund_func or paypal.refund_capture
    answer = do_refund(capture_id, note_to_payer=note)
    answer = answer if isinstance(answer, dict) else {}
    refund_id = str(answer.get("id") or answer.get("refund_id") or "")
    status = str(answer.get("status") or "COMPLETED").upper()[:30]
    if not refund_id and status != "COMPLETED":
        raise paypal.PayPalError("PayPal did not return the refund result")
    amount = answer.get("amount") if isinstance(answer.get("amount"), dict) else {}
    stamp = _stamp(now)
    changes = {
        "refund_id": refund_id,
        "refund_status": status,
        "refunded_at": stamp,
        "refund_amount": str(amount.get("value") or sale.get("amount") or ""),
        "refund_debug_id": paypal.last_debug_id(),
        "release_status": STATE_REFUNDED,
        "release_error": "",
    }
    return sellers.update_sale(order_id, changes), True
