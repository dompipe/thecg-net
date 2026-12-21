#!/usr/bin/env bash
# Keep thecg2 equal to thecg (the origin) by checking the mtime of every file.
#
# Installed at /usr/local/sbin/thecg-mtime-sync.sh on both servers; run as root
# from /etc/cron.d/thecg-mtime-sync every 30 seconds (two cron lines per
# minute). The sync runs only when the two file lists differ.
#
# CAUTION: a changed element will be up on both servers within the next 30
# seconds. The check runs every 30 seconds; until it runs, the servers can show
# different files.
#
# On the origin (thecg, 203.161.39.100) this script lists every file under
# /var/www/ and /opt/ with its path, mtime and size, here and on thecg2
# (__pycache__/, .git/ and *.pyc are skipped, as in the sync). If a list
# differs, it runs /usr/local/sbin/thecg-sync.sh, which copies the origin to
# thecg2 with rsync -az --delete (rsync -a keeps the origin's mtimes) and
# restarts the app on thecg2 whose own code changed. It then lists both sides
# again until the mtimes on thecg2 equal the origin's. Live files that are
# written during the check (data/, cache/, databases, logs) are copied on the
# next run and do not count as an error.
#
# On the mirror (thecg2, 153.79.249.91) the same script asks the origin over
# ssh to run this check and sync; the origin is always the master.
#
# Exit 0: the trees match, or the sync fixed them. Exit 1: an error (the other
# server could not be reached, rsync failed, or files other than live data
# still differ after the sync).
set -u

ORIGIN_IP="203.161.39.100"
MIRROR_IP="153.79.249.91"
PORT="22022"
TARGET="root@$MIRROR_IP"
ORIGIN="root@$ORIGIN_IP"
SYNC="/usr/local/sbin/thecg-sync.sh"
LOCK="/run/lock/thecg-mtime-sync.lock"
LOG="/var/log/thecg-mtime-sync.log"
SSH_OPTS=(-n -o BatchMode=yes -o ConnectTimeout=20 -o StrictHostKeyChecking=yes -o LogLevel=ERROR -p "$PORT")
BASES=(/var/www /opt)

log() {
    printf '%s %s\n' "$(date -u '+%Y-%m-%d %H:%M:%S')" "$*"
}

# Keep the log small during a long outage of the other server.
if [ -f "$LOG" ] && [ "$(stat -c %s "$LOG" 2>/dev/null || echo 0)" -gt 2097152 ]; then
    tail -c 524288 "$LOG" > "$LOG.tmp" && cat "$LOG.tmp" > "$LOG"
    rm -f "$LOG.tmp"
fi

# The mirror asks the origin to do the check, so the origin is always master.
if [ "$(hostname -s)" != "thecg" ]; then
    /usr/bin/ssh "${SSH_OPTS[@]}" "$ORIGIN" "/usr/local/sbin/thecg-mtime-sync.sh"
    rc=$?
    [ "$rc" -eq 0 ] || log "origin check failed (ssh/exit $rc)"
    exit "$rc"
fi

# One check at a time (the origin cron and the mirror cron can ask together).
exec 9>"$LOCK" || exit 1
flock -w 30 9 || exit 0

manifest_local() {
    find "$1" \( -name __pycache__ -o -name .git \) -prune -o -type f ! -name '*.pyc' \
        -printf '%P\t%T@\t%s\n' 2>/dev/null | LC_ALL=C sort
}

manifest_remote() {
    /usr/bin/ssh "${SSH_OPTS[@]}" "$TARGET" \
        "find '$1' \\( -name __pycache__ -o -name .git \\) -prune -o -type f ! -name '*.pyc' -printf '%P\\t%T@\\t%s\\n' 2>/dev/null | LC_ALL=C sort"
}

# True when every remaining difference is a live file that the app can write
# at any time (data/, cache/, databases, logs); the next run copies those.
leftovers_live() {
    diff "$work/local" "$work/remote" | sed -n 's/^[<>] //p' | cut -f1 | awk '
        /(^|\/)(data|cache)\// { next }
        /\.(db|db-wal|db-shm|sqlite|sqlite3|log)$/ { next }
        { bad = 1 }
        END { exit (bad ? 1 : 0) }
    '
}

work=$(mktemp -d) || exit 1
trap 'rm -rf "$work"' EXIT
status=0

for base in "${BASES[@]}"; do
    attempt=0
    while :; do
        manifest_local "$base" > "$work/local"
        if ! manifest_remote "$base" > "$work/remote"; then
            log "could not read the file list of $base on $TARGET"
            status=1
            break
        fi
        if cmp -s "$work/local" "$work/remote"; then
            if [ "$attempt" -gt 0 ]; then
                log "$base synced; mtimes on $TARGET now match origin"
            fi
            break
        fi
        changed=$(diff "$work/local" "$work/remote" | grep -c '^[<>]')
        if [ "$attempt" -ge 2 ]; then
            if leftovers_live; then
                log "$base: only live data files still differ ($changed list line(s)); the next run copies them"
            else
                log "$base still differs after sync ($changed list line(s))"
                status=1
            fi
            break
        fi
        if [ "$attempt" -eq 0 ]; then
            log "$base differs on $TARGET ($changed list line(s)); syncing from origin (caution: a changed element will be up on both servers within the next 30 seconds)"
        fi
        if [ ! -x "$SYNC" ]; then
            log "missing $SYNC"
            status=1
            break
        fi
        # rsync copies the origin's files and mtimes (-a includes -t) and
        # deletes extra files on the mirror; the sync script also restarts
        # changed apps on the mirror.
        "$SYNC" >/dev/null 2>&1
        rc=$?
        [ "$rc" -eq 0 ] || { log "$SYNC failed for $base (exit $rc)"; status=1; }
        attempt=$((attempt + 1))
    done
done

exit "$status"
