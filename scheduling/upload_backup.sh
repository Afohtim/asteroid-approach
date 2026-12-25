#!/bin/bash
# Commit the newest local backup to a private Git repository, as plain SQL.
# Git stores only the changes, and its history keeps every earlier version.

set -euo pipefail

PG_BIN="${PG_BIN:-/opt/homebrew/opt/postgresql@17/bin}"
BACKUP_DIR="${BACKUP_DIR:-$HOME/Backups/asteroid}"
UPLOAD_DIR="${UPLOAD_DIR:-$HOME/Backups/asteroid-github}"
UPLOAD_REMOTE="${UPLOAD_REMOTE:-git@github.com:Afohtim/asteroid-backups.git}"
# Not a real person's address, so that GitHub does not count these automatic
# commits as anyone's contributions. Uploading uses the SSH key, not this.
AUTHOR_NAME="Asteroid tracker bot"
AUTHOR_EMAIL="bot@asteroid.invalid"
# Fail instead of waiting for a password or a dead connection.
export GIT_TERMINAL_PROMPT=0
export GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=20 -o ServerAliveInterval=15"

# The names sort by date, so the last one is the newest.
newest=""
for file in "$BACKUP_DIR"/asteroid-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].dump; do
    newest="$file"
done
if [[ ! -f "$newest" ]]; then
    echo "error: no backup found in $BACKUP_DIR" >&2
    exit 1
fi

if [[ ! -d "$UPLOAD_DIR/.git" ]]; then
    git clone --quiet "$UPLOAD_REMOTE" "$UPLOAD_DIR"
fi
cd "$UPLOAD_DIR"

"$PG_BIN/pg_restore" --no-owner --no-privileges --file=asteroid.sql "$newest"
git add asteroid.sql
if ! git diff --cached --quiet; then
    git -c user.name="$AUTHOR_NAME" -c user.email="$AUTHOR_EMAIL" \
        commit --quiet -m "Backup $(basename "$newest" .dump)"
fi

# Also sends commits left over from failed uploads. Never forced, so the
# history already uploaded cannot be overwritten.
git push --quiet origin HEAD:main
echo "uploaded $(basename "$newest") to $UPLOAD_REMOTE"
