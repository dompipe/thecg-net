"""PSA slab certificate lookup through the PSA Public API."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 15
PSA_BASE = "https://api.psacard.com/publicapi"
PSA_CERT_PAGE = "https://www.psacard.com/cert/%s"
USER_AGENT = "TCGCardGrader/1.0"
_CERT_RE = re.compile(r"^[A-Za-z0-9]{4,24}$")
_FIELD_MAX = 120


class SlabError(Exception):
    """A slab lookup did not give a card."""


class SlabConfigError(SlabError):
    """The lookup key is not set on the server."""


class SlabNotFound(SlabError):
    """No certification matches that number."""


def _clean_grader(value) -> str:
    grader = str(value or "").strip().upper()
    if grader != "PSA":
        raise SlabError("slab lookup is only for PSA. Choose PSA.")
    return grader


def _clean_cert(value) -> str:
    cert = "".join(str(value or "").split())
    if not _CERT_RE.match(cert):
        raise SlabError("enter a cert number with 4 to 24 letters or digits")
    return cert


def _token() -> str:
    return (os.environ.get("PSA_API_TOKEN") or "").strip()


def configured(grader: str = "PSA") -> bool:
    if str(grader or "").strip().upper() != "PSA":
        return False
    return bool(_token())


def _api_base() -> str:
    return ((os.environ.get("PSA_API_BASE") or "").strip() or PSA_BASE).rstrip("/")


def _http_failure(exc: urllib.error.HTTPError) -> SlabError:
    if exc.code == 404:
        return SlabNotFound("No slab was found for that cert number.")
    if exc.code in (401, 403):
        return SlabConfigError("PSA lookup is not available right now.")
    return SlabError("PSA lookup failed. Try again later.")


def _get_json(url: str, token: str) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "Authorization": "Bearer " + token,
            "User-Agent": USER_AGENT,
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as answer:
            raw = answer.read().decode("utf-8") or "{}"
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
    except urllib.error.HTTPError as exc:
        raise _http_failure(exc) from None
    except (urllib.error.URLError, OSError, ValueError):
        raise SlabError("PSA lookup failed. Try again later.") from None


def _clean(value, limit: int = _FIELD_MAX) -> str:
    return " ".join(str(value or "").split())[:limit]


def _cert_model(data: dict, cert: str) -> dict:
    model = data.get("PSACert") if isinstance(data.get("PSACert"), dict) else None
    if data.get("IsValidRequest") is False or not model:
        raise SlabNotFound("No PSA slab was found for cert %s." % cert)
    return model


def _slab_fields(model: dict, cert: str) -> dict:
    brand = _clean(model.get("Brand"), 80)
    variety = _clean(model.get("Variety"), 100)
    return {
        "ok": True,
        "grader": "PSA",
        "cert": _clean(model.get("CertNumber") or cert, 24),
        "name": _clean(model.get("Subject"), 120),
        "year": _clean(model.get("YearIssued") or model.get("Year"), 20),
        "maker": brand,
        "set": " ".join(part for part in (brand, variety) if part),
        "number": _clean(model.get("CardNumber"), 40),
        "grade": _clean(model.get("CardGrade"), 20),
        "auto_grade": _clean(model.get("AutographGrade"), 20),
        "category": _clean(model.get("Category"), 60),
        "label_type": _clean(model.get("LabelType"), 40),
        "attributes": _clean(model.get("CardAttributes"), 120),
        "population": model.get("TotalPopulation"),
        "population_higher": model.get("PopulationHigher"),
        "image_url": str(model.get("ImageURL") or "")[:500],
        "source": "PSA",
        "lookup_url": PSA_CERT_PAGE % urllib.parse.quote(cert),
    }


def lookup(grader_value, cert_value) -> dict:
    """Look up one PSA slab cert. Returns a normalized card or raises SlabError."""
    _clean_grader(grader_value)
    cert = _clean_cert(cert_value)
    token = _token()
    if not token:
        raise SlabConfigError("PSA lookup is not set up.")
    if not cert.isdigit():
        raise SlabError("PSA cert numbers are digits only.")
    url = "%s/cert/GetByCertNumber/%s" % (_api_base(), urllib.parse.quote(cert))
    data = _get_json(url, token)
    return _slab_fields(_cert_model(data, cert), cert)
