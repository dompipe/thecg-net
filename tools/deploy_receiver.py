"""Authenticated, allowlisted deployment receiver for thecg.net.

Run behind a TLS-terminating reverse proxy, or enable TLS directly with
DEPLOY_TLS_CERT and DEPLOY_TLS_KEY. See README.md before deploying.
"""
from __future__ import annotations

import hmac
import os
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from flask import Flask, jsonify, request

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024


def _required_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"required environment variable {name} is not set")
    return value


def _authorized() -> bool:
    configured = os.environ.get("DEPLOY_PASSWORD", "")
    supplied = request.headers.get("Authorization", "")
    if not configured or not supplied.startswith("Bearer "):
        return False
    return hmac.compare_digest(supplied[7:], configured)


def _safe_member(name: str) -> bool:
    # ZIP entries always use '/', but reject Windows drive/UNC syntax too.
    path = PurePosixPath(name)
    return (bool(name) and "\\" not in name and ":" not in name
            and not path.is_absolute() and ".." not in path.parts and "" not in path.parts)


def _unpack(archive: Path, target: Path) -> None:
    """Unpack ZIP or tar.gz without links, traversal, or special files."""
    total = 0
    max_unpacked = 256 * 1024 * 1024
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                if not _safe_member(info.filename) or info.is_dir():
                    if info.is_dir() and _safe_member(info.filename.rstrip("/")):
                        continue
                    raise ValueError("archive contains an unsafe path")
                mode = info.external_attr >> 16
                if mode and (mode & 0o170000) not in (0, 0o100000):
                    raise ValueError("archive contains a link or special file")
                total += info.file_size
                if total > max_unpacked:
                    raise ValueError("unpacked archive exceeds 256 MB")
                dest = target.joinpath(*PurePosixPath(info.filename).parts)
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, dest.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
    else:
        try:
            tf = tarfile.open(archive, "r:gz")
        except tarfile.TarError as exc:
            raise ValueError("upload must be a ZIP or tar.gz archive") from exc
        with tf:
            for member in tf:
                if not _safe_member(member.name) or not (member.isfile() or member.isdir()):
                    raise ValueError("archive contains an unsafe path or special file")
                if member.isdir():
                    target.joinpath(*PurePosixPath(member.name).parts).mkdir(parents=True, exist_ok=True)
                    continue
                total += member.size
                if total > max_unpacked:
                    raise ValueError("unpacked archive exceeds 256 MB")
                src = tf.extractfile(member)
                if src is None:
                    raise ValueError("invalid archive member")
                dest = target.joinpath(*PurePosixPath(member.name).parts)
                dest.parent.mkdir(parents=True, exist_ok=True)
                with src, dest.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
    # App files are read-only for the app user; app folders are 755.
    for folder, _dirs, files in os.walk(target):
        os.chmod(folder, 0o755)
        for name in files:
            os.chmod(os.path.join(folder, name), 0o644)


def _deploy(upload: Path) -> None:
    root = Path(_required_env("DEPLOY_ROOT")).resolve()
    if root == Path("/") or not root.is_absolute():
        raise RuntimeError("DEPLOY_ROOT must be a dedicated absolute application directory")
    root.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="thecg-release-", dir=root.parent) as temp:
        temp_path = Path(temp)
        extracted = temp_path / "release"
        extracted.mkdir()
        _unpack(upload, extracted)
        if not (extracted / "app.py").is_file() or not (extracted / "passenger_wsgi.py").is_file():
            children = list(extracted.iterdir())
            if len(children) == 1 and children[0].is_dir():
                extracted = children[0]
        if not (extracted / "app.py").is_file() or not (extracted / "passenger_wsgi.py").is_file():
            raise ValueError("archive must contain app.py and passenger_wsgi.py at its root")
        old = temp_path / "previous"
        if root.exists():
            os.replace(root, old)
        try:
            os.replace(extracted, root)
            # Fixed executable and arguments: no client-controlled shell or unit names.
            subprocess.run(["/usr/bin/sudo", "-n", "/usr/bin/systemctl", "daemon-reload"], check=True, timeout=30)
            subprocess.run(["/usr/bin/sudo", "-n", "/usr/bin/systemctl", "restart", "thecg"], check=True, timeout=60)
        except Exception:
            if root.exists():
                shutil.rmtree(root)
            if old.exists():
                os.replace(old, root)
            raise


@app.post("/deploy")
def deploy():
    if not _authorized():
        return jsonify({"error": "unauthorized"}), 401
    upload = request.files.get("archive")
    if upload is None or not upload.filename:
        return jsonify({"error": "multipart field 'archive' is required"}), 400
    suffix = Path(upload.filename).suffix.lower()
    if suffix not in (".zip", ".gz", ".tgz"):
        return jsonify({"error": "archive must be .zip, .gz, or .tgz"}), 400
    with tempfile.TemporaryDirectory(prefix="thecg-upload-") as temp:
        archive = Path(temp) / ("upload.zip" if suffix == ".zip" else "upload.tar.gz")
        upload.save(archive)
        try:
            _deploy(archive)
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError, zipfile.BadZipFile, EOFError) as exc:
            app.logger.exception("deployment failed")
            return jsonify({"error": str(exc)}), 422
    return jsonify({"ok": True, "service": "thecg", "status": "restarted",
                    "caution": "A changed element will be up on both servers within about 30 seconds."})


@app.get("/health")
def health():
    return jsonify({"ok": True})


def main() -> None:
    # In production, terminate TLS at a reverse proxy. Direct TLS is available
    # for a simple deployment, but production still needs a real certificate.
    cert = os.environ.get("DEPLOY_TLS_CERT")
    key = os.environ.get("DEPLOY_TLS_KEY")
    if bool(cert) != bool(key):
        raise RuntimeError("set both DEPLOY_TLS_CERT and DEPLOY_TLS_KEY, or neither")
    password = _required_env("DEPLOY_PASSWORD")
    if len(password) < 24:
        raise RuntimeError("DEPLOY_PASSWORD must be at least 24 characters")
    _required_env("DEPLOY_ROOT")
    app.run(host="127.0.0.1", port=int(os.environ.get("DEPLOY_PORT", "8443")),
            ssl_context=(cert, key) if cert and key else None)


if __name__ == "__main__":
    main()
