"""Starting at login opens the app bundle through launchd, and stops a running connector first."""

import plistlib
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from ppma_eventkit import login
from ppma_eventkit.bundle import BUNDLE_ID

DATA = Path("/Users/me/.local/share/ppma-eventkit")
FORWARDED = ["--port", "8790", "--data-dir", str(DATA), "--poll", "30.0"]


class Recorder:
    """Records commands; ``pkill`` finds a connector, ``pgrep`` sees it go after ``alive`` polls."""

    def __init__(self, running: bool = True, alive: int = 1) -> None:
        self.commands: list[list[str]] = []
        self.running = running
        self.alive = alive

    def __call__(self, argv: Sequence[str]) -> int:
        self.commands.append(list(argv))
        tool = Path(argv[0]).name
        if tool == "pkill":
            return 0 if self.running else 1
        if tool == "pgrep":
            self.alive -= 1
            return 0 if self.alive >= 0 else 1
        if argv[1] == "print":
            return 113  # launchd: the label is not loaded (any more)
        return 0

    def names(self) -> list[str]:
        return [f"{Path(c[0]).name} {c[1]}" for c in self.commands]


def test_the_agent_keeps_the_bundle_open(tmp_path: Path) -> None:
    bundle = tmp_path / "PPMA Calendar Connector.app"
    info = plistlib.loads(login.agent(bundle, tmp_path / "log").plist())
    assert info["ProgramArguments"] == ["/usr/bin/open", "-W", str(bundle)]
    assert info["AssociatedBundleIdentifiers"] == [BUNDLE_ID]
    assert info["Label"] == f"{BUNDLE_ID}.login"


def test_the_stop_pattern_matches_the_bundles_connector_only() -> None:
    pattern = re.compile(login.connector_pattern(DATA))
    serving = f"/py/bin/python -m ppma_eventkit.main {' '.join(FORWARDED)}"
    assert pattern.search(serving)
    assert pattern.search(f"/old/.venv/bin/python -m ppma_eventkit.main --port 9 --data-dir {DATA}")
    assert not pattern.search(serving.replace(str(DATA), f"{DATA}-other"))
    assert not pattern.search(serving.replace(str(DATA), "/Users/meX.local/share/ppma-eventkit"))
    assert not pattern.search("python -m ppma_code.main --port 8790")


@pytest.mark.skipif(not Path("/usr/bin/pgrep").exists(), reason="needs the system pgrep")
def test_the_real_pgrep_reads_the_pattern_as_a_pattern() -> None:
    # The pattern starts with ``-m``; without ``--`` pgrep reads it as an option and exits 2,
    # so a running connector was never stopped (#627). 0 or 1 means it searched.
    status = subprocess.run(login.running_command(DATA), capture_output=True, check=False)
    assert status.returncode in (0, 1), status.stderr


def test_turn_on_stops_the_old_connector_then_writes_the_bundle_and_loads_it(
    tmp_path: Path,
) -> None:
    run = Recorder()
    bundle = tmp_path / "Applications" / "PPMA Calendar Connector.app"
    path = login.turn_on(
        Path("/py/bin/python"),
        FORWARDED,
        DATA,
        bundle=bundle,
        log=tmp_path / "ppma-eventkit.log",
        run=run,
        sign=False,
        home=tmp_path,
        uid=501,
        platform="darwin",
        sleep=lambda _: None,
    )
    assert run.names() == [
        "launchctl bootout",
        "pkill -TERM",
        "pgrep -f",
        "pgrep -f",
        "launchctl bootout",
        "launchctl print",
        "launchctl bootstrap",
    ]
    assert run.commands[-1] == ["/bin/launchctl", "bootstrap", "gui/501", str(path)]
    script = (bundle / "Contents" / "MacOS" / "run").read_text()
    assert "/py/bin/python -m ppma_eventkit.main --port 8790" in script
    assert plistlib.loads(path.read_bytes())["ProgramArguments"][-1] == str(bundle)


def test_turn_off_removes_the_agent_and_stops_the_connector(tmp_path: Path) -> None:
    login.turn_on(
        Path("/py"),
        FORWARDED,
        DATA,
        bundle=tmp_path / "b.app",
        log=tmp_path / "log",
        run=Recorder(running=False),
        sign=False,
        home=tmp_path,
        uid=501,
        platform="darwin",
    )
    run = Recorder(running=False)
    assert login.turn_off(DATA, run=run, home=tmp_path, uid=501, platform="darwin")
    assert run.names() == ["launchctl bootout", "pkill -TERM"]
    assert not (tmp_path / "Library" / "LaunchAgents" / f"{login.LABEL}.plist").exists()
