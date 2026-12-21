"""CardSight through the official ``cardsightai`` package, with a raw-HTTP fallback."""

from __future__ import annotations

import io
import json

TIMEOUT = 30
UPLOAD_NAME = "card.jpg"
UPLOAD_MIME = "image/jpeg"


class SdkDown(Exception):
    """No answer came back at all: the network failed or timed out."""


def have() -> bool:
    """True when the cardsightai package can be imported."""
    try:
        import cardsightai  # noqa: F401
    except Exception:
        return False
    return True


def _answer(resp) -> tuple:
    """Status code and decoded JSON object from a package response."""
    status = int(getattr(resp, "status_code", 0) or 0)
    body = getattr(resp, "content", b"") or b""
    data = {}
    if body:
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            data = {}
    return status, data if isinstance(data, dict) else {}


def _run(key: str, timeout: float, work):
    """Open one client, run one call, close it, and return (status, body)."""
    from cardsightai import CardSightAI

    try:
        with CardSightAI(api_key=key, timeout=float(timeout)) as client:
            return _answer(work(client))
    except SdkDown:
        raise
    except Exception as exc:  # every failure becomes one message
        status = getattr(exc, "status_code", None)
        if status:
            return int(status), {}
        raise SdkDown(str(exc) or type(exc).__name__) from exc


def _upload(image: bytes):
    """The picture as a named JPEG file upload."""
    from cardsightai.generated.card_sight_ai_api_client.models.file_upload_input import (
        FileUploadInput,
    )
    from cardsightai.generated.card_sight_ai_api_client.types import File

    return FileUploadInput(
        image=File(payload=io.BytesIO(image), file_name=UPLOAD_NAME, mime_type=UPLOAD_MIME)
    )


def identify_card(image: bytes, key: str, timeout: float = TIMEOUT) -> tuple:
    """POST /v1/identify/card with this photo."""
    body = _upload(image)
    return _run(key, timeout, lambda client: client.card_identification.identify_card_detailed(body=body))


def catalog_cards(key: str, timeout: float = TIMEOUT, **query) -> tuple:
    """GET /v1/catalog/cards: cards matching name, number and year."""
    return _run(key, timeout, lambda client: client.catalog.get_cards_detailed(**query))


def card_pricing(card_id: str, key: str, timeout: float = TIMEOUT, **query) -> tuple:
    """GET /v1/pricing/{card_id}: sales for every grade."""
    return _run(key, timeout,
                lambda client: client.pricing.get_card_pricing_detailed(card_id=card_id, **query))


def card_population(card_id: str, key: str, timeout: float = TIMEOUT, **query) -> tuple:
    """GET /v1/population/card/{card_id}: graded counts for every grade."""
    return _run(key, timeout,
                lambda client: client.population.get_card_population_detailed(
                    card_id=card_id, **query))


def set_population(set_id: str, key: str, timeout: float = TIMEOUT, **query) -> tuple:
    """GET /v1/population/set/{set_id}: graded counts for the whole set."""
    return _run(key, timeout,
                lambda client: client.population.get_set_population_detailed(
                    set_id=set_id, **query))
