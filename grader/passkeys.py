"""Passkey sign-in and account creation with WebAuthn (py_webauthn)."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
from pathlib import Path

from . import accounts

RP_NAME = "TCG Card Grader"
HEX_KEY_CHARS = 32       # characters in a passkey file hash
PASSKEY_ID_PREFIX = "pk-"
TRANSPORT_CAP = 8        # transports stored per passkey
USER_NAME_CHARS = 60
DISPLAY_NAME_CHARS = 80

# Known authenticator AAGUIDs, used for display labels only (never trusted).
PROVIDER_LABELS = {
    "08987058-cadc-4b81-b6e1-30de50dcbe96": "Windows Hello",
    "9ddd1817-af5a-4672-a2b9-3e3dd95000a9": "Windows Hello",
    "ea9b8d66-4d01-1d21-3ce4-b6b48cb575d4": "Google Password Manager (Android)",
    "fbfc3007-154e-4ecc-8c0b-6e020557d7bd": "iPhone, iPad or Mac passkey",
    "dd4ec289-e01d-41c9-bb89-70fa845d4bf2": "iPhone, iPad or Mac passkey",
    "bada5566-a7aa-401f-bd96-45619a55120d": "1Password",
    "d548826e-79b4-db40-a3d8-11116f7e8349": "Bitwarden",
    "531126d6-e717-415c-9320-3d9aa6981239": "Dashlane",
}
WINDOWS_HELLO_AAGUIDS = (
    "08987058-cadc-4b81-b6e1-30de50dcbe96",
    "9ddd1817-af5a-4672-a2b9-3e3dd95000a9",
)

try:
    from webauthn import (
        generate_authentication_options,
        generate_registration_options,
        options_to_json,
        verify_authentication_response,
        verify_registration_response,
    )
    from webauthn.helpers.structs import (
        AttestationConveyancePreference,
        AuthenticatorSelectionCriteria,
        PublicKeyCredentialDescriptor,
        ResidentKeyRequirement,
        UserVerificationRequirement,
    )

    AVAILABLE = True
except Exception:  # pragma: no cover - server without the package
    AVAILABLE = False


class PasskeyError(Exception):
    """A passkey step failed, with a message the page can show."""


def _require_available() -> None:
    if not AVAILABLE:
        raise PasskeyError("Passkeys are not open on this server yet.")


def _now_text() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def available() -> bool:
    return AVAILABLE


def new_user_id() -> str:
    """New account id for an account made with a passkey."""
    return PASSKEY_ID_PREFIX + secrets.token_hex(16)


def b64u_encode(data: bytes) -> str:
    """Unpadded base64url text."""
    return base64.urlsafe_b64encode(bytes(data)).decode("ascii").rstrip("=")


def b64u_decode(text) -> bytes:
    """Bytes from padded or unpadded base64url text."""
    value = str(text or "").strip()
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def folder() -> Path:
    path = accounts.root() / "passkeys"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _credential_key(credential_id: str) -> str:
    seed = "carder-passkey:%s" % str(credential_id or "")
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:HEX_KEY_CHARS]


def _record_path(credential_id: str) -> Path:
    return folder() / (_credential_key(credential_id) + ".json")


def _write(record: dict) -> None:
    target = _record_path(record["credential_id"])
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, target)


def _read_file(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if not data.get("credential_id") or not data.get("user_id") or not data.get("public_key"):
        return None
    return data


def _transport_label(kinds: list[str]) -> str:
    if "hybrid" in kinds:
        return "Phone or tablet passkey"
    if "internal" in kinds:
        return "This device's passkey"
    if any(kind in kinds for kind in ("usb", "nfc", "ble")):
        return "Security key"
    return "Passkey"


def label_for(aaguid, transports=None) -> str:
    """Short display name from the AAGUID and transports the browser reported."""
    told = str(aaguid or "").lower()
    if told in PROVIDER_LABELS:
        return PROVIDER_LABELS[told]
    kinds = [str(item).lower() for item in (transports or [])]
    return _transport_label(kinds)


def find(credential_id) -> dict | None:
    """Stored record for one passkey, or None."""
    cred_id = str(credential_id or "").strip()
    if not cred_id:
        return None
    return _read_file(_record_path(cred_id))


def _records_for(user_id) -> list[dict]:
    found = []
    try:
        paths = sorted(folder().glob("*.json"))
    except OSError:
        return []
    for path in paths:
        record = _read_file(path)
        if record and record.get("user_id") == user_id:
            found.append(record)
    found.sort(key=lambda item: str(item.get("added") or ""))
    return found


def _public_record(record: dict) -> dict:
    return {
        "id": record["credential_id"],
        "label": record.get("label") or "Passkey",
        "added": str(record.get("added") or ""),
        "transports": record.get("transports") or [],
    }


def list_for(user_id) -> list[dict]:
    """Account passkeys without public keys, for the page."""
    return [_public_record(record) for record in _records_for(user_id)]


def count_for(user_id) -> int:
    return len(_records_for(user_id))


def _encode_id(value) -> str:
    if isinstance(value, (bytes, bytearray)):
        return b64u_encode(value)
    return str(value or "").strip()


def add(user_id: str, credential_id, public_key, sign_count=0, transports=None,
        aaguid="", backed_up=False) -> dict:
    """Store one verified passkey of an account."""
    cred_id = _encode_id(credential_id)
    if not cred_id:
        raise PasskeyError("the passkey has no id")
    key_text = _encode_id(public_key)
    if not key_text:
        raise PasskeyError("the passkey has no public key")
    kinds = [str(item) for item in (transports or []) if str(item)][:TRANSPORT_CAP]
    record = {
        "credential_id": cred_id,
        "user_id": str(user_id or ""),
        "public_key": key_text,
        "sign_count": int(sign_count or 0),
        "transports": kinds,
        "aaguid": str(aaguid or ""),
        "backed_up": bool(backed_up),
        "label": label_for(aaguid, kinds),
        "added": _now_text(),
    }
    _write(record)
    return record


def reassign(source_id: str, target_id: str) -> int:
    """Move every passkey of one account id to another account id."""
    source_id = str(source_id or "")
    target_id = str(target_id or "")
    if not source_id or not target_id or source_id == target_id:
        return 0
    moved = 0
    for record in _records_for(source_id):
        record["user_id"] = target_id
        _write(record)
        moved += 1
    return moved


def remove(user_id: str, credential_id) -> bool:
    """Remove one passkey of an account; False when it is not that account's."""
    record = find(credential_id)
    if not record or record.get("user_id") != user_id:
        return False
    try:
        _record_path(record["credential_id"]).unlink()
        return True
    except OSError:
        return False


def update_sign_count(credential_id, sign_count) -> None:
    """Store the newest sign-in counter after a valid sign-in."""
    record = find(credential_id)
    if not record:
        return
    record["sign_count"] = int(sign_count or 0)
    record["used"] = _now_text()
    _write(record)


def _exclude_descriptors(exclude) -> list:
    descriptors = []
    for item in (exclude or []):
        cred_id = item.get("credential_id") if isinstance(item, dict) else item
        if not cred_id:
            continue
        descriptors.append(PublicKeyCredentialDescriptor(id=b64u_decode(cred_id)))
    return descriptors


def registration_options(rp_id: str, user_id: str, user_name: str,
                         display_name: str = "", exclude=None):
    """WebAuthn options for navigator.credentials.create()."""
    _require_available()
    criteria = AuthenticatorSelectionCriteria(
        resident_key=ResidentKeyRequirement.REQUIRED,
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    name = (str(user_name or "").strip() or "Card grader account")[:USER_NAME_CHARS]
    shown = (str(display_name or user_name or "").strip() or "Card grader account")[:DISPLAY_NAME_CHARS]
    return generate_registration_options(
        rp_id=rp_id,
        rp_name=RP_NAME,
        user_id=str(user_id).encode("utf-8"),
        user_name=name,
        user_display_name=shown,
        attestation=AttestationConveyancePreference.NONE,
        authenticator_selection=criteria,
        exclude_credentials=_exclude_descriptors(exclude) or None,
    )


def authentication_options(rp_id: str, user_verification=None):
    """WebAuthn options for navigator.credentials.get() with any site passkey."""
    _require_available()
    requirement = user_verification or UserVerificationRequirement.REQUIRED
    return generate_authentication_options(
        rp_id=rp_id,
        allow_credentials=[],
        user_verification=requirement,
    )


def options_json(options) -> str:
    return options_to_json(options)


def _need_verification(verified) -> None:
    if not getattr(verified, "user_verified", False):
        raise PasskeyError("Confirm the passkey with Windows Hello or your screen lock.")


def verify_registration(credential, expected_challenge: bytes, rp_id: str,
                        origin: str) -> dict:
    """Check the browser's answer to navigator.credentials.create()."""
    _require_available()
    try:
        verified = verify_registration_response(
            credential=credential,
            expected_challenge=expected_challenge,
            expected_rp_id=rp_id,
            expected_origin=origin,
            require_user_verification=True,
        )
    except Exception as exc:
        raise PasskeyError("The passkey could not be checked. Try again.") from exc
    _need_verification(verified)
    return {
        "credential_id": verified.credential_id,
        "public_key": verified.credential_public_key,
        "sign_count": int(getattr(verified, "sign_count", 0) or 0),
        "aaguid": str(getattr(verified, "aaguid", "") or ""),
        "backed_up": bool(getattr(verified, "credential_backed_up", False)),
    }


def verify_authentication(credential, expected_challenge: bytes, rp_id: str, origin: str,
                          public_key: bytes, sign_count: int) -> dict:
    """Check the browser's answer to navigator.credentials.get()."""
    _require_available()
    try:
        verified = verify_authentication_response(
            credential=credential,
            expected_challenge=expected_challenge,
            expected_rp_id=rp_id,
            expected_origin=origin,
            credential_public_key=public_key,
            credential_current_sign_count=int(sign_count or 0),
            require_user_verification=True,
        )
    except Exception as exc:
        raise PasskeyError("The passkey could not be checked. Try again.") from exc
    _need_verification(verified)
    return {"sign_count": int(getattr(verified, "new_sign_count", 0) or 0)}
