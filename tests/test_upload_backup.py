"""These tests upload to a temporary local repository, never to GitHub."""

import os
import subprocess
from pathlib import Path

import pytest

SCHEDULING = Path(__file__).parent.parent / "scheduling"


def git(folder, *args):
    result = subprocess.run(
        ["git", "-C", folder, "-c", "user.name=Test", "-c", "user.email=test@example.test", *args],
        capture_output=True, text=True, check=True,
    )
    return result.stdout.strip()


@pytest.fixture
def remote(tmp_path):
    path = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--quiet", "--bare", "-b", "main", path], check=True)
    return path


@pytest.fixture
def run(tmp_path, remote, database_url):
    def _run(script):
        env = os.environ | {
            "DATABASE_URL": database_url,
            "BACKUP_DIR": str(tmp_path / "backups"),
            "UPLOAD_DIR": str(tmp_path / "clone"),
            "UPLOAD_REMOTE": str(remote),
        }
        return subprocess.run([SCHEDULING / script], env=env, capture_output=True, text=True)

    return _run


@pytest.fixture
def add_day(conn, run):
    """Save one more fetch and back it up locally.

    Use days long past. Backups also contain the time they were made, so a day that is
    today would be found in all of them.
    """

    def _add_day(day):
        conn.execute(
            "INSERT INTO fetches (fetch_date, fetched_at, window_start, window_end,"
            " max_dist_au, api_version, row_count)"
            " VALUES (%(day)s, now(), %(day)s, %(day)s, 0.05, '1.5', 1)",
            {"day": day},
        )
        conn.commit()
        result = run("backup.sh")
        assert result.returncode == 0, result.stderr

    return _add_day


def commit_count(remote):
    return int(git(remote, "rev-list", "--count", "main"))


def test_uploads_plain_sql(add_day, run, remote):
    add_day("2020-12-24")
    result = run("upload_backup.sh")
    assert result.returncode == 0, result.stderr
    assert git(remote, "ls-tree", "--name-only", "main") == "asteroid.sql"
    uploaded = git(remote, "show", "main:asteroid.sql")
    assert "2020-12-24" in uploaded
    assert "OWNER TO" not in uploaded


def test_commits_are_made_by_the_bot(add_day, run, remote):
    # GitHub would count them as the owner's contributions otherwise.
    add_day("2020-12-24")
    run("upload_backup.sh")
    people = git(remote, "log", "--format=%an <%ae>%n%cn <%ce>", "main").splitlines()
    assert people == ["Asteroid tracker bot <bot@asteroid.invalid>"] * 2


def test_history_keeps_earlier_versions(add_day, run, remote):
    add_day("2020-12-24")
    run("upload_backup.sh")
    add_day("2020-12-25")
    run("upload_backup.sh")
    assert commit_count(remote) == 2
    assert "2020-12-25" in git(remote, "show", "main:asteroid.sql")
    assert "2020-12-25" not in git(remote, "show", "main~1:asteroid.sql")


def test_failed_upload_is_sent_next_time(add_day, run, remote):
    add_day("2020-12-24")
    run("upload_backup.sh")

    offline = remote.rename(remote.with_name("offline.git"))
    add_day("2020-12-25")
    assert run("upload_backup.sh").returncode != 0

    offline.rename(remote)
    add_day("2020-12-26")
    assert run("upload_backup.sh").returncode == 0
    assert commit_count(remote) == 3


def test_never_overwrites_uploaded_history(add_day, run, remote, tmp_path):
    add_day("2020-12-24")
    run("upload_backup.sh")

    other = tmp_path / "other"
    subprocess.run(["git", "clone", "--quiet", remote, other], check=True)
    git(other, "commit", "--quiet", "--allow-empty", "-m", "from elsewhere")
    git(other, "push", "--quiet", "origin", "main")
    uploaded = git(remote, "rev-parse", "main")

    add_day("2020-12-25")
    assert run("upload_backup.sh").returncode != 0
    assert git(remote, "rev-parse", "main") == uploaded


def test_needs_a_local_backup(run):
    result = run("upload_backup.sh")
    assert result.returncode == 1
    assert "no backup found" in result.stderr
