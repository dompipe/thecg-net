"""Standalone camera/upload card grader (centering, corners, edges, surface)."""

from __future__ import annotations

import hashlib
import os

__version__ = "1.0.0"


def build_id() -> str:
    """Short hash of the grading code and the page's own files.

    Shared hosting is updated by uploading files and restarting, which is easy to
    do half-way. The app reports this id, so the running code can be compared
    with the code in the repository instead of guessing which one is live.

    The page's scripts and styles are in the hash too: the templates ask for them
    as ``app.js?v=<id>``, so a browser that kept the old ``app.js`` sees a new
    address the moment the file changes, instead of printing an old answer from
    its cache until the reader clears it by hand.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)
    files = [(here, name) for name in os.listdir(here) if name.endswith(".py")]
    static_dir = os.path.join(root, "static")
    if os.path.isdir(static_dir):
        files += [(static_dir, name) for name in os.listdir(static_dir)
                  if name.endswith((".js", ".css"))]
    extra = [os.path.join(root, "app.py")]
    templates_dir = os.path.join(root, "templates")
    if os.path.isdir(templates_dir):
        extra += [os.path.join(templates_dir, name)
                  for name in os.listdir(templates_dir) if name.endswith(".html")]
    digest = hashlib.sha256()
    for folder, name in sorted(files, key=lambda item: item[1]):
        with open(os.path.join(folder, name), "rb") as fh:
            digest.update(name.encode("utf-8"))
            digest.update(fh.read())
    for path in sorted(p for p in extra if os.path.isfile(p)):
        with open(path, "rb") as fh:
            digest.update(os.path.basename(path).encode("utf-8"))
            digest.update(fh.read())
    return digest.hexdigest()[:8]


BUILD = build_id()
