#!/usr/bin/env bash
# Keep thecg2 equal to this server and restart the apps whose code changed.
#
# Installed at /usr/local/sbin/thecg-sync.sh on thecg.net (server 203.161.39.100),
# run as root. lsyncd runs it a few seconds after a file under /var/www/ or
# /opt/ changes. The mtime cron on both servers
# (/usr/local/sbin/thecg-mtime-sync.sh, every 30 seconds) also calls this script
# when its file lists differ; that cron replaces the old
# thecg-sync.timer, which is disabled on thecg.
#
# It mirrors /var/www/ and /opt/ to thecg2 with rsync -az --delete. On thecg2 a
# service is restarted only when a file of its own app changed outside the live
# data folders (data/, cache/) and is not a database or log file. Live database
# writes are copied across without restarting anything.
#
# Photos kept for signed-in users are never deleted. The site answers on both
# servers, so a photo upload can be saved on thecg2 itself. Before the push,
# every picture that only thecg2 has under thecg.net/data/pictures/ is copied
# back to this server; the push then protects that folder from deletion on
# thecg2. A picture saved on thecg2 during a sync is kept and comes back on the
# next sync.
#
# Account files written on thecg2 (a passkey account made there, a new list, a
# profile edit) are copied back to this server before the push as well. That
# pull covers the keyed data folders agreements, lists, passkeys, profiles,
# sales, sellers, stores and usage, and only the files that changed on thecg2
# since the last sync. A file that is newer here is not changed. A file deleted
# here keeps its old mtime on thecg2, so the deletion still reaches thecg2.
#
# Exit 0: the other server was reached. rsync codes 0, 23 and 24 are accepted
#         (23 and 24 mean a live file changed during the copy; it is logged and
#         the next event or timer run copies it).
# Exit 1: the other server could not be reached or its restart failed.
#         lsyncd retries after its delay.
set -u

TARGET="root@153.79.249.91"
PORT="22022"
LOCK="/run/lock/thecg-sync.lock"
LOG="/var/log/thecg-sync.log"
RSYNC_OPTS=(-az --delete --itemize-changes --exclude=__pycache__/ --exclude=*.pyc --exclude=.git/
            --filter='P /thecg.net/data/pictures/' --filter='P /thecg.net/data/pictures/***')
PICTURES="/var/www/thecg.net/data/pictures/"
PULL_OPTS=(-az --ignore-existing --itemize-changes)
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=20 -o StrictHostKeyChecking=yes -o LogLevel=ERROR -p "$PORT")
SSH_CMD="/usr/bin/ssh ${SSH_OPTS[*]}"

log() {
    printf '%s %s\n' "$(date -u '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG"
}

# One sync at a time: lsyncd and the timer can ask together. A trigger that
# arrives during a sync waits for the lock, then runs and copies its change.
exec 9>"$LOCK" || exit 0
flock -w 30 9 || exit 0

# Keep the log small during a long outage of the other server.
if [ -f "$LOG" ] && [ "$(stat -c %s "$LOG" 2>/dev/null || echo 0)" -gt 2097152 ]; then
    tail -n 500 "$LOG" > "$LOG.tmp" && mv -f "$LOG.tmp" "$LOG"
fi

out_file=$(mktemp) || exit 1
err_file=$(mktemp) || exit 1
paths_file=$(mktemp) || exit 1
pull_file=$(mktemp) || exit 1
trap 'rm -f "$out_file" "$err_file" "$paths_file" "$pull_file"' EXIT
: > "$paths_file"

status=0
report=()

# Photos of signed-in users are kept, wherever the upload landed. Bring back
# every picture that only thecg2 has before the push can delete it there. Only
# files that are missing here are copied; a file on this server is not changed.
if [ -d "$PICTURES" ]; then
    /usr/bin/rsync "${PULL_OPTS[@]}" -e "$SSH_CMD" "$TARGET:$PICTURES" "$PICTURES" > "$out_file" 2> "$err_file"
    rc=$?
    case "$rc" in
        0|23|24) ;;
        *) status=1 ;;
    esac
    if [ -s "$err_file" ]; then
        log "pull pictures rc=$rc: $(tail -n 2 "$err_file" | tr '\n' ' ')"
    fi
    copied=$(grep -c '^>f' "$out_file" || true)
    if [ "$copied" -gt 0 ]; then
        log "pulled $copied picture file(s) from $TARGET"
    fi
fi

# Account files written on thecg2 (a passkey account made there, a new list, a
# profile edit) are copied back here before the push can delete them. Only the
# files that changed on thecg2 since the last sync are pulled, and a file that
# is newer here is not changed. Aggregate day files (analytics, presence,
# search) are not pulled, because both servers write them.
ACCOUNT_DATA="/var/www/thecg.net/data/"
ACCOUNT_DIRS="agreements lists passkeys profiles sales sellers stores usage"
ACCOUNT_REF="/var/lib/thecg-sync/since"
if [ -d "$ACCOUNT_DATA" ]; then
    if /usr/bin/ssh "${SSH_OPTS[@]}" "$TARGET" "test -f '$ACCOUNT_REF'" 2>/dev/null; then
        if /usr/bin/ssh "${SSH_OPTS[@]}" "$TARGET" \
            "cd '$ACCOUNT_DATA' && for d in $ACCOUNT_DIRS; do [ -d \"\$d\" ] && find \"\$d\" -type f -newer '$ACCOUNT_REF' -printf '%p\\0'; done" \
            > "$pull_file" 2> "$err_file"; then
            if [ -s "$pull_file" ]; then
                /usr/bin/rsync -azi --update --from0 --files-from="$pull_file" -e "$SSH_CMD" \
                    "$TARGET:$ACCOUNT_DATA" "$ACCOUNT_DATA" > "$out_file" 2> "$err_file"
                rc=$?
                case "$rc" in
                    0|23|24) ;;
                    *) status=1 ;;
                esac
                pulled=$(grep -c '^>f' "$out_file" || true)
                if [ "$pulled" -gt 0 ]; then
                    log "pulled $pulled data file(s) from $TARGET"
                fi
                if [ -s "$err_file" ]; then
                    log "pull data rc=$rc: $(tail -n 2 "$err_file" | tr '\n' ' ')"
                fi
            fi
        else
            status=1
            log "pull data: could not list changed files on $TARGET"
        fi
    fi
    # Move the reference time on thecg2 on after a good run. A file that
    # reaches thecg2 during this run stays newer and is copied next time.
    if [ "$status" -eq 0 ]; then
        if ! /usr/bin/ssh "${SSH_OPTS[@]}" "$TARGET" \
            "install -d -m 700 /var/lib/thecg-sync && touch '$ACCOUNT_REF'" 2> "$err_file"; then
            status=1
            log "pull data: could not update the reference on $TARGET: $(tail -n 2 "$err_file" | tr '\n' ' ')"
        fi
    fi
fi

for base in /var/www/ /opt/; do
    /usr/bin/rsync "${RSYNC_OPTS[@]}" -e "$SSH_CMD" "$base" "$TARGET:$base" > "$out_file" 2> "$err_file"
    rc=$?
    report+=("$base rc=$rc")
    # Itemized lines on stdout name every file that was copied or removed.
    # The item flag is 11 characters wide, then one space, then the path.
    # Lines that start with '.' are metadata-only updates (mtime, permissions)
    # and do not restart an app.
    if [ -s "$out_file" ]; then
        grep -v '^\.' "$out_file" | cut -c13- >> "$paths_file"
    fi
    if [ -s "$err_file" ]; then
        log "rsync $base rc=$rc: $(tail -n 2 "$err_file" | tr '\n' ' ')"
    fi
    case "$rc" in
        0|23|24) ;;
        *) status=1 ;;
    esac
done

changed=$(wc -l < "$paths_file")
services=$(awk '
    /(^|\/)(data|cache)\// { next }
    /\.(db|db-wal|db-shm|sqlite|sqlite3|log)$/ { next }
    /^thecg\.net\// { print "thecg.service"; next }
    /^streetwalk\.org\// { print "promenade-streetwalk.service"; next }
    /^adr\.best\// { print "mephisto-tre.service"; next }
' "$paths_file" | sort -u | tr '\n' ' ')
services=${services% }

note="no restart"
if [ -n "$services" ]; then
    if /usr/bin/ssh "${SSH_OPTS[@]}" "$TARGET" "systemctl restart $services" >> "$LOG" 2>&1; then
        note="restarted on $TARGET: $services"
    else
        note="restart failed on $TARGET: $services"
        status=1
    fi
fi
log "sync ${report[*]} changed=$changed: $note"
exit "$status"
