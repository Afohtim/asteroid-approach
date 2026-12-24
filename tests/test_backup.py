import os
import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from psycopg.conninfo import make_conninfo

SCRIPT = Path(__file__).parent.parent / "scheduling/backup.sh"


@pytest.fixture
def backup(tmp_path, database_url):
    def _backup(url=database_url):
        env = os.environ | {"DATABASE_URL": url, "BACKUP_DIR": str(tmp_path)}
        return subprocess.run([SCRIPT], env=env, capture_output=True, text=True)

    return _backup


def file_name(day):
    return f"asteroid-{day}.dump"


def today():
    return datetime.now(timezone.utc).date()


def names(folder):
    return sorted(path.name for path in folder.iterdir())


def test_replaces_the_same_days_backup(backup, conn, tmp_path):
    target = tmp_path / file_name(today())
    target.write_text("earlier backup")
    result = backup()
    assert result.returncode == 0, result.stderr
    assert names(tmp_path) == [target.name]
    assert target.read_bytes().startswith(b"PGDMP")


def test_keeps_newest_30_and_first_of_each_month(backup, tmp_path):
    days = [today() - timedelta(days=n) for n in range(100)]
    for day in days:
        (tmp_path / file_name(day)).touch()
    (tmp_path / "notes.txt").touch()

    assert backup().returncode == 0

    first_of_month = {}
    for day in sorted(days):
        first_of_month.setdefault((day.year, day.month), day)
    expected = {file_name(day) for day in [*days[:30], *first_of_month.values()]}
    assert set(names(tmp_path)) == expected | {"notes.txt"}


def test_running_again_keeps_monthly_backups(backup, tmp_path):
    for day in [date(2020, 1, 5), date(2020, 1, 6), date(2020, 2, 1)]:
        (tmp_path / file_name(day)).touch()
    for n in range(30):
        (tmp_path / file_name(today() - timedelta(days=n))).touch()

    backup()
    after_first = names(tmp_path)
    backup()
    assert names(tmp_path) == after_first
    assert after_first[:2] == ["asteroid-2020-01-05.dump", "asteroid-2020-02-01.dump"]
    assert len(after_first) == 32


def test_failure_leaves_every_backup_alone(backup, database_url, tmp_path):
    for n in range(40):
        (tmp_path / file_name(today() - timedelta(days=n))).write_text("good")
    before = names(tmp_path)

    result = backup(make_conninfo(database_url, dbname="asteroid_missing"))

    assert result.returncode != 0
    assert "does not exist" in result.stderr
    assert names(tmp_path) == before
    assert (tmp_path / file_name(today())).read_text() == "good"
