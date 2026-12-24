#!/bin/bash
# Run the daily fetch, sky positions, backup, upload, site build and publishing from launchd.
# Output goes to the log set in the job file.

PROJECT="$(cd "$(dirname "$0")/.." && pwd)" || exit 1
PG_BIN="${PG_BIN:-/opt/homebrew/opt/postgresql@17/bin}"
export DATABASE_URL="${DATABASE_URL:-postgresql://localhost/asteroid}"
status=0

log() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') $*"
}

# Usage: report <fetch, sky positions, backup, upload, site build or publishing> <reason>
report() {
    log "FAILED: $2"
    osascript -e 'display notification "See ~/Library/Logs/asteroid/fetch.log" with title "Asteroid '"$1"' failed"'
    status=1
}

log "starting"

# At login, PostgreSQL may still be starting.
for _ in {1..60}; do
    "$PG_BIN/pg_isready" -q -d "$DATABASE_URL" && break
    sleep 1
done
if ! "$PG_BIN/pg_isready" -q -d "$DATABASE_URL"; then
    report fetch "PostgreSQL is not ready"
    exit 1
fi

# Without a new fetch there is nothing to back up or show.
# caffeinate stops the Mac going to sleep halfway through.
if ! caffeinate -i "$PROJECT/.venv/bin/python" "$PROJECT/fetch_daily.py" 2>&1; then
    report fetch "fetch_daily.py reported an error"
    exit 1
fi

# From here the fetch is saved. A failure is reported, but does not stop the
# steps that do not depend on it.
if ! caffeinate -i "$PROJECT/.venv/bin/python" "$PROJECT/fetch_sky.py" 2>&1; then
    report "sky positions" "fetch_sky.py reported an error; the next run tries again"
fi

if ! "$PROJECT/scheduling/backup.sh" 2>&1; then
    report backup "backup.sh reported an error; the fetch itself was saved"
elif ! caffeinate -i "$PROJECT/scheduling/upload_backup.sh" 2>&1; then
    report upload "upload_backup.sh reported an error; the local backup was saved"
fi

# The site comes last, so that nothing it does can hold up the fetch or the backups.
if ! caffeinate -i "$PROJECT/.venv/bin/python" "$PROJECT/build_site.py" 2>&1; then
    report "site build" "build_site.py reported an error; the previous site was kept"
elif ! caffeinate -i "$PROJECT/scheduling/publish_site.sh" 2>&1; then
    report publishing "publish_site.sh reported an error; the site on this Mac is up to date"
fi

[[ $status == 0 ]] && log "done" || log "finished with errors"
exit $status
