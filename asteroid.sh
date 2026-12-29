#!/bin/bash
# Everyday commands for the asteroid tracker, for a Mac.
# Run ./asteroid.sh for a menu, or ./asteroid.sh <command>.

# The Terminal may have settings for other projects. Never use their database or folders.
unset CDPATH SITE_DIR BACKUP_DIR
export DATABASE_URL="postgresql://localhost/asteroid"
PG_BIN="${PG_BIN:-/opt/homebrew/opt/postgresql@17/bin}"
PROJECT="$(cd "$(dirname "$0")" && pwd)" || exit 1

if [[ "$(id -u)" == 0 ]]; then
    echo "Run this without sudo. Otherwise it leaves files that only sudo can change."
    exit 1
fi

JOB="local.asteroid.fetch"
DOMAIN="gui/$(id -u)"
INSTALLED="$HOME/Library/LaunchAgents/$JOB.plist"
RUN="$PROJECT/scheduling/run_daily.sh"
LOG="$HOME/Library/Logs/asteroid/fetch.log"
PAGE="$PROJECT/site/index.html"
LIVE="https://afohtim.github.io/asteroid-site/"
CODE="https://github.com/Afohtim/asteroid-approach"

# Each command below is a function with the name do_<command>.
COMMANDS=(
    "start    Turn the daily job on. It also does one run now"
    "stop     Turn the daily job off, until you start it again"
    "status   Show what is on, how the last run went, and if the live site is up to date"
    "update   Do a full run now: fetch, back up, build and publish"
    "local    Open the page on this Mac"
    "live     Open the public website"
    "github   Open the code on GitHub"
    "rebuild  Rebuild the page from saved data and open it, without publishing"
    "publish  Put the page on this Mac online"
    "log      Show the last three runs"
    "test     Run all the tests"
)

# --- What is going on ---

job_is_on() { launchctl print "$DOMAIN/$JOB" > /dev/null 2>&1; }

postgres_is_on() { "$PG_BIN/pg_isready" -q -d "$DATABASE_URL" 2> /dev/null; }

# Finds a run started by the daily job or by this file.
run_is_going() {
    local path
    path="$(printf '%s' "$RUN" | sed 's/[][\.^$*+?(){}|]/\\&/g')"  # pgrep expects a pattern
    pgrep -u "$(id -u)" -f "^/bin/bash $path\$" > /dev/null
}

need_postgres() {
    postgres_is_on && return
    echo "PostgreSQL is off. Start it with: brew services start postgresql@17"
    return 1
}

wait_for_run() {
    run_is_going || return 0
    echo "A run is going. Waiting for it to finish..."
    while run_is_going; do sleep 1; done
}

log_length() { if [[ -f "$LOG" ]]; then wc -l < "$LOG" | tr -d ' '; else echo 0; fi; }

# Usage: last_starts <count>. The line where the last <count> runs start in the log.
last_starts() { grep -n ' starting$' "$LOG" 2> /dev/null | tail -n "$1" | head -n 1 | cut -d: -f1; }

last_run_worked() { tail -n 1 "$LOG" 2> /dev/null | grep -q ' done$'; }

xml_text() { printf '%s' "$1" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g'; }

# --- Commands ---

do_start() {
    if job_is_on; then
        echo "The daily job is already on."
        return
    fi
    if [[ ! -f "$INSTALLED" ]]; then
        local job_file
        job_file="$(cat "$PROJECT/scheduling/$JOB.plist")" || return 1
        # In newer versions of bash, & would mean the replaced text. Older ones lack the setting.
        shopt -u patsub_replacement 2> /dev/null
        job_file="${job_file//PROJECT_FOLDER/$(xml_text "$PROJECT")}"
        job_file="${job_file//HOME_FOLDER/$(xml_text "$HOME")}"
        mkdir -p "$(dirname "$INSTALLED")"
        printf '%s\n' "$job_file" > "$INSTALLED" || return 1
    fi
    if ! grep -qF "<string>$(xml_text "$RUN")</string>" "$INSTALLED"; then
        echo "The installed job is for a project in another folder. To replace it, delete this"
        echo "file and use start again: $INSTALLED"
        return 1
    fi
    mkdir -p "$(dirname "$LOG")"
    wait_for_run
    launchctl enable "$DOMAIN/$JOB" && launchctl bootstrap "$DOMAIN" "$INSTALLED" || return 1
    echo "The daily job is on, and is doing a run now. Use update to follow it."
}

do_stop() {
    wait_for_run  # stopping the job would cut it off
    # Without this, the job would come back at the next login.
    launchctl disable "$DOMAIN/$JOB" || return 1
    if job_is_on; then
        launchctl bootout "$DOMAIN/$JOB" || return 1
    fi
    echo "The daily job is off. Nothing is fetched or published until you start it again."
}

do_status() {
    if job_is_on; then
        echo "Daily job:   on, at 10:00, 15:00, 20:00 and login"
    else
        echo "Daily job:   off"
    fi
    if postgres_is_on; then echo "PostgreSQL:  on"; else echo "PostgreSQL:  off"; fi

    local last
    last="$(tail -n 1 "$LOG" 2> /dev/null | cut -c1-16)"
    if run_is_going; then
        echo "Last run:    going now"
    elif [[ -z "$last" ]]; then
        echo "Last run:    none yet"
    elif last_run_worked; then
        echo "Last run:    $last, worked"
    else
        echo "Last run:    did not finish cleanly. Use log to see why"
    fi

    local live
    if [[ ! -f "$PAGE" ]]; then
        echo "Live site:   there is no page on this Mac to compare it with"
    elif ! live="$(curl -sf --max-time 10 "$LIVE")"; then
        echo "Live site:   could not be reached"
    elif [[ "$live" == "$(cat "$PAGE")" ]]; then
        echo "Live site:   same as the page on this Mac"
    else
        echo "Live site:   different from the page on this Mac. It can take a few minutes to update"
    fi
}

do_update() {
    local shown total going
    if run_is_going; then
        echo "A run is already going, so this follows it."
        shown="$(last_starts 1)"
        shown=$((${shown:-1} - 1))
    else
        need_postgres || return 1
        mkdir -p "$(dirname "$LOG")"
        shown="$(log_length)"
        if job_is_on; then
            launchctl kickstart "$DOMAIN/$JOB" || return 1
        else
            # Closing the window or pressing Ctrl-C does not stop it halfway.
            nohup /bin/bash "$RUN" >> "$LOG" 2>&1 < /dev/null &
        fi
        # macOS can wait a few seconds before running the same job again.
        for _ in {1..20}; do
            run_is_going || (($(log_length) > shown)) && break
            sleep 1
        done
    fi

    local first=$shown
    while true; do
        run_is_going && going=yes || going=""  # before reading, so no line is missed
        total="$(log_length)"
        if ((total > shown)); then
            sed -n "$((shown + 1)),${total}p" "$LOG"
            shown=$total
        fi
        [[ $going ]] || break
        sleep 1
    done
    if ((shown == first)); then
        echo "The run did not start."
        return 1
    fi
    last_run_worked
}

do_local() {
    if [[ ! -f "$PAGE" ]]; then
        echo "There is no page yet. Use update or rebuild to make one."
        return 1
    fi
    open "$PAGE"
}

do_live() { open "$LIVE"; }

do_github() { open "$CODE"; }

do_rebuild() {
    need_postgres || return 1
    wait_for_run
    "$PROJECT/.venv/bin/python" "$PROJECT/build_site.py" && do_local
}

do_publish() {
    wait_for_run
    "$PROJECT/scheduling/publish_site.sh"
}

do_log() {
    if [[ ! -s "$LOG" ]]; then
        echo "Nothing has run yet."
        return
    fi
    local first
    first="$(last_starts 3)"
    tail -n "+${first:-1}" "$LOG"
}

do_test() {
    need_postgres || return 1
    # Without the address of the real database, no test can reach it by mistake.
    (cd "$PROJECT" && env -u DATABASE_URL .venv/bin/pytest -q)
}

# --- Choosing a command ---

usage() {
    echo "Usage: ./asteroid.sh <command>, or without one for a menu"
    echo
    printf '  %s\n' "${COMMANDS[@]}"
}

is_command() {
    local entry
    for entry in "${COMMANDS[@]}"; do
        [[ "${entry%% *}" == "$1" ]] && return
    done
    return 1
}

menu() {
    local choice n
    while true; do
        echo
        echo "Asteroid tracker"
        for n in "${!COMMANDS[@]}"; do
            printf '%4d  %s\n' $((n + 1)) "${COMMANDS[n]}"
        done
        echo
        read -r -p "Number, or Enter to quit: " choice || { echo; return 0; }
        [[ "$choice" ]] || return 0
        echo
        if [[ "$choice" =~ ^[1-9][0-9]?$ ]] && ((choice <= ${#COMMANDS[@]})); then
            choice="${COMMANDS[choice - 1]%% *}"
        fi
        if ! is_command "$choice"; then
            echo "There is no \"$choice\"."
        elif ! "do_$choice"; then
            echo "That did not work."
        fi
    done
}

case "${1:-}" in
    "") menu ;;
    help | -h | --help) usage ;;
    *)
        if ! is_command "$1"; then
            echo "There is no \"$1\"."
            echo
            usage
            exit 2
        fi
        "do_$1"
        ;;
esac
