"""Picture search for lower-grade reference photos (Google, then Brave)."""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from . import paths

GOOGLE_KEY = "GOOGLE_API_KEY"
GOOGLE_CX = "GOOGLE_CSE_ID"
BRAVE_KEY = "BRAVE_SEARCH_API_KEY"

GOOGLE_URL = "https://www.googleapis.com/customsearch/v1"
BRAVE_URL = "https://api.search.brave.com/res/v1/images/search"

TIMEOUT = 20
MAX_BYTES = 8 * 1024 * 1024
MAX_DOWNLOAD_READ = MAX_BYTES + 1
JSON_BODY_MAX = 4 * 1024 * 1024
COUNT = 10
GOOGLE_COUNT_MAX = 10
BRAVE_COUNT_MAX = 20
CACHE_ENV = "CARDER_PHOTO_CACHE"
CACHE_FOLDER = ".photos"
CACHE_SECONDS = 24 * 60 * 60
IMAGE_USER_AGENT = "thecg-grader/1.0"


class PhotoRefsError(Exception):
    """No picture could be found, with a reason the report can show."""


def _setting(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def provider() -> str:
    """The picture search this machine can use: "google", "brave", or ""."""
    if _setting(GOOGLE_KEY) and _setting(GOOGLE_CX):
        return "google"
    if _setting(BRAVE_KEY):
        return "brave"
    return ""


def _cache_root() -> str:
    return os.environ.get(CACHE_ENV) or os.path.join(paths.cache_root(), CACHE_FOLDER)


def _tag(provider_name: str, query: str, count: int) -> str:
    words = "%s|%s|%d" % (provider_name, query.strip().lower(), count)
    return hashlib.sha1(words.encode("utf-8")).hexdigest()


def _cache_read(tag: str) -> list | None:
    """The cached photo list for this query, when it was read today."""
    try:
        with open(os.path.join(_cache_root(), tag + ".json"), encoding="utf-8") as fh:
            body = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(body, dict) or not isinstance(body.get("photos"), list):
        return None
    try:
        at = float(body.get("at") or 0)
    except (TypeError, ValueError):
        return None
    return body["photos"] if time.time() - at <= CACHE_SECONDS else None


def _cache_write(tag: str, found: list) -> None:
    """Keep the addresses, not the pictures, for one day."""
    root = _cache_root()
    try:
        paths.ensure_folder(root)
        path = os.path.join(root, tag + ".json")
        temp = path + ".tmp"
        with open(temp, "w", encoding="utf-8") as fh:
            json.dump({"at": time.time(), "photos": found}, fh)
        os.replace(temp, path)
        paths.own(path)
    except OSError:
        pass


def _raise_get_error(exc: urllib.error.HTTPError) -> PhotoRefsError:
    if exc.code in (401, 403):
        return PhotoRefsError("the picture search refused the key (HTTP %d)" % exc.code)
    if exc.code == 429:
        return PhotoRefsError("the picture search is out of free queries today")
    return PhotoRefsError("the picture search answered HTTP %d" % exc.code)


def _decode_json(body: bytes) -> dict:
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise PhotoRefsError("the picture search sent an answer that could not be read")
    return data if isinstance(data, dict) else {}


def _get_json(url: str, headers: dict | None = None) -> dict:
    """One GET read as a JSON object; every failure is a PhotoRefsError."""
    request = urllib.request.Request(url, headers=dict(headers or {}))
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as resp:
            body = resp.read(JSON_BODY_MAX)
    except urllib.error.HTTPError as exc:
        raise _raise_get_error(exc)
    except (urllib.error.URLError, OSError) as exc:
        raise PhotoRefsError("the picture search could not be reached: %s" % exc)
    return _decode_json(body)


def _google_params(query: str, count: int) -> str:
    return urllib.parse.urlencode({
        "key": _setting(GOOGLE_KEY), "cx": _setting(GOOGLE_CX), "q": query,
        "searchType": "image", "num": max(1, min(int(count), GOOGLE_COUNT_MAX)),
        "safe": "off",
    })


def _google_item(item) -> dict | None:
    if not isinstance(item, dict):
        return None
    link = str(item.get("link") or "").strip()
    if not link:
        return None
    image = item.get("image") if isinstance(item.get("image"), dict) else {}
    return {"url": link, "thumb": str(image.get("thumbnailLink") or ""),
            "title": str(item.get("title") or "").strip()}


def _google(query: str, count: int) -> list:
    """Google Custom Search image results."""
    body = _get_json(GOOGLE_URL + "?" + _google_params(query, count))
    if body.get("error"):
        raise PhotoRefsError("the picture search refused the key")
    out = []
    for item in body.get("items") or []:
        found = _google_item(item)
        if found:
            out.append(found)
    return out


def _brave_item(item) -> dict | None:
    if not isinstance(item, dict):
        return None
    props = item.get("properties") if isinstance(item.get("properties"), dict) else {}
    link = str(props.get("url") or "").strip()
    if not link:
        return None
    thumb = item.get("thumbnail") if isinstance(item.get("thumbnail"), dict) else {}
    return {"url": link, "thumb": str(thumb.get("src") or ""),
            "title": str(item.get("title") or "").strip()}


def _brave(query: str, count: int) -> list:
    """Brave image search results."""
    params = urllib.parse.urlencode({
        "q": query, "count": max(1, min(int(count), BRAVE_COUNT_MAX)), "safesearch": "off",
    })
    body = _get_json(BRAVE_URL + "?" + params,
                     {"X-Subscription-Token": _setting(BRAVE_KEY),
                      "Accept": "application/json"})
    out = []
    for item in body.get("results") or []:
        found = _brave_item(item)
        if found:
            out.append(found)
    return out


def _search(provider_name: str, query: str, count: int) -> list:
    return _google(query, count) if provider_name == "google" else _brave(query, count)


def _require_provider() -> str:
    name = provider()
    if not name:
        raise PhotoRefsError(
            "no picture search key: set %s and %s, or %s"
            % (GOOGLE_KEY, GOOGLE_CX, BRAVE_KEY))
    return name


def photos(query: str, count: int = COUNT) -> list:
    """Pictures matching this query as [{"url", "thumb", "title"}], cached for a day."""
    query = " ".join(str(query or "").split())
    if not query:
        raise PhotoRefsError("no card to search for")
    name = _require_provider()
    count = max(1, int(count))
    tag = _tag(name, query, count)
    stored = _cache_read(tag)
    if stored is not None:
        return stored
    found = _search(name, query, count)
    _cache_write(tag, found)
    return found


def _download_body(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": IMAGE_USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as resp:
            return resp.read(MAX_DOWNLOAD_READ)
    except (urllib.error.HTTPError, urllib.error.URLError, OSError) as exc:
        raise PhotoRefsError("the picture could not be downloaded: %s" % exc)


def image_bytes(url: str) -> bytes:
    """One picture, in memory; nothing is written to disk."""
    url = str(url or "").strip()
    if not url.startswith(("http://", "https://")):
        raise PhotoRefsError("the picture address is not a web address")
    body = _download_body(url)
    if len(body) > MAX_BYTES:
        raise PhotoRefsError("the picture is larger than %d MB" % (MAX_BYTES // (1024 * 1024)))
    if not body:
        raise PhotoRefsError("the picture is empty")
    return body


def _set_phrase(card: dict) -> str:
    parts = [str(card.get(key) or "").strip() for key in ("release", "set", "year")]
    return " ".join(" ".join(parts).split())


def _grade_phrase(grade: dict | None) -> str:
    if not grade:
        return ""
    company = str(grade.get("company") or "").strip()
    value = str(grade.get("grade") or "").strip()
    return ("%s %s" % (company, value)).strip() if value else ""


def query_of(card: dict, grade: dict | None = None) -> str:
    """The words that find pictures of this card in that grade."""
    card = card or {}
    name = str(card.get("name") or "").strip()
    set_name = _set_phrase(card)
    number = str(card.get("number") or "").strip().lstrip("#")
    parts = [name or set_name]
    if name and set_name:
        parts.append(set_name)
    if number:
        parts.append("#" + number)
    parts.append("card")
    grade_text = _grade_phrase(grade)
    if grade_text:
        parts.append(grade_text)
    return " ".join(part for part in parts if part)
