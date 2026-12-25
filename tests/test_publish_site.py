"""These tests publish to a temporary local repository, never to GitHub."""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scheduling/publish_site.sh"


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
def site(tmp_path):
    folder = tmp_path / "site"
    (folder / "approach").mkdir(parents=True)
    (folder / ".asteroid-site").touch()
    (folder / "index.html").write_text("first")
    (folder / "approach/1.html").write_text("one")
    return folder


@pytest.fixture
def publish(tmp_path, remote, site):
    def _publish():
        env = os.environ | {
            "SITE_DIR": str(site),
            "PUBLISH_DIR": str(tmp_path / "publish"),
            "PUBLISH_REMOTE": str(remote),
        }
        return subprocess.run([SCRIPT], env=env, capture_output=True, text=True)

    return _publish


def published(remote):
    return git(remote, "ls-tree", "-r", "--name-only", "main").split()


def commit_count(remote):
    return int(git(remote, "rev-list", "--count", "main"))


def test_publishes_only_the_site(publish, remote):
    result = publish()
    assert result.returncode == 0, result.stderr
    assert published(remote) == [".nojekyll", "approach/1.html", "index.html"]
    assert git(remote, "show", "main:index.html") == "first"


def test_commits_are_made_by_the_bot(publish, remote):
    # GitHub would count them as the owner's contributions otherwise.
    publish()
    people = git(remote, "log", "--format=%an <%ae>%n%cn <%ce>", "main").splitlines()
    assert people == ["Asteroid tracker bot <bot@asteroid.invalid>"] * 2


def test_updates_and_removes_pages(publish, remote, site):
    publish()
    (site / "index.html").write_text("second")
    (site / "approach/1.html").unlink()
    (site / "approach/2.html").write_text("two")
    assert publish().returncode == 0
    assert published(remote) == [".nojekyll", "approach/2.html", "index.html"]
    assert git(remote, "show", "main:index.html") == "second"
    assert commit_count(remote) == 2


def test_unchanged_site_adds_no_commit(publish, remote):
    publish()
    assert publish().returncode == 0
    assert commit_count(remote) == 1


def test_failed_publish_is_sent_next_time(publish, remote, site):
    publish()
    offline = remote.rename(remote.with_name("offline.git"))
    (site / "index.html").write_text("second")
    assert publish().returncode != 0
    offline.rename(remote)
    assert publish().returncode == 0
    assert git(remote, "show", "main:index.html") == "second"


def test_never_overwrites_other_changes(publish, remote, site, tmp_path):
    publish()
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "--quiet", remote, other], check=True)
    git(other, "commit", "--quiet", "--allow-empty", "-m", "from elsewhere")
    git(other, "push", "--quiet", "origin", "main")
    before = git(remote, "rev-parse", "main")
    (site / "index.html").write_text("second")
    assert publish().returncode != 0
    assert git(remote, "rev-parse", "main") == before


@pytest.mark.parametrize("missing", [".asteroid-site", "index.html"])
def test_refuses_a_folder_that_is_not_a_built_site(publish, remote, site, missing):
    (site / missing).unlink()
    result = publish()
    assert result.returncode == 1
    assert "is not a built site" in result.stderr
    assert git(remote, "branch", "--list") == ""
