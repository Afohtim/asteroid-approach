import shutil

import pytest

import migrate as script
from migrate import MIGRATIONS, MigrationError, migrate, read_migrations

ALL = [m.name for m in read_migrations()]


@pytest.fixture
def empty(connect):
    """A connection to a database with no tables."""
    return connect()


@pytest.fixture
def folder(tmp_path):
    """A copy of the real migrations that a test can add to."""
    return shutil.copytree(MIGRATIONS, tmp_path / "migrations")


def columns(conn):
    return conn.execute(
        "SELECT table_name, column_name, data_type, is_nullable FROM information_schema.columns"
        " WHERE table_schema = current_schema() ORDER BY 1, 2"
    ).fetchall()


def recorded(conn):
    return [name for (name,) in conn.execute("SELECT name FROM schema_migrations ORDER BY number")]


def run_by_hand(conn, *names):
    """Create tables as they were before migrations were recorded."""
    for name in names:
        conn.execute((MIGRATIONS / f"{name}.sql").read_text())
    conn.commit()


def test_new_database_gets_everything(empty, connect):
    assert migrate(empty) == ALL
    assert recorded(connect()) == ALL  # committed


def test_second_run_does_nothing(empty):
    migrate(empty)
    before = columns(empty)
    assert migrate(empty) == []
    assert columns(empty) == before


@pytest.mark.parametrize("already", [1, 2])
def test_database_from_before_records(empty, connect, already):
    run_by_hand(empty, *ALL[:already])
    empty.execute("INSERT INTO approaches (des, fullname, first_jd) VALUES ('a', 'b', 1)")
    empty.commit()
    assert migrate(empty) == ALL[already:]
    assert recorded(empty) == ALL
    assert empty.execute("SELECT des FROM approaches").fetchall() == [("a",)]


def test_old_and_new_databases_end_up_the_same(empty):
    run_by_hand(empty, ALL[0])
    migrate(empty)
    upgraded = columns(empty)
    empty.execute(
        "DROP TABLE schema_migrations, daily_positions, sky_positions, predictions,"
        " approaches, fetches"
    )
    empty.commit()
    migrate(empty)
    assert columns(empty) == upgraded


def test_only_the_new_file_is_run(empty, folder):
    migrate(empty, folder)
    (folder / f"{len(ALL) + 1:03}_more.sql").write_text("CREATE TABLE more (id integer)")
    assert migrate(empty, folder) == [f"{len(ALL) + 1:03}_more"]


def test_failure_changes_nothing(empty, folder, connect):
    migrate(empty, folder)
    before = columns(empty)
    n = len(ALL)
    (folder / f"{n + 1:03}_good.sql").write_text("CREATE TABLE good (id integer)")
    (folder / f"{n + 2:03}_bad.sql").write_text("CREATE TABLE bad (id nonsense)")
    with pytest.raises(MigrationError, match=f"{n + 2:03}_bad failed"):
        migrate(empty, folder)
    assert columns(connect()) == before
    assert recorded(connect()) == ALL


def test_refuses_a_database_newer_than_the_project(empty):
    migrate(empty)
    empty.execute("INSERT INTO schema_migrations (number, name) VALUES (999, '999_future')")
    empty.commit()
    with pytest.raises(MigrationError, match="has had migration 999"):
        migrate(empty)


@pytest.mark.parametrize(
    "name, message",
    [("notes.sql", "is not named like"), ("001_again.sql", "numbered 1, 2, 3"), ("009_gap.sql", "numbered 1, 2, 3")],
)
def test_refuses_badly_numbered_files(empty, folder, name, message):
    (folder / name).touch()
    with pytest.raises(MigrationError, match=message):
        migrate(empty, folder)


def test_main(database_url, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", database_url)
    assert script.main() == 0
    assert capsys.readouterr().out.splitlines() == [*(f"ran {n}" for n in ALL), "the database is up to date"]
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost:1/none")
    assert script.main() == 1
    assert "error:" in capsys.readouterr().err
    monkeypatch.delenv("DATABASE_URL")
    assert script.main() == 1
