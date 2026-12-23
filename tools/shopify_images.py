"""Pre-download every image of every product in the Shopify store.

Run this on the server (it reads site.env for the store token):

    /var/www/thecg.net/.venv/bin/python tools/shopify_images.py
    /var/www/thecg.net/.venv/bin/python tools/shopify_images.py --refresh

The images are saved in data/shopify_images and served from /shopify/img/<name>.
A missing image is downloaded; an image already saved is kept unless --refresh
is given. Run it from the daily cron job to pick up new products and pictures.
"""

from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _load_env() -> None:
    """Load site.env beside app.py or in deploy/ without overriding env vars."""
    for path in (os.path.join(ROOT, "site.env"), os.path.join(ROOT, "deploy", "site.env")):
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    name, _, value = line.partition("=")
                    name = name.strip()
                    value = value.strip().strip('"').strip("'")
                    if name and value and name not in os.environ:
                        os.environ[name] = value
        except OSError:
            continue
        return


def main() -> int:
    parser = argparse.ArgumentParser(description="Pre-download Shopify store images.")
    parser.add_argument("--refresh", action="store_true",
                        help="download every image again, even when it is saved")
    args = parser.parse_args()

    _load_env()
    from grader import shopify_store

    if not shopify_store.configured():
        print("SHOPIFY_STOREFRONT_TOKEN is not set. Images were not downloaded.")
        return 1
    try:
        rows = shopify_store.products()
    except shopify_store.ShopifyError as exc:
        print("Could not read the Shopify products: %s" % exc)
        return 1
    result = shopify_store.sync_images(rows, force=args.refresh)
    print("Shopify products: %(products)d · images: %(images)d · downloaded: %(downloaded)d"
          " · already saved: %(cached)d · failed: %(failed)d" % result)
    print("Folder: %s" % shopify_store.images_folder())
    return 0 if result["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
