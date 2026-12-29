# Asteroid tracker

Tracks asteroids and comets that will pass close to Earth in the next 60 days, and
shows how NASA's predictions for them change from day to day. NASA/JPL's public data
only gives the latest prediction, so this project saves a copy every day and compares
them.

**See it live: [afohtim.github.io/asteroid-site](https://afohtim.github.io/asteroid-site/)**

[![The website's main chart, showing 30 approaches by date and distance from Earth, with a line for the current time](docs/screenshot.png)](https://afohtim.github.io/asteroid-site/)

I built this with [Claude Code](https://claude.com/product/claude-code): I chose the
design and approved each step, and it wrote the code and tests.

## How it works

A `launchd` job runs `scheduling/run_daily.sh` at 10:00, 15:00, 20:00 and at login:

1. Fetch the next 60 days from the
   [NASA/JPL close-approach API](https://ssd-api.jpl.nasa.gov/doc/cad.html) and check
   the response.
2. Match each prediction to a known approach, and save it in PostgreSQL. A rerun on
   the same day replaces that day's data. If the match for an object is unclear, that
   object is skipped and logged, and everything else is saved.
3. Ask [JPL Horizons](https://ssd-api.jpl.nasa.gov/doc/horizons.html) where each new or
   changed approach is in the sky, from a day before its closest moment to a day after,
   and once a day until 60 days after it.
4. Back up the database on this Mac and to a private GitHub repository. See
   [Backups and restoring](docs/backups.md).
5. Build the website as plain HTML files, and publish them with GitHub Pages. Its map
   places the Moon with a short formula, which the tests check against NASA's positions.

If a later step fails, the fetch is still saved and the other steps still run, except
that a failed backup is not uploaded and a failed site build is not published. Each
failure shows a notification. The log is `~/Library/Logs/asteroid/fetch.log`.

## Setup

These steps are for a Mac with [Homebrew](https://brew.sh). Run them in the
project folder.

1. Install Python and PostgreSQL, and start PostgreSQL. It will also start at
   login. Use Homebrew's Python, because some older ones cannot verify NASA's
   certificate.

   ```bash
   brew install python@3.12 postgresql@17
   brew services start postgresql@17
   export PATH="/opt/homebrew/opt/postgresql@17/bin:$PATH"
   ```

2. Create the Python environment and install the packages:

   ```bash
   /opt/homebrew/bin/python3.12 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   ```

3. Create the database and its tables:

   ```bash
   createdb -h localhost asteroid
   DATABASE_URL=postgresql://localhost/asteroid .venv/bin/python migrate.py
   ```

4. Create an empty database for the tests. They create the tables themselves.

   ```bash
   createdb -h localhost asteroid_test
   .venv/bin/pytest
   ```

5. Fetch today's predictions:

   ```bash
   DATABASE_URL=postgresql://localhost/asteroid .venv/bin/python fetch_daily.py
   ```

## Everyday commands

On a Mac, run `./asteroid.sh` for a menu, or add a command:

```bash
./asteroid.sh status
```

| Command | What it does |
|---|---|
| `start` | Turns the daily job on. It also does one run now |
| `stop` | Turns the daily job off, until you start it again |
| `status` | Shows what is on, how the last run went, and if the live site is up to date |
| `update` | Does a full run now: fetch, back up, build and publish |
| `local`, `live`, `github` | Open the page on this Mac, the public website, or the code |
| `rebuild` | Rebuilds the page from saved data and opens it, without publishing |
| `publish` | Puts the page on this Mac online |
| `log` | Shows the last three runs |
| `test` | Runs all the tests |

The daily job runs at 10:00, 15:00 and 20:00, and at login. If you move the project,
use `stop`, delete `~/Library/LaunchAgents/local.asteroid.fetch.plist`, and use `start`.

## Changing the database

The tables are defined by the numbered files in `migrations/`. To change them, add the
next file, such as `003_what_it_does.sql`, and never edit one that has been run. Then
back up the database and run `migrate.py` as in step 3 above. It runs only what is
missing, and if anything fails it changes nothing. It is safe to run at any time.

## Website

Open `site/index.html`. The folder is replaced on every build, so make changes in
`build_site.py` or `site_assets` instead. To rebuild it without a new fetch:

```bash
DATABASE_URL=postgresql://localhost/asteroid .venv/bin/python build_site.py
```

`scheduling/publish_site.sh` copies the built pages to the public repository
`Afohtim/asteroid-site`. Only the contents of `site/` are sent. `site-publish/` is
its working copy. Do not edit it, or the repository on GitHub, by hand. That
repository's README is `site_assets/README.md`.

`site_assets/preview.png` is the picture shown when a link to the site is shared. It is
`docs/preview.svg` saved as a 1200 by 630 PNG.

## Tests

Run the tests with `.venv/bin/pytest`. They need PostgreSQL running and a
database called `asteroid_test`.

The test of the map's date slider also needs [Node.js](https://nodejs.org), and is
skipped without it.

The scripts look for PostgreSQL's commands where Homebrew puts them. Set `PG_BIN` if
they are somewhere else, and `TEST_DATABASE_URL` if the test database needs a
different address. The tests also need `git` and `rsync`. For example, on Debian or
Ubuntu with PostgreSQL 17:

```bash
PG_BIN=/usr/lib/postgresql/17/bin .venv/bin/pytest
```

GitHub Actions also runs them on Linux after every push. The steps are in
`.github/workflows/tests.yml`.
