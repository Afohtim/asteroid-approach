# Backups and restoring

The daily job backs up the database after each successful fetch.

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

   Then add any tables that are newer than the backup:

   ```bash
   DATABASE_URL=postgresql://localhost/asteroid_restored .venv/bin/python migrate.py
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

Back to the [README](../README.md).
