"""Shopify Storefront API for the external store on thecg.net.

The token and store domain come from the environment (site.env on the server).
The token stays on the server and never goes into a page or carder.zip.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import accounts, imaging

ENV_TOKEN = "SHOPIFY_STOREFRONT_TOKEN"
ENV_DOMAIN = "SHOPIFY_STORE_DOMAIN"
ENV_VERSION = "SHOPIFY_API_VERSION"
ENV_ADMIN_TOKEN = "SHOPIFY_ADMIN_TOKEN"
ENV_ADMIN_CLIENT_ID = "SHOPIFY_ADMIN_CLIENT_ID"
ENV_ADMIN_CLIENT_SECRET = "SHOPIFY_ADMIN_CLIENT_SECRET"
ADMIN_TIMEOUT = 12
ADMIN_PRODUCT_PAGE = 100
ADMIN_PRODUCT_PAGES_MAX = 20
COST_CACHE_SECONDS = 300
DEFAULT_DOMAIN = "thecardgrader.myshopify.com"
DEFAULT_VERSION = "2026-07"
STORE_URL = "https://thecardgrader.myshopify.com/"
API_TIMEOUT = 12
PRODUCT_LIMIT = 48
PRODUCT_PAGES_MAX = 10
VARIANT_ID_RE = re.compile(r"^gid://shopify/ProductVariant/\d{1,20}$")
TOKEN_HEADERS = ("X-Shopify-Access-Token", "X-Shopify-Storefront-Access-Token")
IMAGES_FOLDER = "shopify_images"
IMAGE_ROUTE = "/cgstore/img/"
IMAGE_NAME_RE = re.compile(r"^[0-9a-f]{16}\.(jpg|jpeg|png|webp|gif)$")
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif")
IMAGE_MAX_BYTES = 20 * 1024 * 1024
IMAGE_TIMEOUT = 25
IMAGE_HOST = "cdn.shopify.com"
MAX_QUANTITY = 1000

# Supplier offered margin percent, used to calculate the original retail price.
SUPPLIER_MARGIN_PERCENT = {
    "BTCTC": 30.0,
    "Hall of Fame Sports Memorabilia": 25.0,
    "Pokemon Trainer Jake": 5.0,
    "Trading Card World": 5.0,
}
FALLBACK_SUPPLIER_MARGIN_PERCENT = 5.0

# The token that already refused the stock count fields (missing scope).
_stock_denied_for = ""
_ADMIN_TOKEN_CACHE = {"token": "", "expires": 0.0, "key": ""}
_COST_CACHE = {"key": "", "until": 0.0, "costs": {}, "inventory": {}}


class ShopifyError(Exception):
    """The Shopify store could not be reached or refused the request."""


class StockError(ShopifyError):
    """Shopify said there is not enough stock for the amount asked."""


def _stock_shortage(message: str) -> bool:
    """True when a Shopify checkout error is about stock or amount."""
    text = str(message or "").lower()
    return any(word in text for word in (
        "inventory", "stock", "sold out", "unavailable", "available quantity",
        "not enough", "exceeds", "quantity"))


def configured() -> bool:
    """True when a store token is set."""
    return bool(_token())


def _token() -> str:
    return (os.environ.get(ENV_TOKEN) or "").strip()


def _domain() -> str:
    domain = (os.environ.get(ENV_DOMAIN) or DEFAULT_DOMAIN).strip().lower()
    return domain.removeprefix("https://").removeprefix("http://").strip("/")


def _version() -> str:
    return (os.environ.get(ENV_VERSION) or DEFAULT_VERSION).strip()


def _env_first(*names: str) -> str:
    """First non-empty environment value among these names."""
    for name in names:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def admin_configured() -> bool:
    """True when Shopify Admin API access is set up."""
    if _env_first(ENV_ADMIN_TOKEN, "SHOPIFY_ADMIN_ACCESS_TOKEN"):
        return True
    return bool(_env_first(ENV_ADMIN_CLIENT_ID, "SHOPIFY_CLIENT_ID")
                and _env_first(ENV_ADMIN_CLIENT_SECRET, "SHOPIFY_CLIENT_SECRET"))


def _admin_access_token() -> str:
    """A Shopify Admin API token: direct token, or client credentials grant."""
    direct = _env_first(ENV_ADMIN_TOKEN, "SHOPIFY_ADMIN_ACCESS_TOKEN")
    if direct:
        return direct
    client_id = _env_first(ENV_ADMIN_CLIENT_ID, "SHOPIFY_CLIENT_ID")
    client_secret = _env_first(ENV_ADMIN_CLIENT_SECRET, "SHOPIFY_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise ShopifyError("The Shopify admin API is not set up.")
    seed = hashlib.sha256((client_id + "\n" + client_secret).encode("utf-8")).hexdigest()[:16]
    key = "%s|%s|%s" % (_domain(), _version(), seed)
    now = time.time()
    cached = _ADMIN_TOKEN_CACHE
    if (cached.get("token") and cached.get("key") == key
            and float(cached.get("expires") or 0.0) > now + 60):
        return str(cached["token"])
    url = "https://%s/admin/oauth/access_token" % _domain()
    body = urllib.parse.urlencode({
        "grant_type": "client_credentials",
        "client_id": client_id,
        "client_secret": client_secret,
    }).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded",
                 "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=ADMIN_TIMEOUT) as answer:
            raw = answer.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raise ShopifyError("Shopify admin sign-in failed (HTTP %d)." % exc.code) from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise ShopifyError("Could not reach the Shopify admin API.") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ShopifyError("Shopify admin sign-in returned a bad answer.") from exc
    token = str((data or {}).get("access_token") or "")
    if not token:
        raise ShopifyError("Shopify admin sign-in returned no token.")
    try:
        expires_in = float((data or {}).get("expires_in") or 3600)
    except (TypeError, ValueError):
        expires_in = 3600.0
    _ADMIN_TOKEN_CACHE.update({"token": token, "expires": now + max(0.0, expires_in),
                               "key": key})
    return token


def _admin_post(body: dict) -> dict:
    """Send one Shopify Admin GraphQL request."""
    token = _admin_access_token()
    url = "https://%s/admin/api/%s/graphql.json" % (_domain(), _version())
    request = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json",
                 "X-Shopify-Access-Token": token})
    try:
        with urllib.request.urlopen(request, timeout=ADMIN_TIMEOUT) as answer:
            raw = answer.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise ShopifyError("The Shopify admin API refused the token.") from exc
        raise ShopifyError("The Shopify admin API returned HTTP %d." % exc.code) from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise ShopifyError("Could not reach the Shopify admin API.") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ShopifyError("The Shopify admin API returned a bad answer.") from exc
    if isinstance(data, dict) and data.get("errors"):
        message = "; ".join(
            str(row.get("message") or "Shopify error")
            for row in data["errors"] if isinstance(row, dict))
        if "access denied" in message.lower() or "scope" in message.lower():
            _ADMIN_TOKEN_CACHE.update({"token": "", "expires": 0.0, "key": ""})
        raise ShopifyError(message or "Shopify admin API error.")
    if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
        raise ShopifyError("The Shopify admin API returned a bad answer.")
    return data


def store_url() -> str:
    return "https://%s/" % _domain()


def _post(body: dict) -> dict:
    """Send one GraphQL request. Try the new token header, then the old one."""
    if not configured():
        raise ShopifyError("The Shopify store is not set up.")
    url = "https://%s/api/%s/graphql.json" % (_domain(), _version())
    payload = json.dumps(body).encode("utf-8")
    raw = ""
    for header in TOKEN_HEADERS:
        request = urllib.request.Request(
            url, data=payload, method="POST",
            headers={"Content-Type": "application/json", header: _token()})
        try:
            with urllib.request.urlopen(request, timeout=API_TIMEOUT) as answer:
                raw = answer.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                continue
            raise ShopifyError("Shopify returned HTTP %d." % exc.code) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise ShopifyError("Could not reach Shopify.") from exc
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise ShopifyError("Shopify returned a bad answer.") from exc
        if isinstance(data, dict) and data.get("errors"):
            message = "; ".join(
                str(row.get("message") or "Shopify error")
                for row in data["errors"] if isinstance(row, dict))
            raise ShopifyError(message or "Shopify returned an error.")
        if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
            raise ShopifyError("Shopify returned a bad answer.")
        return data
    raise ShopifyError("Shopify rejected the store token.")


def _stock_denied() -> bool:
    """True when this token already refused the stock count fields."""
    token = _token()
    return bool(token) and _stock_denied_for == token


def _mark_stock_denied() -> None:
    global _stock_denied_for
    _stock_denied_for = _token()


def _stock_error(exc: Exception) -> bool:
    """True when Shopify refused the stock count because of the token scope."""
    text = str(exc).lower()
    return ("quantityavailable" in text or "totalinventory" in text
            or ("inventory" in text and "access denied" in text))


def _quantity(value) -> int | None:
    """A stock count from Shopify, or None when Shopify did not send one."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def _price(value) -> float | None:
    """A price from a Shopify MoneyV2, or None."""
    amount = value.get("amount") if isinstance(value, dict) else value
    try:
        number = round(float(amount), 2)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _price_text(price: float | None, currency: str = "USD") -> str:
    if price is None:
        return ""
    code = str(currency or "USD").upper()
    if code == "USD":
        return "$%.2f" % price
    return "%s %.2f" % (code, price)


PRODUCTS_QUERY = """
query StoreProducts($first: Int!, $after: String) {
  products(first: $first, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id
      title
      handle
      description
      productType
      tags
      availableForSale
      onlineStoreUrl
      featuredImage { url altText }
      images(first: 20) { nodes { url altText } }
      priceRange { minVariantPrice { amount currencyCode } }
      variants(first: 10) {
        nodes {
          id
          title
          availableForSale
          quantityAvailable
          price { amount currencyCode }
        }
      }
    }
  }
}
"""

PRODUCTS_QUERY_BASIC = PRODUCTS_QUERY.replace("          quantityAvailable\n", "")

VARIANT_STOCK_QUERY = """
query StoreVariantStock($id: ID!) {
  node(id: $id) {
    ... on ProductVariant {
      id
      title
      availableForSale
      quantityAvailable
    }
  }
}
"""

VARIANT_STOCK_BASIC_QUERY = VARIANT_STOCK_QUERY.replace("      quantityAvailable\n", "")

CART_CREATE_MUTATION = """
mutation StoreCartCreate($lines: [CartLineInput!]) {
  cartCreate(input: { lines: $lines }) {
    cart { id checkoutUrl }
    userErrors { field message }
  }
}
"""


def _product(node: dict) -> dict | None:
    """One Shopify product in the shape the shop page shows."""
    if not isinstance(node, dict):
        return None
    variants = []
    for row in ((node.get("variants") or {}).get("nodes") or []):
        if not isinstance(row, dict):
            continue
        variant_id = str(row.get("id") or "")
        if not VARIANT_ID_RE.match(variant_id):
            continue
        money = row.get("price") or {}
        price = _price(money)
        variants.append({
            "id": variant_id,
            "number": variant_id.rsplit("/", 1)[-1],
            "title": str(row.get("title") or ""),
            "available": bool(row.get("availableForSale")),
            "quantity": _quantity(row.get("quantityAvailable")),
            "price": price,
            "price_text": _price_text(price, money.get("currencyCode")),
            "cost": None,
            "margin_percent": None,
            "discount_percent": None,
        })
    images = []
    for image in ((node.get("images") or {}).get("nodes") or []):
        url = str((image or {}).get("url") or "")
        if url and url not in images:
            images.append(url)
    featured = str((node.get("featuredImage") or {}).get("url") or "")
    if featured and featured not in images:
        images.insert(0, featured)
    handle = str(node.get("handle") or "")
    product_url = str(node.get("onlineStoreUrl") or "")
    if not product_url and handle:
        product_url = store_url() + "products/" + handle
    range_money = ((node.get("priceRange") or {}).get("minVariantPrice") or {})
    prices = [row["price"] for row in variants if row["price"] is not None]
    price = min(prices) if prices else _price(range_money)
    currency = range_money.get("currencyCode") or "USD"
    texts = [row["price_text"] for row in variants if row["price_text"]]
    if len(variants) > 1 and len(set(texts)) > 1 and price is not None:
        price_text = "From " + _price_text(price, currency)
    else:
        price_text = _price_text(price, currency)
    return {
        "id": str(node.get("id") or ""),
        "title": str(node.get("title") or "Product"),
        "handle": handle,
        "description": " ".join(str(node.get("description") or "").split()),
        "product_type": str(node.get("productType") or ""),
        "tags": [str(tag) for tag in (node.get("tags") or []) if str(tag or "")],
        "available": any(row["available"] for row in variants),
        "url": product_url,
        "image": image_url(images[0]) if images else "",
        "images": images,
        "variants": variants,
        "price": price,
        "price_text": price_text,
    }


def products(limit: int = PRODUCT_LIMIT) -> list:
    """All products from the Shopify store, in store order."""
    if not configured():
        return []
    query = PRODUCTS_QUERY_BASIC if _stock_denied() else PRODUCTS_QUERY
    nodes = []
    after = None
    for _page in range(PRODUCT_PAGES_MAX):
        variables = {"first": int(limit)}
        if after:
            variables["after"] = after
        try:
            data = _post({"query": query, "variables": variables})
        except ShopifyError as exc:
            if query is PRODUCTS_QUERY and _stock_error(exc):
                _mark_stock_denied()
                query = PRODUCTS_QUERY_BASIC
                data = _post({"query": query, "variables": variables})
            else:
                raise
        products_node = ((data.get("data") or {}).get("products") or {})
        nodes.extend(products_node.get("nodes") or [])
        info = products_node.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            break
        after = str(info.get("endCursor") or "")
        if not after:
            break
    rows = []
    for node in nodes:
        product = _product(node)
        if product and product["variants"]:
            rows.append(product)
    if rows and admin_configured():
        try:
            costs = variant_costs()
        except (ShopifyError, OSError, ValueError):
            costs = {}
        if costs:
            apply_costs(rows, costs)
        inventory = variant_inventory()
        if inventory:
            apply_inventory(rows, inventory)
    return rows


ADMIN_COSTS_QUERY = """
query StoreVariantCosts($first: Int!, $after: String) {
  products(first: $first, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes {
      variants(first: 100) {
        nodes {
          id
          inventoryQuantity
          inventoryItem { tracked unitCost { amount } }
        }
      }
    }
  }
}
"""


def _admin_amount(value) -> float | None:
    """A positive amount from a Shopify Admin money value, or None."""
    amount = value.get("amount") if isinstance(value, dict) else value
    try:
        number = round(float(amount), 2)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _admin_quantity(value) -> int | None:
    """A current tracked stock count from Shopify Admin, or None."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return max(0, value)


def _admin_variant_data() -> tuple[dict, dict]:
    """(cost per item, tracked stock count) for every product variant."""
    costs = {}
    inventory = {}
    after = None
    for _page in range(ADMIN_PRODUCT_PAGES_MAX):
        variables = {"first": ADMIN_PRODUCT_PAGE}
        if after:
            variables["after"] = after
        data = _admin_post({"query": ADMIN_COSTS_QUERY, "variables": variables})
        products_node = ((data.get("data") or {}).get("products") or {})
        for product in products_node.get("nodes") or []:
            for variant in ((product or {}).get("variants") or {}).get("nodes") or []:
                variant_id = str((variant or {}).get("id") or "")
                if not variant_id:
                    continue
                item = (variant or {}).get("inventoryItem") or {}
                cost = _admin_amount(item.get("unitCost"))
                if cost is not None:
                    costs[variant_id] = cost
                if item.get("tracked") is True:
                    quantity = _admin_quantity((variant or {}).get("inventoryQuantity"))
                    if quantity is not None:
                        inventory[variant_id] = quantity
        page = products_node.get("pageInfo") or {}
        if not page.get("hasNextPage"):
            break
        after = str(page.get("endCursor") or "")
        if not after:
            break
    return costs, inventory


def variant_costs() -> dict:
    """Cost per item by variant id, cached for a few minutes."""
    if not admin_configured():
        return {}
    key = "%s|%s" % (_domain(), _version())
    now = time.time()
    cached = _COST_CACHE
    if (cached.get("key") == key and float(cached.get("until") or 0.0) > now
            and isinstance(cached.get("costs"), dict)):
        return dict(cached["costs"])
    try:
        costs, inventory = _admin_variant_data()
    except (ShopifyError, OSError, ValueError):
        _COST_CACHE.update({"key": key, "until": now + 60, "costs": {},
                            "inventory": {}})
        raise
    _COST_CACHE.update({"key": key, "until": now + COST_CACHE_SECONDS,
                        "costs": costs, "inventory": inventory})
    return dict(costs)


def variant_inventory() -> dict:
    """Current tracked stock count by variant id, cached with the costs."""
    if not admin_configured():
        return {}
    key = "%s|%s" % (_domain(), _version())
    now = time.time()
    cached = _COST_CACHE
    fresh = (cached.get("key") == key
             and float(cached.get("until") or 0.0) > now)
    if not fresh:
        try:
            variant_costs()
        except (ShopifyError, OSError, ValueError):
            return {}
        cached = _COST_CACHE
    if cached.get("key") != key:
        return {}
    stock = cached.get("inventory")
    return dict(stock) if isinstance(stock, dict) else {}


def apply_inventory(rows: list, inventory: dict) -> None:
    """Put the current Admin stock count on each variant when known."""
    for product in rows or []:
        for variant in (product or {}).get("variants") or []:
            variant_id = str(variant.get("id") or "")
            if variant_id in inventory:
                variant["quantity"] = inventory[variant_id]


def _round_percent(value: float) -> int:
    """Round a percent to a whole number, with halves away from zero."""
    if value >= 0:
        return int(math.floor(value + 0.5))
    return int(math.ceil(value - 0.5))


def _supplier_margin_percent(tags) -> float:
    """Original supplier margin percent from a product's supplier tag."""
    names = {str(tag or "").strip().lower() for tag in (tags or [])}
    for name, percent in SUPPLIER_MARGIN_PERCENT.items():
        if name.lower() in names:
            return percent
    return FALLBACK_SUPPLIER_MARGIN_PERCENT


def apply_costs(rows: list, costs: dict) -> None:
    """Add cost, current gross margin percent and discount percent.

    Original price is Cost per item divided by (1 - supplier margin percent).
    Discount percent is (original price - current price) / original price x 100.
    Margin percent is (current price - Cost per item) / current price x 100.
    """
    for product in rows or []:
        supplier_margin = _supplier_margin_percent((product or {}).get("tags"))
        factor = 1.0 - supplier_margin / 100.0
        for variant in (product or {}).get("variants") or []:
            info = costs.get(str(variant.get("id") or ""))
            cost = info.get("cost") if isinstance(info, dict) else info
            try:
                cost = round(float(cost), 2) if cost is not None else None
            except (TypeError, ValueError):
                cost = None
            if cost is not None and cost <= 0:
                cost = None
            try:
                price = float(variant.get("price")) if variant.get("price") is not None else None
            except (TypeError, ValueError):
                price = None
            margin = None
            discount = None
            original = None
            if cost is not None and price is not None and price > 0:
                margin = _round_percent((price - cost) / price * 100.0)
                if factor > 0:
                    original = round(cost / factor, 2)
                    discount = _round_percent((original - price) / original * 100.0)
            variant["cost"] = cost
            variant["original_price"] = original
            variant["supplier_margin_percent"] = supplier_margin
            variant["margin_percent"] = margin
            variant["discount_percent"] = discount


def variant_stock(variant_id: str) -> dict | None:
    """Stock of one variant, or None when Shopify does not know the variant."""
    if not VARIANT_ID_RE.match(str(variant_id or "")):
        raise ShopifyError("Unknown product.")
    if not configured():
        raise ShopifyError("The Shopify store is not set up.")
    variables = {"id": variant_id}
    query = VARIANT_STOCK_BASIC_QUERY if _stock_denied() else VARIANT_STOCK_QUERY
    try:
        data = _post({"query": query, "variables": variables})
    except ShopifyError as exc:
        if query is VARIANT_STOCK_QUERY and _stock_error(exc):
            _mark_stock_denied()
            data = _post({"query": VARIANT_STOCK_BASIC_QUERY, "variables": variables})
        else:
            raise
    node = (data.get("data") or {}).get("node")
    if not isinstance(node, dict):
        return None
    quantity = _quantity(node.get("quantityAvailable"))
    if quantity is None and admin_configured():
        inventory = variant_inventory()
        if variant_id in inventory:
            quantity = inventory[variant_id]
    return {
        "id": variant_id,
        "title": str(node.get("title") or ""),
        "available": bool(node.get("availableForSale")),
        "quantity": quantity,
    }


def images_folder() -> Path:
    """The folder that keeps every Shopify product image on this server."""
    path = accounts.root() / IMAGES_FOLDER
    path.mkdir(parents=True, exist_ok=True)
    return path


def image_ok(url: str) -> bool:
    """True for an https image address on Shopify's own image server."""
    parts = urllib.parse.urlsplit(str(url or ""))
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and (host == IMAGE_HOST or host.endswith(".shopify.com"))


def image_name(url: str) -> str:
    """The saved WebP file name for one image address (a short hash + .webp)."""
    digest = hashlib.sha256(str(url or "").encode("utf-8")).hexdigest()[:16]
    return digest + ".webp"


def local_image_path(url: str) -> Path:
    return images_folder() / image_name(url)


def image_url(url: str) -> str:
    """The local path when the image was pre-downloaded, else the original URL."""
    if url and image_ok(url) and local_image_path(url).is_file():
        return IMAGE_ROUTE + image_name(url)
    return url


def _fetch_image(url: str) -> bytes:
    """Read one image from Shopify's image server."""
    request = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (compatible; thecg.net image cache)"})
    with urllib.request.urlopen(request, timeout=IMAGE_TIMEOUT) as answer:
        kind = str(answer.headers.get("Content-Type") or "").lower()
        if kind and not kind.startswith("image/"):
            raise ShopifyError("The image answer was not a picture.")
        data = answer.read(IMAGE_MAX_BYTES + 1)
    if not data or len(data) > IMAGE_MAX_BYTES:
        raise ShopifyError("The image was empty or too large.")
    return data


def download_image(url: str, force: bool = False) -> str:
    """Save one image into the local folder. Returns 'downloaded', 'cached' or 'failed'."""
    if not image_ok(url):
        return "failed"
    target = local_image_path(url)
    try:
        if target.is_file() and target.stat().st_size > 0 and not force:
            return "cached"
        data = _fetch_image(url)
        try:
            body = imaging.to_webp(data, quality=88)
        except imaging.ImageDecodeError as exc:
            raise ShopifyError("The image answer was not a picture.") from exc
        temp = target.with_name(target.name + ".tmp")
        temp.write_bytes(body)
        os.replace(temp, target)
        return "downloaded"
    except (OSError, ShopifyError, ValueError, urllib.error.URLError,
            urllib.error.HTTPError, TimeoutError):
        temp = target.with_name(target.name + ".tmp")
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        return "failed"


def sync_images(products_list=None, force: bool = False) -> dict:
    """Pre-download every image of every Shopify product into data/shopify_images."""
    rows = products() if products_list is None else list(products_list)
    urls = []
    for product in rows:
        if not isinstance(product, dict):
            continue
        for url in product.get("images") or []:
            url = str(url or "")
            if image_ok(url) and url not in urls:
                urls.append(url)
    result = {"products": len(rows), "images": len(urls),
              "downloaded": 0, "cached": 0, "failed": 0}
    for url in urls:
        result[download_image(url, force=force)] += 1
    return result


def checkout_lines(lines: list) -> str:
    """Shopify checkout address for several variants and counts at once."""
    clean = []
    total = 0
    for line in lines or []:
        if not isinstance(line, dict):
            continue
        variant_id = str(line.get("merchandiseId") or "")
        if not VARIANT_ID_RE.match(variant_id):
            continue
        try:
            count = int(line.get("quantity") or 1)
        except (TypeError, ValueError):
            count = 1
        count = min(max(count, 1), MAX_QUANTITY)
        if total + count > MAX_QUANTITY:
            count = MAX_QUANTITY - total
        if count < 1:
            continue
        clean.append({"merchandiseId": variant_id, "quantity": count})
        total += count
    if not clean:
        raise ShopifyError("The cart is empty.")
    data = _post({
        "query": CART_CREATE_MUTATION,
        "variables": {"lines": clean},
    })
    result = ((data.get("data") or {}).get("cartCreate") or {})
    problems = result.get("userErrors") or []
    if problems:
        message = str((problems[0] or {}).get("message") or "Shopify could not start checkout.")
        if _stock_shortage(message):
            raise StockError(message)
        raise ShopifyError(message)
    url = str((result.get("cart") or {}).get("checkoutUrl") or "")
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not (host == _domain() or host.endswith(".myshopify.com")):
        raise ShopifyError("Shopify did not return a checkout link.")
    return url


def checkout_url(variant_id: str, quantity: int = 1) -> str:
    """Shopify checkout address for one variant (Shop Pay shows there)."""
    if not VARIANT_ID_RE.match(str(variant_id or "")):
        raise ShopifyError("Unknown product.")
    try:
        count = int(quantity)
    except (TypeError, ValueError):
        count = 1
    count = min(max(count, 1), MAX_QUANTITY)
    return checkout_lines([{"merchandiseId": variant_id, "quantity": count}])
