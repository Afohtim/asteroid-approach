# Asteroid tracker

Stores NASA/JPL close-approach predictions every day, to show how they change.

A `launchd` job runs `scheduling/run_daily.sh` at 10:00, 15:00, 20:00 and at
login. It fetches the next 60 days, saves them to the `asteroid` database, backs
the database up, uploads the backup to GitHub, then rebuilds and publishes the
website. The log is `~/Library/Logs/asteroid/fetch.log`.

If a later step fails, the fetch is still saved and the other steps still run,
except that a failed backup is not uploaded and a failed site build is not published. Each failure shows a notification.

## Website

Open `site/index.html`. The folder is replaced on every build, so make changes in
`build_site.py` or `site_assets` instead. To rebuild it without a new fetch:

```bash
DATABASE_URL=postgresql://localhost/asteroid .venv/bin/python build_site.py
```

`scheduling/publish_site.sh` copies the built pages to the public repository
`Afohtim/asteroid-site`. Only the contents of `site/` are sent. `site-publish/` is
its working copy. Do not edit it, or the repository on GitHub, by hand.

## Tests

Run the tests with `.venv/bin/pytest`. They need PostgreSQL running and a
database called `asteroid_test`.

## Backups

- **On this Mac:** `~/Backups/asteroid` has one file per UTC day. The newest 30
  are kept, plus the first one of every month.
- **On GitHub:** the private repository `Afohtim/asteroid-backups` has the newest
  backup as `asteroid.sql`. Its Git history keeps every earlier upload. If an
  upload fails, the next run sends whatever is waiting.

`~/Backups/asteroid-github` is the working copy used for uploads. Do not edit it.

## Restoring a backup

These steps put the backup in a new database and keep the current one.

1. Pause the scheduled job and make the PostgreSQL commands available:

   ```bash
   launchctl bootout gui/$(id -u)/local.asteroid.fetch
   export PATH="/opt/homebrew/opt/postgresql@17/bin:$PATH"
   ```

2. Restore into a new database, using the date you want:

   ```bash
   createdb -h localhost asteroid_restored
   pg_restore -h localhost --exit-on-error -d asteroid_restored ~/Backups/asteroid/asteroid-YYYY-MM-DD.dump
   ```

   Or, if the local backups are gone, use the copy on GitHub:

   ```bash
   git clone git@github.com:Afohtim/asteroid-backups.git ~/asteroid-restore
   createdb -h localhost asteroid_restored
   psql -h localhost -d asteroid_restored -v ON_ERROR_STOP=1 --single-transaction -f ~/asteroid-restore/asteroid.sql
   ```

   For an earlier version, find its commit with `git log` in that folder, then
   run `git checkout <commit>` before the `psql` command.

3. Check that it has the days you expect:

   ```bash
   psql -h localhost -d asteroid_restored -c "SELECT fetch_date, row_count FROM fetches ORDER BY fetch_date DESC LIMIT 10"
   ```

4. Swap the databases. The old one is kept as `asteroid_old`. If `asteroid`
   no longer exists, skip the first command.

   ```bash
   psql -h localhost -d postgres -c "ALTER DATABASE asteroid RENAME TO asteroid_old"
   psql -h localhost -d postgres -c "ALTER DATABASE asteroid_restored RENAME TO asteroid"
   ```

5. Turn the schedule back on. This also runs a fetch straight away:

   ```bash
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.asteroid.fetch.plist
   ```
