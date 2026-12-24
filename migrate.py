"""Bring a database up to date by running the migrations it has not had yet.

Each file in migrations/ is one change, named like 003_what_it_does.sql. Files
that have been run must not be edited: add a new one instead.
"""

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import psycopg

MIGRATIONS = Path(__file__).parent / "migrations"
FILE_NAME = re.compile(r"(\d{3})_\w+\.sql", re.ASCII)
LOCK_ID = 2461398  # any fixed number, shared by every run of this script

# Databases from before this script have no record of what was run. These tables
# show it. Later migrations are always recorded, so they do not belong here.
MADE_BEFORE_RECORDS = {1: "fetches", 2: "sky_positions"}


class MigrationError(Exception):
    """The migrations do not fit together, or do not fit the database."""


@dataclass(frozen=True)
class Migration:
    number: int
    name: str
    sql: str


def read_migrations(folder: Path = MIGRATIONS) -> list[Migration]:
    migrations = []
    for path in sorted(folder.glob("*.sql")):
        match = FILE_NAME.fullmatch(path.name)
        if not match:
            raise MigrationError(f"{path.name} is not named like 003_what_it_does.sql")
        migrations.append(Migration(int(match[1]), path.stem, path.read_text("utf-8")))
    numbers = [m.number for m in migrations]
    if not numbers or numbers != list(range(1, len(numbers) + 1)):
        raise MigrationError(f"migrations must be numbered 1, 2, 3 and so on, got {numbers}")
    return migrations


def migrate(conn: psycopg.Connection, folder: Path = MIGRATIONS) -> list[str]:
    """Run what is missing, all or nothing. Returns the names of what was run."""
    migrations = read_migrations(folder)
    with conn.transaction():
        # Make a second run started at the same time wait for this one.
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))
        if not _exists(conn, "schema_migrations"):
            _start_record(conn, migrations)
        done = {n for (n,) in conn.execute("SELECT number FROM schema_migrations")}
        unknown = done.difference(m.number for m in migrations)
        if unknown:
            raise MigrationError(
                f"the database has had migration {max(unknown)}, which this copy of the"
                " project does not have. Update the project first"
            )
        missing = [m for m in migrations if m.number not in done]
        for migration in missing:
            try:
                conn.execute(migration.sql)
            except psycopg.Error as error:
                raise MigrationError(f"{migration.name} failed: {error}") from error
            _record(conn, migration)
    return [m.name for m in missing]


def _start_record(conn: psycopg.Connection, migrations: list[Migration]) -> None:
    conn.execute(
        """
        CREATE TABLE schema_migrations (
            number  integer PRIMARY KEY,
            name    text NOT NULL,
            run_at  timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    for migration in migrations:
        table = MADE_BEFORE_RECORDS.get(migration.number)
        if table and _exists(conn, table):
            _record(conn, migration)


def _record(conn: psycopg.Connection, migration: Migration) -> None:
    conn.execute(
        "INSERT INTO schema_migrations (number, name) VALUES (%s, %s)",
        (migration.number, migration.name),
    )


def _exists(conn: psycopg.Connection, table: str) -> bool:
    return conn.execute("SELECT to_regclass(%s) IS NOT NULL", (table,)).fetchone()[0]


def main() -> int:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        print("error: DATABASE_URL is not set", file=sys.stderr)
        return 1
    try:
        with psycopg.connect(database_url) as conn:
            names = migrate(conn)
    except (MigrationError, psycopg.Error) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    for name in names:
        print(f"ran {name}")
    print("the database is up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
