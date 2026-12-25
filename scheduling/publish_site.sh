#!/bin/bash
# Publish the built website by pushing it to a PUBLIC Git repository.
# Only the contents of the site folder are sent.

set -euo pipefail

PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
SITE_DIR="${SITE_DIR:-$PROJECT/site}"
PUBLISH_DIR="${PUBLISH_DIR:-$PROJECT/site-publish}"
PUBLISH_REMOTE="${PUBLISH_REMOTE:-git@github.com:Afohtim/asteroid-site.git}"
# Not a real person's address, so that GitHub does not count these automatic
# commits as anyone's contributions. Uploading uses the SSH key, not this.
AUTHOR_NAME="Asteroid tracker bot"
AUTHOR_EMAIL="bot@asteroid.invalid"
# Fail instead of waiting for a password or a dead connection.
export GIT_TERMINAL_PROMPT=0
export GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=20 -o ServerAliveInterval=15"

# build_site.py leaves this marker, so nothing else can be published by mistake.
if [[ ! -f "$SITE_DIR/.asteroid-site" || ! -f "$SITE_DIR/index.html" ]]; then
    echo "error: $SITE_DIR is not a built site" >&2
    exit 1
fi

if [[ ! -d "$PUBLISH_DIR/.git" ]]; then
    git clone --quiet "$PUBLISH_REMOTE" "$PUBLISH_DIR"
fi

# Pages that no longer exist are removed. Git's own folder is left alone.
rsync -a --delete --exclude=/.git --exclude=/.asteroid-site "$SITE_DIR/" "$PUBLISH_DIR/"
cd "$PUBLISH_DIR"
touch .nojekyll # tells GitHub Pages to serve the files as they are
git add --all
if ! git diff --cached --quiet; then
    git -c user.name="$AUTHOR_NAME" -c user.email="$AUTHOR_EMAIL" \
        commit --quiet -m "Update site $(date -u '+%Y-%m-%d')"
fi

# Also sends commits left over from failed attempts. Never forced.
git push --quiet origin HEAD:main
echo "published the site to $PUBLISH_REMOTE"
