#!/usr/bin/env bash
# Set safe read-only permissions on the deployed app files of thecg.net.
#
# Run as root after unzip on thecg and on thecg2:
#   bash deploy/set-permissions.sh [app folder]
#
# App files become root-owned 644 (read-only for the app user and for everyone
# else), and app folders become root-owned 755. data/, cardsight.key,
# deploy/site.env, .venv and __pycache__ folders are not touched.
set -eu

APP="${1:-/var/www/thecg.net}"
[ -d "$APP" ] || { echo "missing app folder: $APP" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || { echo "run this script as root" >&2; exit 1; }
cd "$APP"

# The app root holds the root-owned app files; only data/ and cache/ are writable.
chown root:root "$APP"
chmod 755 "$APP"

# Top-level app files (also read the list from carder.zip when it is present)
# and the deploy archive.
TOP="app.py passenger_wsgi.py requirements.txt README.md borders.csv"
if [ -f carder.zip ] && command -v unzip >/dev/null 2>&1; then
    TOP="$TOP $(unzip -Z1 carder.zip 2>/dev/null | grep -v '/' | tr '\n' ' ')"
fi
for file in $TOP carder.zip; do
    [ -f "$file" ] || continue
    chown root:root "$file" && chmod 644 "$file"
done

# App folders and files. Skip runtime bytecode caches and the server's site.env.
for dir in grader templates static tools samples deploy; do
    [ -d "$dir" ] || continue
    find "$dir" -path '*/__pycache__' -prune -o -type d \
        -exec chown root:root {} + -exec chmod 755 {} +
    find "$dir" \( -path '*/__pycache__' -o -path "$dir/site.env" \) -prune -o -type f \
        -exec chown root:root {} + -exec chmod 644 {} +
done

echo "permissions set on $APP"
