"""Check the everyday commands, without touching the real daily job or website.

The real file runs in a temporary project and home folder. The Mac's own commands
and the project's other scripts are stand-ins that note how they were called.
"""

import os
import plistlib
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

SOURCE = Path(__file__).parent.parent / "asteroid.sh"
JOB = "local.asteroid.fetch"

# Remembers if the job is on, and starts it like a Mac would.
LAUNCHCTL = """
echo "launchctl $1" >> "$TEST/calls"
run() { mkdir -p "$(dirname "$LOG")"; /bin/bash "$RUN" >> "$LOG" 2>&1 & }
case "$1" in
    print) [[ -f "$TEST/on" ]] ;;
    bootstrap) touch "$TEST/on"; run ;;
    bootout) rm "$TEST/on" ;;
    kickstart) run ;;
esac
"""
DAILY_RUN = """
echo "run" >> "$TEST/calls"
echo "$DATABASE_URL" > "$TEST/database"
echo "2026-12-24 10:00:01 starting"
sleep "${RUN_SECONDS:-0}"
echo "2026-12-24: saved 31 predictions"
echo "2026-12-24 10:00:09 ${RUN_ENDS:-done}"
"""


def stand_in(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/bash\n{body}\n")
    path.chmod(0o755)


class Setup:
    def __init__(self, folder):
        self.folder = folder
        self.project = folder / "my ^(project) [1]+$x & <more>"  # none of this may matter
        self.page = self.project / "site/index.html"
        self.log = folder / "Library/Logs/asteroid/fetch.log"
        self.installed = folder / f"Library/LaunchAgents/{JOB}.plist"
        daily = self.project / "scheduling/run_daily.sh"
        note = 'echo "$(basename "$0") $*" >> "$TEST/calls"'
        stand_in(daily, DAILY_RUN)
        stand_in(self.project / "scheduling/publish_site.sh", note)
        stand_in(self.project / ".venv/bin/python", 'echo "$(basename "$1")" >> "$TEST/calls"')
        stand_in(self.project / ".venv/bin/pytest", f'{note}; echo "${{DATABASE_URL-none}}" > "$TEST/database"; exit 2')
        stand_in(folder / "bin/launchctl", LAUNCHCTL)
        stand_in(folder / "bin/open", note)
        stand_in(folder / "bin/curl", 'cat "$TEST/live"')
        stand_in(folder / "bin/pg_isready", '[[ ! -f "$TEST/no-postgres" ]]')
        shutil.copy(SOURCE.parent / f"scheduling/{JOB}.plist", self.project / "scheduling")
        self.file = shutil.copy(SOURCE, self.project)
        (folder / "calls").touch()
        self.env = os.environ | {
            "HOME": str(folder), "TEST": str(folder), "LOG": str(self.log), "RUN": str(daily),
            "PG_BIN": str(folder / "bin"), "PATH": f"{folder / 'bin'}:{os.environ['PATH']}",
        }

    def start(self, *args, **env):
        return subprocess.Popen(
            [self.file, *args], env=self.env | env, text=True, start_new_session=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            # Ctrl-C is ignored if the tests themselves were started in the background.
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        )

    def __call__(self, *args, typed="", **env):
        """Run a command. Returns (exit code, what it showed)."""
        process = self.start(*args, **env)
        shown, _ = process.communicate(typed, timeout=30)
        return process.returncode, shown

    def turn_on(self):
        (self.folder / "on").touch()

    def is_on(self):
        return (self.folder / "on").exists()

    def calls(self, name=""):
        lines = (self.folder / "calls").read_text().splitlines()
        return [line for line in lines if line.startswith(name) and line != "launchctl print"]

    def wait_for(self, call):
        for _ in range(100):
            if call in self.calls():
                return
            time.sleep(0.05)
        raise AssertionError(f"no {call} in {self.calls()}")


@pytest.fixture
def command(tmp_path):
    return Setup(tmp_path)


def test_start_installs_the_job_and_turns_it_on(command):
    code, shown = command("start")
    assert code == 0 and "is on" in shown
    job = plistlib.loads(command.installed.read_bytes())
    assert job["ProgramArguments"] == ["/bin/bash", str(command.project / "scheduling/run_daily.sh")]
    assert job["StandardOutPath"] == job["StandardErrorPath"] == str(command.log)
    assert command.calls("launchctl") == ["launchctl enable", "launchctl bootstrap"]
    assert command("start") == (0, "The daily job is already on.\n")
    assert len(command.calls("launchctl")) == 2


def test_job_file_has_no_personal_folders():
    assert "/Users/" not in (SOURCE.parent / f"scheduling/{JOB}.plist").read_text()


def test_start_refuses_a_job_for_another_folder(command):
    command.installed.parent.mkdir(parents=True)
    command.installed.write_text("<string>/elsewhere/scheduling/run_daily.sh</string>")
    code, shown = command("start")
    assert code == 1 and "another folder" in shown
    assert not command.is_on()


def test_stop_lasts_after_a_restart(command):
    command.turn_on()
    code, shown = command("stop")
    assert code == 0 and "is off" in shown
    assert command.calls() == ["launchctl disable", "launchctl bootout"]


def test_stop_waits_for_a_run_to_finish(command):
    command.turn_on()
    update = command.start("update", RUN_SECONDS="2")
    command.wait_for("run")
    code, shown = command("stop")
    assert code == 0 and "Waiting for it to finish" in shown
    assert command.log.read_text().endswith("done\n")
    assert not command.is_on()
    assert update.communicate(timeout=30)[0].endswith("done\n")


@pytest.mark.parametrize("on", [True, False])
def test_update_shows_the_run_and_leaves_the_job_as_it_was(command, on):
    if on:
        command.turn_on()
    command.log.parent.mkdir(parents=True)
    command.log.write_text("2026-12-23 20:00:09 done\n")
    code, shown = command("update", RUN_SECONDS="1")
    assert code == 0
    assert shown.splitlines() == [
        "2026-12-24 10:00:01 starting", "2026-12-24: saved 31 predictions", "2026-12-24 10:00:09 done",
    ]
    assert command.is_on() == on
    assert command.calls("run") == ["run"]


def test_update_follows_a_run_that_is_already_going(command):
    first = command.start("update", RUN_SECONDS="2")
    command.wait_for("run")
    code, shown = command("update")
    assert code == 0
    assert shown.startswith("A run is already going") and shown.endswith("done\n")
    assert "10:00:01 starting" in shown
    first.communicate(timeout=30)
    assert command.calls("run") == ["run"]


def test_update_reports_a_failed_run(command):
    code, shown = command("update", RUN_ENDS="finished with errors")
    assert code == 1 and "finished with errors" in shown


@pytest.mark.parametrize("name", ["update", "rebuild", "test"])
def test_says_when_postgres_is_off(command, name):
    (command.folder / "no-postgres").touch()
    code, shown = command(name)
    assert code == 1 and "brew services start" in shown
    assert command.calls() == []


def test_status(command):
    code, shown = command("status")
    assert code == 0
    for text in ("Daily job:   off", "PostgreSQL:  on", "none yet", "no page on this Mac"):
        assert text in shown

    command.turn_on()
    command("update")
    command.page.parent.mkdir()
    command.page.write_text("new\n")
    (command.folder / "live").write_text("old\n")
    _, shown = command("status")
    for text in ("Daily job:   on", "2026-12-24 10:00, worked", "different from the page"):
        assert text in shown

    command("update", RUN_ENDS="finished with errors")
    (command.folder / "live").write_text("new\n")
    _, shown = command("status")
    assert "did not finish cleanly" in shown and "same as the page" in shown

    (command.folder / "live").unlink()
    assert "could not be reached" in command("status")[1]


def test_opens_pages(command):
    code, shown = command("local")
    assert code == 1 and "no page yet" in shown
    command.page.parent.mkdir()
    command.page.touch()
    for name in ("local", "live", "github"):
        assert command(name)[0] == 0
    assert command.calls() == [
        f"open {command.page}",
        "open https://afohtim.github.io/asteroid-site/",
        "open https://github.com/Afohtim/asteroid-approach",
    ]


def test_rebuild_does_not_publish(command):
    command.page.parent.mkdir()
    command.page.touch()
    assert command("rebuild")[0] == 0
    assert command.calls() == ["build_site.py", f"open {command.page}"]


def test_publish_and_test(command):
    assert command("publish")[0] == 0
    code, shown = command("test")
    assert code == 2 and "There is no" not in shown  # its own code, not a wrong name
    assert command.calls() == ["publish_site.sh ", "pytest -q"]


def test_log_shows_the_last_three_runs(command):
    assert "Nothing has run yet" in command("log")[1]
    command.log.parent.mkdir(parents=True)
    runs = [f"2026-12-{day} 10:00:01 starting\n2026-12-{day} 10:00:09 done\n" for day in range(20, 25)]
    command.log.write_text("".join(runs[:2]))
    assert command("log")[1] == "".join(runs[:2])
    command.log.write_text("".join(runs))
    assert command("log")[1] == "".join(runs[2:])


def test_menu(command):
    code, shown = command(typed="6\nlive\n99\ndo_live\n5\n\n")
    assert code == 0
    assert "   6  live " in shown
    assert command.calls() == ["open https://afohtim.github.io/asteroid-site/"] * 2
    assert 'There is no "99"' in shown and 'There is no "do_live"' in shown
    assert "That did not work" in shown  # local, without a page
    assert command()[0] == 0  # closing the window is not an error


def test_unknown_command(command):
    code, shown = command("strat")
    assert code == 2 and 'There is no "strat"' in shown and "status" in shown
    assert command("help")[0] == 0


HOSTILE = ["$(touch bad)", "`touch bad`", "x[$(touch bad)]", "live; touch bad", "*", "-n", "1+1", "0", "08"]


def test_input_is_never_run(command, tmp_path):
    folder = tmp_path / "empty"
    folder.mkdir()
    for text in HOSTILE:
        result = subprocess.run([command.file, text], env=command.env, cwd=folder, capture_output=True, text=True)
        assert result.returncode == 2 and f'There is no "{text}"' in result.stdout
    result = subprocess.run(
        [command.file], input="\n".join(HOSTILE) + "\n\n", env=command.env, cwd=folder, capture_output=True, text=True
    )
    assert result.stdout.count("There is no") == len(HOSTILE)
    assert list(folder.iterdir()) == [] and command.calls() == []


def test_ignores_settings_of_other_projects(command):
    other = "postgresql://localhost/other"
    assert command("update", DATABASE_URL=other)[0] == 0
    assert (command.folder / "database").read_text() == "postgresql://localhost/asteroid\n"


def test_tests_never_get_the_real_database(command):
    command("test")
    assert (command.folder / "database").read_text() == "none\n"


def test_finds_its_own_folder(command):
    # CDPATH makes cd look in other folders first.
    elsewhere = command.folder / "elsewhere"
    (elsewhere / command.project.name).mkdir(parents=True)
    command.page.parent.mkdir()
    command.page.touch()
    subprocess.run(
        [f"{command.project.name}/asteroid.sh", "local"], cwd=command.folder, check=True,
        env=command.env | {"CDPATH": str(elsewhere)},
    )
    assert command.calls() == [f"open {command.page}"]


def test_refuses_to_run_as_root(command):
    stand_in(command.folder / "bin/id", "echo 0")
    code, shown = command("update")
    assert code == 1 and "without sudo" in shown
    assert command.calls() == []


@pytest.mark.parametrize("how", [signal.SIGINT, signal.SIGHUP])  # Ctrl-C, or closing the window
def test_leaving_an_update_does_not_stop_the_run(command, how):
    update = command.start("update", RUN_SECONDS="3")
    command.wait_for("run")
    os.killpg(update.pid, how)
    update.communicate(timeout=30)
    assert "done" not in command.log.read_text()  # it left before the end
    for _ in range(100):
        if command.log.read_text().endswith("done\n"):
            return
        time.sleep(0.05)
    raise AssertionError("the run was cut off")
