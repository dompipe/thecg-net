"""Read-cache folder helpers (the only folder the grader writes to)."""

from __future__ import annotations

import os

ENV = "CARDER_CACHE"
DEFAULT_DIR = "cache"

# The web server user. Files must belong to it, or the app cannot write again.
OWNER_ENV = "CARDER_OWNER"
DEFAULT_OWNER = "www-data"
DIR_MODE = 0o775
FILE_MODE = 0o664


def cache_root() -> str:
    return os.environ.get(ENV) or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), DEFAULT_DIR
    )


def owner_name() -> str:
    return (os.environ.get(OWNER_ENV) or DEFAULT_OWNER).strip()


def _web_user(name: str):
    try:
        import grp
        import pwd

        person = pwd.getpwnam(name)
        try:
            group = grp.getgrnam(name).gr_gid
        except KeyError:
            group = person.pw_gid
        return person.pw_uid, group
    except (ImportError, KeyError):
        return None


def owner_ids():
    """(uid, gid) of the web user, or None when this process cannot chown."""
    name = owner_name()
    if not name or not hasattr(os, "geteuid") or os.geteuid() != 0:
        return None
    return _web_user(name)


def own(path: str) -> None:
    """Give one file or folder to the web user, and let it be written again."""
    ids = owner_ids()
    if not ids:
        return
    try:
        os.chown(path, ids[0], ids[1])
        os.chmod(path, DIR_MODE if os.path.isdir(path) else FILE_MODE)
    except OSError:
        pass


def _missing_chain(folder: str) -> list:
    missing = []
    probe = os.path.abspath(folder)
    while not os.path.isdir(probe):
        missing.append(probe)
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    return missing


def ensure_folder(folder: str) -> None:
    """Make a folder the app writes to, owned by the web user."""
    missing = _missing_chain(folder)
    os.makedirs(folder, exist_ok=True)
    for path in reversed(missing):
        own(path)
