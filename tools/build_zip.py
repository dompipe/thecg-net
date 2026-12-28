"""Build carder.zip, the ready-to-extract deployment archive.

The archive root must hold app.py and passenger_wsgi.py for the cPanel Python
app, plus the packages and assets the app imports at runtime. Tests, logs,
screenshots, diagnostics, the deploy receiver and caches stay out of it.
"""

from __future__ import annotations

import stat
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "carder.zip"

INCLUDE_FILES = ("app.py", "passenger_wsgi.py", "requirements.txt", "README.md", "borders.csv", "border_model.json")
# tools/ ships for the owner: the command-line tools write sets, borders and
# exports. The site itself runs no set download.
INCLUDE_DIRS = ("grader", "static", "templates", "tools", "deploy", "samples")
# The ten sample cards the daily run grades, as pictures.
IMAGE_DIRS = {"samples"}
EXCLUDE_NAMES = {"__pycache__", ".pytest_cache"}
# The deploy receiver is for moving files, not for grading, so it stays out.
# The live site's settings file holds real keys, so the archive carries the
# template only: a deploy must never wipe the values that are on the server.
EXCLUDE_FILES = {"tools/deploy_receiver.py", "deploy/site.env"}
EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".log", ".png", ".jpg", ".jpeg", ".zip"}


def wanted(path: Path) -> bool:
    rel = path.relative_to(ROOT)
    if any(part in EXCLUDE_NAMES for part in rel.parts):
        return False
    if rel.as_posix() in EXCLUDE_FILES:
        return False
    if path.suffix.lower() in EXCLUDE_SUFFIXES:
        if path.suffix.lower() == ".png":
            return (rel.parts[0] in IMAGE_DIRS
                    or rel.parts[:2] == ("static", "icons")
                    or rel.as_posix() == "static/og-image.png")
        return False
    return True


def main() -> int:
    files: list[Path] = []
    for name in INCLUDE_FILES:
        path = ROOT / name
        if path.is_file():
            files.append(path)
    for name in INCLUDE_DIRS:
        base = ROOT / name
        if not base.is_dir():
            continue
        files.extend(sorted(p for p in base.rglob("*") if p.is_file() and wanted(p)))

    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            # Store files as Unix 0644 (read-only for the app user), so unzip
            # does not create world-writable files from a Windows build.
            info = zipfile.ZipInfo.from_file(path, path.relative_to(ROOT).as_posix())
            info.create_system = 3
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, path.read_bytes())

    print(f"{OUT.name}: {len(files)} files, {OUT.stat().st_size} bytes")
    for path in files:
        print("  " + path.relative_to(ROOT).as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
