#!/usr/bin/env bash
# Sync thecg.net to GitHub main and restart the web app.
#
# Installed at /usr/local/sbin/thecg-git-sync.sh on thecg.net, run as root:
#   thecg-git-sync.sh
#
# It works in the app folder /var/www/thecg.net, which is a git clone of
# https://github.com/dompipe/thecg-net.git on branch main. It fetches main,
# moves the app files to origin/main, restarts thecg.service and prints the
# health reply. It never throws away a server edit: if a tracked file has a
# local change, the sync stops.
#
# Server-only files are not tracked by git and stay as they are:
# deploy/site.env, deploy/thecg-border-id.cron, vapid_private.pem, .venv,
# data/ and cache/.
#
# Exit 0: the app files equal GitHub main, the service is active and
#         /api/health answers.
# Exit 1: the folder is not a git clone of thecg-net, a tracked file has local
#         edits, git failed, the service did not restart, or health did not
#         answer.
set -u

APP="/var/www/thecg.net"
BRANCH="main"
REPO="https://github.com/dompipe/thecg-net.git"
OWNER="carder:www-data"
SERVICE="thecg"
HEALTH="http://127.0.0.1:8000/api/health"
LOG="/var/log/thecg-git-sync.log"
LOCK="/run/lock/thecg-git-sync.lock"

log() {
    printf '%s %s\n' "$(date -u '+%Y-%m-%d %H:%M:%S')" "$*" | tee -a "$LOG"
}

[ "$(id -u)" -eq 0 ] || { echo "run this script as root" >&2; exit 1; }
[ -d "$APP/.git" ] || { echo "missing git clone: $APP" >&2; exit 1; }

exec 9>"$LOCK" || exit 1
flock -w 60 9 || { log "another git sync is running"; exit 1; }

cd "$APP" || exit 1
git config --global --add safe.directory "$APP"

if [ "$(git remote get-url origin 2>/dev/null)" != "$REPO" ]; then
    log "origin is not $REPO; sync stopped"
    exit 1
fi

if ! git diff --quiet || ! git diff --cached --quiet; then
    log "tracked files have local edits in $APP; sync stopped"
    exit 1
fi

before=$(git rev-parse HEAD)
if ! git fetch --quiet origin "$BRANCH"; then
    log "git fetch origin $BRANCH failed"
    exit 1
fi
target=$(git rev-parse "origin/$BRANCH" 2>/dev/null) || {
    log "no origin/$BRANCH after fetch"
    exit 1
}

if [ "$before" != "$target" ]; then
    if ! git reset --hard --quiet "$target"; then
        log "git reset --hard origin/$BRANCH failed"
        exit 1
    fi
    note="updated $before -> $target"
else
    note="already at GitHub main $before"
fi

chown -R "$OWNER" "$APP"
systemctl reset-failed "$SERVICE" >/dev/null 2>&1 || true
if ! systemctl restart "$SERVICE"; then
    log "$note; restart of $SERVICE failed"
    exit 1
fi
sleep 3
if ! systemctl is-active --quiet "$SERVICE"; then
    log "$note; $SERVICE is not active after restart"
    exit 1
fi

reply=$(curl -fsS --max-time 10 "$HEALTH" 2>/dev/null)
if [ -z "$reply" ]; then
    log "$note; restarted, but $HEALTH did not answer"
    exit 1
fi
log "$note; restarted; health $reply"
exit 0
