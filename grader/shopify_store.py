"""Shopify Storefront API for the external store on thecg.net.

The token and store domain come from the environment (site.env on the server).
The token stays on the server and never goes into a page or carder.zip.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

ENV_TOKEN = "SHOPIFY_STOREFRONT_TOKEN"
ENV_DOMAIN = "SHOPIFY_STORE_DOMAIN"
ENV_VERSION = "SHOPIFY_API_VERSION"
DEFAULT_DOMAIN = "thecardgrader.myshopify.com"
DEFAULT_VERSION = "2026-07"
STORE_URL = "https://thecardgrader.myshopify.com/"
API_TIMEOUT = 12
PRODUCT_LIMIT = 48
VARIANT_ID_RE = re.compile(r"^gid://shopify/ProductVariant/\d{1,20}$")
TOKEN_HEADERS = ("X-Shopify-Access-Token", "X-Shopify-Storefront-Access-Token")


class ShopifyError(Exception):
    """The Shopify store could not be reached or refused the request."""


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
query StoreProducts($first: Int!) {
  products(first: $first) {
    nodes {
      id
      title
      handle
      description
      availableForSale
      onlineStoreUrl
      featuredImage { url altText }
      images(first: 6) { nodes { url altText } }
      priceRange { minVariantPrice { amount currencyCode } }
      variants(first: 10) {
        nodes {
          id
          title
          availableForSale
          price { amount currencyCode }
        }
      }
    }
  }
}
"""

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
            "price": price,
            "price_text": _price_text(price, money.get("currencyCode")),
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
        "available": any(row["available"] for row in variants),
        "url": product_url,
        "image": images[0] if images else "",
        "images": images,
        "variants": variants,
        "price": price,
        "price_text": price_text,
    }


def products(limit: int = PRODUCT_LIMIT) -> list:
    """Products from the Shopify store, in store order."""
    if not configured():
        return []
    data = _post({"query": PRODUCTS_QUERY, "variables": {"first": int(limit)}})
    nodes = ((data.get("data") or {}).get("products") or {}).get("nodes") or []
    rows = []
    for node in nodes:
        product = _product(node)
        if product and product["variants"]:
            rows.append(product)
    return rows


def checkout_url(variant_id: str, quantity: int = 1) -> str:
    """Shopify checkout address for one variant (Shop Pay shows there)."""
    if not VARIANT_ID_RE.match(str(variant_id or "")):
        raise ShopifyError("Unknown product.")
    try:
        count = int(quantity)
    except (TypeError, ValueError):
        count = 1
    count = min(max(count, 1), 10)
    data = _post({
        "query": CART_CREATE_MUTATION,
        "variables": {"lines": [{"merchandiseId": variant_id, "quantity": count}]},
    })
    result = ((data.get("data") or {}).get("cartCreate") or {})
    problems = result.get("userErrors") or []
    if problems:
        message = str((problems[0] or {}).get("message") or "Shopify could not start checkout.")
        raise ShopifyError(message)
    url = str((result.get("cart") or {}).get("checkoutUrl") or "")
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not (host == _domain() or host.endswith(".myshopify.com")):
        raise ShopifyError("Shopify did not return a checkout link.")
    return url
