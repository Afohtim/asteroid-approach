#!/bin/bash
# Run the daily fetch, backup and upload from launchd. Output goes to the log set in the job file.

PROJECT="$(cd "$(dirname "$0")/.." && pwd)" || exit 1
PG_ISREADY=/opt/homebrew/opt/postgresql@17/bin/pg_isready
export DATABASE_URL="${DATABASE_URL:-postgresql://localhost/asteroid}"

log() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') $*"
}

# Usage: fail <fetch, backup or upload> <reason>
fail() {
    log "FAILED: $2"
    osascript -e 'display notification "See ~/Library/Logs/asteroid/fetch.log" with title "Asteroid '"$1"' failed"'
    exit 1
}

log "starting"

# At login, PostgreSQL may still be starting.
for _ in {1..60}; do
    "$PG_ISREADY" -q -d "$DATABASE_URL" && break
    sleep 1
done
"$PG_ISREADY" -q -d "$DATABASE_URL" || fail fetch "PostgreSQL is not ready"

# caffeinate stops the Mac going to sleep halfway through.
caffeinate -i "$PROJECT/.venv/bin/python" "$PROJECT/fetch_daily.py" 2>&1 \
    || fail fetch "fetch_daily.py reported an error"

"$PROJECT/scheduling/backup.sh" 2>&1 \
    || fail backup "backup.sh reported an error; the fetch itself was saved"

caffeinate -i "$PROJECT/scheduling/upload_backup.sh" 2>&1 \
    || fail upload "upload_backup.sh reported an error; the local backup was saved"

log "done"
