#!/bin/bash
# Back up the database to one file per UTC day, then remove old backups.
# Keeps the newest 30 files, plus the first one of every month.

set -euo pipefail

PG_BIN="${PG_BIN:-/opt/homebrew/opt/postgresql@17/bin}"
DATABASE_URL="${DATABASE_URL:-postgresql://localhost/asteroid}"
BACKUP_DIR="${BACKUP_DIR:-$HOME/Backups/asteroid}"
KEEP_NEWEST=30

mkdir -p "$BACKUP_DIR"
cd "$BACKUP_DIR"

name="asteroid-$(date -u +%F).dump"
temporary="$(mktemp ./.unfinished.XXXXXX)"
trap 'rm -f "$temporary"' EXIT

"$PG_BIN/pg_dump" --format=custom --dbname="$DATABASE_URL" --file="$temporary"
# Read the whole file back before it can replace an earlier backup.
"$PG_BIN/pg_restore" --file=/dev/null "$temporary"
mv -f "$temporary" "$name"
echo "backed up to $BACKUP_DIR/$name"

# The names sort by date, so this goes from oldest to newest.
files=(asteroid-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].dump)
previous_month=""
for ((i = 0; i < ${#files[@]} - KEEP_NEWEST; i++)); do
    month="${files[i]:9:7}"
    if [[ "$month" == "$previous_month" ]]; then
        rm -f "${files[i]}"
        echo "removed old backup ${files[i]}"
    fi
    previous_month="$month"
done
