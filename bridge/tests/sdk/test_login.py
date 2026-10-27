"""A standalone app's LaunchAgent: the plist and the launchctl commands, never run for real."""

import plistlib
from collections.abc import Sequence
from pathlib import Path

import pytest
from ppma_bridge.sdk.login import (
    LoginAgent,
    LoginError,
    agent_path,
    install,
    installed,
    load,
    proxy_environment,
    remove,
)


class Recorder:
    """A ``Runner`` that records each command and answers with scripted statuses."""

    def __init__(self, statuses: dict[str, int] | None = None) -> None:
        self.commands: list[list[str]] = []
        self.statuses = statuses or {}

    def __call__(self, argv: Sequence[str]) -> int:
        self.commands.append(list(argv))
        # launchd answers ``print`` for a label that is not loaded (any more) with 113.
        return self.statuses.get(argv[1], 113 if argv[1] == "print" else 0)


def _agent(tmp_path: Path) -> LoginAgent:
    return LoginAgent(
        label="com.example.app.login",
        arguments=("/opt/py dir/python", "-m", "example"),
        log=tmp_path / "Logs" / "example.log",
        environment={"HTTPS_PROXY": "http://proxy:3128"},
        associated_bundle="com.example.app",
    )


def test_the_plist_runs_at_load_restarts_and_logs(tmp_path: Path) -> None:
    info = plistlib.loads(_agent(tmp_path).plist())
    assert info["Label"] == "com.example.app.login"
    assert info["ProgramArguments"] == ["/opt/py dir/python", "-m", "example"]
    assert info["RunAtLoad"] is True
    assert info["KeepAlive"] is True
    assert info["ThrottleInterval"] == 30
    assert (
        info["StandardOutPath"]
        == info["StandardErrorPath"]
        == str(tmp_path / "Logs" / "example.log")
    )
    assert info["EnvironmentVariables"] == {"HTTPS_PROXY": "http://proxy:3128"}
    assert info["AssociatedBundleIdentifiers"] == ["com.example.app"]


def test_a_plain_agent_names_no_environment_or_bundle(tmp_path: Path) -> None:
    info = plistlib.loads(LoginAgent("x", ("/bin/true",), tmp_path / "x.log").plist())
    assert "EnvironmentVariables" not in info
    assert "AssociatedBundleIdentifiers" not in info


def test_install_writes_the_plist_then_reloads_it_in_the_gui_session(tmp_path: Path) -> None:
    run = Recorder({"bootout": 3})  # not loaded yet: bootout fails, which is fine
    path = install(_agent(tmp_path), home=tmp_path, uid=501, run=run, platform="darwin")
    assert path == tmp_path / "Library" / "LaunchAgents" / "com.example.app.login.plist"
    assert plistlib.loads(path.read_bytes())["Label"] == "com.example.app.login"
    assert path.stat().st_mode & 0o777 == 0o644
    assert (tmp_path / "Logs").is_dir()
    assert run.commands == [
        ["/bin/launchctl", "bootout", "gui/501/com.example.app.login"],
        ["/bin/launchctl", "bootstrap", "gui/501", str(path)],
    ]
    assert installed("com.example.app.login", tmp_path)


def test_a_refused_load_is_an_error(tmp_path: Path) -> None:
    run = Recorder({"bootstrap": 5})
    with pytest.raises(LoginError, match="exit 5"):
        install(
            _agent(tmp_path),
            home=tmp_path,
            uid=501,
            run=run,
            platform="darwin",
            sleep=lambda _: None,
        )


class StillUnloading(Recorder):
    """``bootout`` removed a running job; launchd lists it for ``polls`` more ``print``s."""

    def __init__(self, polls: int, busy: int = 0) -> None:
        super().__init__()
        self.polls = polls
        self.busy = busy

    def __call__(self, argv: Sequence[str]) -> int:
        self.commands.append(list(argv))
        if argv[1] == "print":
            self.polls -= 1
            return 0 if self.polls >= 0 else 113
        if argv[1] == "bootstrap" and self.busy > 0:
            self.busy -= 1
            return 5
        return 0


def test_a_reload_waits_until_the_old_job_is_gone(tmp_path: Path) -> None:
    # PPMA#672: a refresh's bootstrap right after bootout failed with 5 and left no agent.
    run = StillUnloading(polls=3)
    waits: list[float] = []
    path = install(
        _agent(tmp_path), home=tmp_path, uid=501, run=run, platform="darwin", sleep=waits.append
    )
    assert [c[1] for c in run.commands] == ["bootout", *["print"] * 4, "bootstrap"]
    assert run.commands[1] == ["/bin/launchctl", "print", "gui/501/com.example.app.login"]
    assert run.commands[-1] == ["/bin/launchctl", "bootstrap", "gui/501", str(path)]
    assert len(waits) == 3


def test_the_wait_covers_launchds_kill_timeout_then_stops(tmp_path: Path) -> None:
    # launchd SIGKILLs a job that ignores SIGTERM after 20 s (ExitTimeOut): wait past that.
    run = StillUnloading(polls=10**6)
    waits: list[float] = []
    install(
        _agent(tmp_path), home=tmp_path, uid=501, run=run, platform="darwin", sleep=waits.append
    )
    assert 20.0 < sum(waits) <= 30.0


def test_a_load_that_still_says_5_is_tried_a_few_times(tmp_path: Path) -> None:
    run = StillUnloading(polls=0, busy=2)
    waits: list[float] = []
    install(
        _agent(tmp_path), home=tmp_path, uid=501, run=run, platform="darwin", sleep=waits.append
    )
    assert [c[1] for c in run.commands].count("bootstrap") == 3
    assert waits == [0.5, 0.5]


def test_a_5_with_nothing_unloaded_fails_quickly(tmp_path: Path) -> None:
    # bootout removed nothing (exit 3): no wait, a few tries, then the error (about 1.5 s).
    run = Recorder({"bootout": 3, "bootstrap": 5})
    waits: list[float] = []
    with pytest.raises(LoginError, match="exit 5"):
        install(
            _agent(tmp_path), home=tmp_path, uid=501, run=run, platform="darwin", sleep=waits.append
        )
    assert "print" not in [c[1] for c in run.commands]
    assert sum(waits) <= 2.0


def test_another_refusal_is_not_retried(tmp_path: Path) -> None:
    run = Recorder({"bootstrap": 78})
    with pytest.raises(LoginError, match="exit 78"):
        install(_agent(tmp_path), home=tmp_path, uid=501, run=run, platform="darwin")
    assert [c[1] for c in run.commands] == ["bootout", "print", "bootstrap"]


def test_remove_unloads_and_deletes(tmp_path: Path) -> None:
    install(_agent(tmp_path), home=tmp_path, uid=501, run=Recorder(), platform="darwin")
    run = Recorder()
    assert remove("com.example.app.login", home=tmp_path, uid=501, run=run, platform="darwin")
    assert run.commands == [["/bin/launchctl", "bootout", "gui/501/com.example.app.login"]]
    assert not agent_path("com.example.app.login", tmp_path).exists()
    assert not remove("com.example.app.login", home=tmp_path, uid=501, run=run, platform="darwin")


def test_other_systems_are_refused_before_anything_runs(tmp_path: Path) -> None:
    run = Recorder()
    with pytest.raises(LoginError, match="macOS only"):
        install(_agent(tmp_path), home=tmp_path, uid=1000, run=run, platform="linux")
    with pytest.raises(LoginError):
        remove("x", home=tmp_path, uid=1000, run=run, platform="linux")
    assert run.commands == []
    assert not (tmp_path / "Library").exists()


def test_only_set_proxy_variables_are_handed_on() -> None:
    env = {"HTTPS_PROXY": "http://p:1", "no_proxy": "localhost", "HTTP_PROXY": "", "HOME": "/x"}
    assert proxy_environment(env) == {"HTTPS_PROXY": "http://p:1", "no_proxy": "localhost"}


def test_load_reads_an_installed_agent_back(tmp_path: Path) -> None:
    agent = _agent(tmp_path)
    install(agent, home=tmp_path, uid=501, run=Recorder(), platform="darwin")
    assert load("com.example.app.login", tmp_path) == agent
    assert load("com.example.other.login", tmp_path) is None  # no such agent


def test_load_refuses_a_plist_that_is_not_ours_or_is_broken(tmp_path: Path) -> None:
    path = agent_path("com.example.app.login", tmp_path)
    path.parent.mkdir(parents=True)
    path.write_bytes(plistlib.dumps({"Label": "com.example.other", "ProgramArguments": ["x"]}))
    assert load("com.example.app.login", tmp_path) is None
    path.write_bytes(plistlib.dumps({"Label": "com.example.app.login", "ProgramArguments": "x"}))
    assert load("com.example.app.login", tmp_path) is None
    path.write_bytes(b"not a plist")
    assert load("com.example.app.login", tmp_path) is None
    # A truncated XML plist raises ExpatError, which is no InvalidFileException (#1700).
    path.write_bytes(b'<?xml version="1.0"?><plist version="1.0"><dict><key>Label</key><string>x')
    assert load("com.example.app.login", tmp_path) is None
