"""Check the order of the daily steps and what a failure in each one stops.

The real script runs in a temporary project where every step is a stand-in,
so nothing is fetched, backed up, uploaded, published or shown as a notification.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scheduling/run_daily.sh"
ALL_STEPS = [
    "fetch_daily.py", "fetch_sky.py", "backup.sh", "upload_backup.sh", "build_site.py",
    "publish_site.sh",
]


def stand_in(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/bash\n{body}\n")
    path.chmod(0o755)


@pytest.fixture
def run(tmp_path, database_url):
    """Run the script with some steps failing. Returns (result, steps run, notifications)."""

    def _run(*failing):
        project = tmp_path / "project"
        steps, notifications = tmp_path / "steps", tmp_path / "notifications"
        steps.touch()
        notifications.touch()
        step = f'name=$(basename "$NAME"); echo "$name" >> "{steps}"; [[ " {" ".join(failing)} " != *" $name "* ]]'
        stand_in(project / ".venv/bin/python", f"NAME=$1; {step}")
        stand_in(project / "scheduling/backup.sh", f"NAME=$0; {step}")
        stand_in(project / "scheduling/upload_backup.sh", f"NAME=$0; {step}")
        stand_in(project / "scheduling/publish_site.sh", f"NAME=$0; {step}")
        stand_in(tmp_path / "bin/osascript", f'echo "$2" >> "{notifications}"')
        if not shutil.which("caffeinate"):  # only Macs have it
            stand_in(tmp_path / "bin/caffeinate", 'shift; exec "$@"')
        shutil.copy(SCRIPT, project / "scheduling/run_daily.sh")

        env = os.environ | {
            "DATABASE_URL": database_url,
            "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
        }
        result = subprocess.run(
            [project / "scheduling/run_daily.sh"], env=env, capture_output=True, text=True
        )
        return result, steps.read_text().split(), notifications.read_text().splitlines()

    return _run


def test_runs_every_step_in_order(run):
    result, steps, notifications = run()
    assert result.returncode == 0
    assert steps == ALL_STEPS
    assert notifications == []
    assert result.stdout.rstrip().endswith("done")


@pytest.mark.parametrize(
    "failing, steps, title",
    [
        ("fetch_daily.py", ["fetch_daily.py"], "Asteroid fetch failed"),
        ("fetch_sky.py", ALL_STEPS, "Asteroid sky positions failed"),
        (
            "backup.sh",
            ["fetch_daily.py", "fetch_sky.py", "backup.sh", "build_site.py", "publish_site.sh"],
            "Asteroid backup failed",
        ),
        ("upload_backup.sh", ALL_STEPS, "Asteroid upload failed"),
        ("build_site.py", ALL_STEPS[:-1], "Asteroid site build failed"),
        ("publish_site.sh", ALL_STEPS, "Asteroid publishing failed"),
    ],
)
def test_one_failure(run, failing, steps, title):
    result, actual, notifications = run(failing)
    assert result.returncode == 1
    assert actual == steps
    assert len(notifications) == 1
    assert f'with title "{title}"' in notifications[0]
    assert "FAILED" in result.stdout


def test_two_failures_are_both_reported(run):
    result, steps, notifications = run("upload_backup.sh", "publish_site.sh")
    assert result.returncode == 1
    assert steps == ALL_STEPS
    assert len(notifications) == 2
    assert result.stdout.rstrip().endswith("finished with errors")
