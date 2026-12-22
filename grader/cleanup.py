"""Remove duplicate card records and duplicate photos from user data."""

from __future__ import annotations

import copy
import hashlib
import shutil
from pathlib import Path

from . import accounts

TMP_SUFFIX = ".tmp"


def _file_digest(path: Path) -> str:
    """Full SHA256 of one file, to find exact duplicate images."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _card_rank(card: dict) -> tuple:
    """Prefer a card record that keeps a sale record, an active sale and more data."""
    sold = 1 if isinstance(card.get("sold"), dict) and card.get("sold") else 0
    active = 1 if card.get("for_sale") else 0
    filled = sum(1 for value in card.values() if value not in (None, "", [], {}))
    return (sold, active, filled)


def _dedupe_cards(cards: list) -> tuple[list, int]:
    """Keep one card record per card id. Returns (cards, removed count)."""
    kept = []
    places = {}
    removed = 0
    for card in cards:
        if not isinstance(card, dict):
            kept.append(card)
            continue
        cid = str(card.get("id") or "")
        if not cid:
            kept.append(card)
            continue
        if cid not in places:
            places[cid] = len(kept)
            kept.append(card)
            continue
        place = places[cid]
        if _card_rank(card) > _card_rank(kept[place]):
            kept[place] = card
        removed += 1
    return kept, removed


def _group_rank(records: list) -> tuple:
    """Prefer the physical card group with a sale record, both sides and more data."""
    sold = 1 if any(isinstance(card.get("sold"), dict) and card.get("sold")
                    for card in records) else 0
    sides = {str(card.get("side") or "front") for card in records}
    complete = 1 if {"front", "back"} <= sides else 0
    active = 1 if (complete and all(card.get("for_sale") and not card.get("sold")
                                     for card in records)) else 0
    filled = sum(_card_rank(card)[2] for card in records)
    return (sold, complete, active, filled)


def _dedupe_physical_cards(cards: list) -> tuple[list, int]:
    """Remove card groups that share sale identity keys with a better group."""
    groups = {}
    order = []
    for card in cards:
        if not isinstance(card, dict):
            continue
        gid = accounts.base_id(card)
        if gid not in groups:
            groups[gid] = []
            order.append(gid)
        groups[gid].append(card)
    entries = []
    for gid in order:
        records = groups[gid]
        keys = set()
        for card in records:
            keys.update(key for key in accounts.sale_keys(card)
                        if not key.startswith("photo:"))
        entries.append({"gid": gid, "records": records, "keys": keys,
                        "rank": _group_rank(records)})
    keep = set()
    seen = set()
    removed = 0
    for entry in sorted(entries, key=lambda item: item["rank"], reverse=True):
        if entry["keys"] & seen:
            removed += len(entry["records"])
            continue
        keep.add(entry["gid"])
        seen.update(entry["keys"])
    if not removed:
        return list(cards), 0
    out = []
    for card in cards:
        if not isinstance(card, dict) or accounts.base_id(card) in keep:
            out.append(card)
    return out, removed


def _photo_refs(cards: list) -> set:
    refs = set()
    for card in cards:
        if not isinstance(card, dict):
            continue
        name = accounts._photo_name(card.get("photo"))
        if name:
            refs.add(name)
    return refs


def _keeper_rank(path: Path, refs: set) -> tuple:
    """Prefer a photo used by a card, then a normal photo, then the newest name."""
    return (1 if path.name in refs else 0,
            0 if path.name.endswith(TMP_SUFFIX) else 1,
            path.name)


def _files(folder: Path) -> list:
    if not folder.is_dir():
        return []
    try:
        return sorted(path for path in folder.iterdir() if path.is_file())
    except OSError:
        return []


def user_keys() -> list:
    """Every key that has a list file or a photo folder."""
    keys = set()
    pictures_root = accounts.root() / "pictures"
    if pictures_root.is_dir():
        try:
            keys.update(path.name for path in pictures_root.iterdir()
                        if path.is_dir() and accounts._valid_key(path.name))
        except OSError:
            pass
    list_folder = accounts.folder()
    if list_folder.is_dir():
        try:
            keys.update(path.stem for path in list_folder.glob("*.json")
                        if accounts._valid_key(path.stem))
        except OSError:
            pass
    return sorted(keys)


def _clean_user_locked(user_key: str, apply: bool) -> dict:
    list_path = accounts.folder() / (user_key + ".json")
    list_exists = list_path.is_file()
    data = accounts._read_data(list_path)
    cards_raw = data.get("cards") if isinstance(data.get("cards"), list) else []
    original_cards = copy.deepcopy(cards_raw)
    graded_raw = [card for card in cards_raw
                  if isinstance(card, dict) and accounts.graded(card)]
    ungraded_cards = len(cards_raw) - len(graded_raw)
    new_cards, cards_removed = _dedupe_cards(graded_raw)
    new_cards, physical_removed = _dedupe_physical_cards(new_cards)
    cards_removed += physical_removed
    new_cards = copy.deepcopy(new_cards)
    refs = _photo_refs(new_cards)

    photo_folder = accounts.root() / "pictures" / user_key
    files = _files(photo_folder)
    grouped = {}
    temp_files = []
    for path in files:
        if path.name.endswith(TMP_SUFFIX):
            temp_files.append(path)
            continue
        try:
            key = _file_digest(path)
        except OSError:
            continue
        grouped.setdefault(key, []).append(path)

    drop_files = []
    aliases = {}
    for group in grouped.values():
        if len(group) <= 1:
            continue
        keeper = max(group, key=lambda path: _keeper_rank(path, refs))
        for path in group:
            if path == keeper:
                continue
            aliases[path.name] = keeper.name
            drop_files.append(path)

    existing_names = {path.name for path in files
                      if not path.name.endswith(TMP_SUFFIX)}
    photo_refs_updated = 0
    missing_photo_refs = 0
    for card in new_cards:
        if not isinstance(card, dict):
            continue
        name = accounts._photo_name(card.get("photo"))
        if name and name in aliases:
            replacement = aliases[name]
            if card.get("photo") != replacement:
                card["photo"] = replacement
                photo_refs_updated += 1
        name = str(card.get("photo") or "")
        if name and name not in existing_names:
            card["photo"] = ""
            missing_photo_refs += 1

    refs_after = _photo_refs(new_cards)
    drop_names = {path.name for path in drop_files}
    has_owner = list_exists or user_key in _profile_keys()
    leftover_files = [path for path in files
                      if has_owner
                      and not path.name.endswith(TMP_SUFFIX)
                      and path.name not in drop_names
                      and path.name not in refs_after]

    old_ledger = accounts._ledger_from(data)
    ledger = accounts._with_card_sales(old_ledger, new_cards)
    list_changed = new_cards != original_cards or ledger != old_ledger

    duplicates_removed = 0
    leftover_removed = 0
    tmp_removed = 0
    if apply:
        if list_changed and (list_exists or new_cards or ledger):
            accounts._write_by_key(user_key, new_cards, ledger)
        for path in drop_files + leftover_files + temp_files:
            try:
                path.unlink()
            except OSError:
                continue
            if path.name.endswith(TMP_SUFFIX):
                tmp_removed += 1
            elif path.name in drop_names:
                duplicates_removed += 1
            else:
                leftover_removed += 1

    return {
        "user_key": user_key,
        "ungraded_cards": ungraded_cards,
        "duplicate_cards": cards_removed,
        "duplicate_photos": len(drop_files) if not apply else duplicates_removed,
        "leftover_photos": len(leftover_files) if not apply else leftover_removed,
        "missing_photo_refs": missing_photo_refs,
        "temp_files": len(temp_files) if not apply else tmp_removed,
        "photo_refs_updated": photo_refs_updated,
        "list_updated": bool(list_changed),
    }


def clean_user(user_key: str, apply: bool = True) -> dict:
    """Clean duplicate cards and photos of one user. Does nothing when apply is False."""
    with accounts._user_lock(user_key):
        return _clean_user_locked(user_key, apply)


def _profile_keys() -> set:
    profiles_root = accounts.root() / "profiles"
    if not profiles_root.is_dir():
        return set()
    try:
        return {path.stem for path in profiles_root.glob("*.json")
                if accounts._valid_key(path.stem)}
    except OSError:
        return set()


def _list_card_ids(user_key: str) -> set:
    data = accounts._read_data(accounts.folder() / (user_key + ".json"))
    cards = data.get("cards") if isinstance(data.get("cards"), list) else []
    return {str(card.get("id") or "") for card in cards
            if isinstance(card, dict) and card.get("id")}


def _folder_hashes(user_key: str) -> set:
    folder = accounts.root() / "pictures" / user_key
    hashes = set()
    for path in _files(folder):
        if path.name.endswith(TMP_SUFFIX):
            continue
        try:
            hashes.add(_file_digest(path))
        except OSError:
            continue
    return hashes


def _orphan_duplicate_archives(profile_keys: set) -> list:
    """Find visitor archives whose cards and photos all exist in one profile."""
    owners = {}
    for profile_key in sorted(profile_keys):
        owners[profile_key] = (_list_card_ids(profile_key), _folder_hashes(profile_key))
    rows = []
    for user_key in user_keys():
        if user_key in profile_keys:
            continue
        list_path = accounts.folder() / (user_key + ".json")
        data = accounts._read_data(list_path)
        if accounts._ledger_from(data):
            continue
        cards = data.get("cards") if isinstance(data.get("cards"), list) else []
        card_ids = {str(card.get("id") or "") for card in cards
                    if isinstance(card, dict) and card.get("id")}
        if not card_ids:
            continue
        folder = accounts.root() / "pictures" / user_key
        files = [path for path in _files(folder) if not path.name.endswith(TMP_SUFFIX)]
        file_hashes = set()
        read_ok = True
        for path in files:
            try:
                file_hashes.add(_file_digest(path))
            except OSError:
                read_ok = False
                break
        if not read_ok:
            continue
        owner_key = ""
        for candidate, (owner_ids, owner_hashes) in owners.items():
            if card_ids <= owner_ids and file_hashes <= owner_hashes:
                owner_key = candidate
                break
        if not owner_key:
            continue
        rows.append({
            "user_key": user_key,
            "duplicate_of": owner_key,
            "ungraded_cards": 0,
            "duplicate_cards": len(cards),
            "duplicate_photos": len(files),
            "leftover_photos": 0,
            "missing_photo_refs": 0,
            "temp_files": 0,
            "photo_refs_updated": 0,
            "list_updated": True,
            "archive_removed": False,
        })
    return rows


def _clean_empty_picture_folders(apply: bool) -> int:
    """Remove empty picture folders that have no profile or list file."""
    profile_keys = _profile_keys()
    list_keys = {path.stem for path in accounts.folder().glob("*.json")
                 if accounts._valid_key(path.stem)}
    pictures_root = accounts.root() / "pictures"
    if not pictures_root.is_dir():
        return 0
    removed = 0
    try:
        folders = sorted(pictures_root.iterdir())
    except OSError:
        return 0
    for folder in folders:
        if (not folder.is_dir() or not accounts._valid_key(folder.name)
                or folder.name in profile_keys or folder.name in list_keys):
            continue
        try:
            if any(folder.iterdir()):
                continue
            if apply:
                folder.rmdir()
            removed += 1
        except OSError:
            continue
    return removed


def clean_all(apply: bool = True) -> dict:
    """Clean every user folder and list file. Returns a report summary."""
    details = []
    totals = {
        "users_scanned": 0,
        "users_changed": 0,
        "ungraded_cards": 0,
        "duplicate_cards": 0,
        "duplicate_photos": 0,
        "leftover_photos": 0,
        "duplicate_archives": 0,
        "missing_photo_refs": 0,
        "temp_files": 0,
        "photo_refs_updated": 0,
        "lists_updated": 0,
        "empty_folders": 0,
    }
    for user_key in user_keys():
        row = clean_user(user_key, apply=apply)
        totals["users_scanned"] += 1
        if (row["ungraded_cards"] or row["duplicate_cards"] or row["duplicate_photos"]
                or row["leftover_photos"] or row["missing_photo_refs"]
                or row["temp_files"] or row["photo_refs_updated"] or row["list_updated"]):
            totals["users_changed"] += 1
            details.append(row)
            totals["ungraded_cards"] += row["ungraded_cards"]
            totals["duplicate_cards"] += row["duplicate_cards"]
            totals["duplicate_photos"] += row["duplicate_photos"]
            totals["leftover_photos"] += row["leftover_photos"]
            totals["missing_photo_refs"] += row["missing_photo_refs"]
            totals["temp_files"] += row["temp_files"]
            totals["photo_refs_updated"] += row["photo_refs_updated"]
            totals["lists_updated"] += 1 if row["list_updated"] else 0
    for row in _orphan_duplicate_archives(_profile_keys()):
        with accounts._user_lock(row["user_key"]):
            if apply:
                try:
                    (accounts.folder() / (row["user_key"] + ".json")).unlink(missing_ok=True)
                    shutil.rmtree(accounts.root() / "pictures" / row["user_key"],
                                  ignore_errors=True)
                    row["archive_removed"] = True
                except OSError:
                    row["archive_removed"] = False
        totals["users_changed"] += 1
        totals["duplicate_archives"] += 1
        totals["duplicate_cards"] += row["duplicate_cards"]
        totals["duplicate_photos"] += row["duplicate_photos"]
        totals["lists_updated"] += 1
        details.append(row)
    if apply:
        totals["empty_folders"] = _clean_empty_picture_folders(apply=True)
    else:
        totals["empty_folders"] = _clean_empty_picture_folders(apply=False)
    totals["apply"] = bool(apply)
    totals["details"] = details
    return totals
