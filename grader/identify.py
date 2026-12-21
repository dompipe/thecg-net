"""Read a trading card, and any slab-label grade, through CardSight."""

from __future__ import annotations

import io
import json
import os
import urllib.error
import urllib.request
import uuid

from PIL import Image, ImageOps

from . import scales, sdk

ENV = "CARDSIGHT_API_KEY"
KEY_FILE = "cardsight.key"
BASE = "https://api.cardsight.ai"
TIMEOUT = 30
MAX_BYTES = 20 * 1024 * 1024
MAX_MB = MAX_BYTES // (1024 * 1024)
MIN_SIDE = 1600
MAX_SIDE = 2400
RETRY_SCALE = 1.5
JPEG_QUALITY = 92
CANVAS_BG = (32, 35, 40)
MULTIPART_PREFIX = "----carder"
CARD_PATH = "/v1/identify/card"


class IdentifyError(Exception):
    """The card could not be identified, with a reason the page can show."""


def api_key() -> str:
    key = (os.environ.get(ENV) or "").strip()
    if key:
        return key
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        with open(os.path.join(root, KEY_FILE), encoding="utf-8") as fh:
            return fh.readline().strip()
    except OSError:
        return ""


def _to_rgb(picture: Image.Image) -> Image.Image:
    if picture.mode in ("RGBA", "LA", "P"):
        picture = picture.convert("RGBA")
        flat = Image.new("RGB", picture.size, CANVAS_BG)
        flat.paste(picture, mask=picture.split()[-1])
        return flat
    return picture.convert("RGB")


def _jpeg_bytes(picture: Image.Image) -> bytes:
    out = io.BytesIO()
    picture.save(out, format="JPEG", quality=JPEG_QUALITY)
    return out.getvalue()


def _scaled_to_range(picture: Image.Image) -> Image.Image:
    side = max(picture.size)
    if side < MIN_SIDE:
        target = MIN_SIDE
    elif side > MAX_SIDE:
        target = MAX_SIDE
    else:
        return picture
    scale = target / float(side)
    size = (max(1, round(picture.width * scale)), max(1, round(picture.height * scale)))
    return picture.resize(size, Image.LANCZOS)


def prepare(image: bytes) -> bytes:
    """Resize a photo into the range CardSight reads best and encode it as JPEG."""
    try:
        picture = Image.open(io.BytesIO(image))
        picture.load()
    except (OSError, ValueError):
        return image
    picture = _to_rgb(ImageOps.exif_transpose(picture))
    return _jpeg_bytes(_scaled_to_range(picture))


def spread(image: bytes, factor: float = RETRY_SCALE) -> bytes | None:
    """The same photo enlarged by ``factor`` on a matching canvas, or None if unreadable."""
    try:
        picture = Image.open(io.BytesIO(image))
        picture.load()
    except (OSError, ValueError):
        return None
    photo = ImageOps.exif_transpose(picture).convert("RGB")
    size = (max(1, round(photo.width * factor)), max(1, round(photo.height * factor)))
    return _jpeg_bytes(photo.resize(size, Image.LANCZOS))


def _sdk_error(status: int, body: dict) -> IdentifyError:
    if status == 401:
        return IdentifyError("the CardSight API key is not valid")
    if status == 429:
        return IdentifyError("the CardSight monthly limit is used up")
    detail = str(body.get("message") or body.get("error") or "").strip()
    return IdentifyError("CardSight answered %d%s" % (status, ": " + detail if detail else ""))


def _post_sdk(image: bytes, key: str, timeout: int) -> dict:
    try:
        status, body = sdk.identify_card(image, key, timeout)
    except sdk.SdkDown as exc:
        raise IdentifyError("CardSight could not be reached: %s" % exc)
    if status >= 400:
        raise _sdk_error(status, body if isinstance(body, dict) else {})
    return body


def _multipart_body(image: bytes) -> tuple[bytes, str]:
    boundary = MULTIPART_PREFIX + uuid.uuid4().hex
    head = (
        "--%s\r\n"
        "Content-Disposition: form-data; name=\"image\"; filename=\"card.jpg\"\r\n"
        "Content-Type: image/jpeg\r\n\r\n" % boundary
    ).encode()
    return head + image + ("\r\n--%s--\r\n" % boundary).encode(), boundary


def _http_detail(exc: urllib.error.HTTPError) -> str:
    try:
        parsed = json.loads(exc.read())
    except (ValueError, AttributeError, OSError):
        return ""
    return str(parsed.get("message") or "") if isinstance(parsed, dict) else ""


def _raise_http_error(exc: urllib.error.HTTPError) -> IdentifyError:
    if exc.code == 401:
        return IdentifyError("the CardSight API key is not valid")
    if exc.code == 429:
        return IdentifyError("the CardSight monthly limit is used up")
    detail = _http_detail(exc)
    return IdentifyError("CardSight answered %d%s" % (exc.code, ": " + detail if detail else ""))


def _post_http(image: bytes, key: str, timeout: int) -> dict:
    body, boundary = _multipart_body(image)
    req = urllib.request.Request(
        BASE + CARD_PATH,
        data=body,
        headers={
            "X-API-Key": key,
            "Content-Type": "multipart/form-data; boundary=%s" % boundary,
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        raise _raise_http_error(exc)
    except (urllib.error.URLError, OSError) as exc:
        raise IdentifyError("CardSight could not be reached: %s" % exc)
    except ValueError:
        raise IdentifyError("CardSight sent an answer the app could not read")


def _post(image: bytes, key: str, timeout: int = TIMEOUT) -> dict:
    """POST /v1/identify/card using the SDK when installed, else raw HTTP."""
    if len(image) > MAX_BYTES:
        raise IdentifyError("the photo is larger than %d MB, so it cannot be identified" % MAX_MB)
    if sdk.have():
        return _post_sdk(image, key, timeout)
    return _post_http(image, key, timeout)


def _slab_designation(grading: dict, company: str, value: str) -> str:
    """Black Label or Pristine when a BGS slab label shows the tier."""
    if company.strip().upper() not in ("BGS", "BECKETT", "BECKETT GRADING SERVICES"):
        return ""
    told = scales.label_tier_designation(grading.get("labelTier"))
    if told:
        return told
    if str(value or "").strip() != "10":
        return ""
    sub = grading.get("subgrades")
    if not isinstance(sub, dict):
        return ""
    subs = {str(k): v for k, v in sub.items() if v not in (None, "")}
    try:
        return scales.bgs_designation(subs)
    except (TypeError, ValueError):
        return ""


def _grade(grading: dict) -> dict:
    """The grade printed on the slab label."""
    company = (grading.get("company") or {}).get("name") or ""
    grade = grading.get("grade") or {}
    value = str(grade.get("value") or "").strip()
    condition = str(grade.get("condition") or "").strip()
    sub = grading.get("subgrades") or {}
    score = grading.get("gradeScore") or {}
    auto = grading.get("autoGrade") or {}
    qualifier = grading.get("qualifier") or {}
    return {
        "company": company,
        "grade": value,
        "condition": condition,
        "label": " ".join(p for p in (company, value, condition) if p),
        "subgrades": {k: str(v) for k, v in sub.items() if v},
        "score": str(score.get("value") or ""),
        "score_scale": str(score.get("scale") or ""),
        "auto_grade": str(auto.get("value") or ""),
        "qualifier": str(qualifier.get("value") or qualifier.get("name") or ""),
        "cert": str(grading.get("certNumber") or ""),
        "label_tier": str(grading.get("labelTier") or ""),
        "designation": _slab_designation(grading, company, value),
        "confidence": str(grading.get("confidence") or ""),
    }


def _detections(answer: dict) -> tuple[list, list]:
    """All detection dicts, and the ones that carry a card."""
    detections = [d for d in answer.get("detections") or [] if isinstance(d, dict)]
    return detections, [d for d in detections if d.get("card")]


def _card_fields(card: dict) -> dict:
    return {
        "name": card.get("name") or "",
        "number": card.get("number") or "",
        "set": card.get("setName") or "",
        "release": card.get("releaseName") or "",
        "year": card.get("year") or "",
        "maker": card.get("manufacturer") or "",
        "segment": card.get("segment") or "",
        "attributes": card.get("attributes") or [],
    }


def _shape(answer: dict, detections: list, named: list) -> dict:
    """Read the card and grading fields from the best detection."""
    candidates = named or detections
    if not candidates:
        raise IdentifyError("no card was found in the photo")
    best = max(candidates, key=lambda d: d.get("zIndex", 0))
    card = best.get("card") or {}
    grading = best.get("grading") or {}
    if not named and not grading:
        raise IdentifyError("a card was found but CardSight could not name it. "
                            "A sharper photo, or one of the whole card, may work.")
    return {
        "confidence": best.get("confidence") or "",
        "card": _card_fields(card),
        "grading": _grade(grading) if grading else None,
        "detected": answer.get("detectedCount"),
        "identified": answer.get("identifiedCount"),
    }


def _shots(image: bytes, crop: bytes | None) -> list:
    photo = prepare(image)
    shots = []
    if crop:
        card_copy = prepare(crop)
        if card_copy != photo:
            shots.append(card_copy)
    shots.append(photo)
    return shots


def _try_named(shot: bytes, key: str, timeout: int, tried: list):
    answer = _post(shot, key, timeout)
    detections, named = _detections(answer)
    if named:
        return _shape(answer, detections, named)
    tried.append((answer, detections))
    return None


def _retry_larger(shot: bytes, key: str, timeout: int, tried: list):
    bigger = spread(shot, RETRY_SCALE)
    if bigger is None:
        return None
    answer = _post(bigger, key, timeout)
    detections, named = _detections(answer)
    if named:
        return _shape(answer, detections, named)
    tried.append((answer, detections))
    return None


def _best_unnamed(tried: list) -> dict:
    answer, detections = max(tried, key=lambda row: len(row[1]))
    return _shape(answer, detections, [])


def read(image: bytes, key: str | None = None, timeout: int = TIMEOUT,
         crop: bytes | None = None) -> dict:
    """Identify the card in this photo; try the straight crop before the whole photo."""
    key = key or api_key()
    if not key:
        raise IdentifyError("no CardSight API key is set on the server")
    if len(image) > MAX_BYTES:
        raise IdentifyError("the photo is larger than %d MB, so it cannot be identified" % MAX_MB)
    if crop and len(crop) > MAX_BYTES:
        crop = None
    shots = _shots(image, crop)
    tried = []
    for shot in shots:
        found = _try_named(shot, key, timeout, tried)
        if found is not None:
            return found
    found = _retry_larger(shots[0], key, timeout, tried)
    if found is not None:
        return found
    if any(detections for _, detections in tried):
        return _best_unnamed(tried)
    if any(answer.get("detectedCount") for answer, _ in tried):
        raise IdentifyError("a card was found but CardSight could not name it. "
                            "A sharper photo, or one of the whole card, may work.")
    raise IdentifyError("no card was found in the photo")
