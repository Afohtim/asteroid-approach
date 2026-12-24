# Asteroid tracker

Stores NASA/JPL close-approach predictions every day, to show how they change.

A `launchd` job runs `scheduling/run_daily.sh` at 10:00, 15:00, 20:00 and at
login. It fetches the next 60 days, saves them to the `asteroid` database and
backs the database up. The log is `~/Library/Logs/asteroid/fetch.log`.

Run the tests with `.venv/bin/pytest`. They need PostgreSQL running and a
database called `asteroid_test`.

## Backups

Backups are in `~/Backups/asteroid`, one file per UTC day. The newest 30 are
kept, plus the first one of every month. They are on the same disk as the
database, so they do not protect against losing the Mac.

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
