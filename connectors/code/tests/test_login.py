"""Starting at login: a plain LaunchAgent on the saved repositories, refused with none saved."""

import json
import os
import plistlib
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from ppma_bridge.sdk.login import LoginAgent, LoginError

from ppma_code import config, login, windows_login
from ppma_code.github import GitHub


def test_missing_windows_startup_command_is_reported_as_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        raise FileNotFoundError("schtasks.exe")

    monkeypatch.setattr(subprocess, "run", missing)
    assert windows_login.run_command(["schtasks.exe", "/Query"]) == 127


@pytest.mark.parametrize(
    ("created", "image", "stopped"),
    [
        (123, r"C:\Python\python.exe", True),
        (456, r"C:\Other\python.exe", False),
    ],
)
def test_run_key_process_record_never_stops_a_reused_pid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    created: int,
    image: str,
    stopped: bool,
) -> None:
    record_path = tmp_path / windows_login.PROCESS_RECORD
    record = {"pid": 420, "created": 123, "image": r"C:\Python\python.exe"}
    record_path.write_text(json.dumps(record), encoding="utf-8")
    inspected: list[tuple[int, dict[str, object] | None]] = []

    def identity(
        pid: int, *, terminate_if_matches: dict[str, object] | None = None
    ) -> tuple[int, str]:
        inspected.append((pid, terminate_if_matches))
        return created, image

    monkeypatch.setattr(windows_login, "_process_identity", identity)
    assert windows_login._stop_tracked(record_path) is stopped
    assert inspected == [(420, record)]
    assert not record_path.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="the guard needs a real Windows process")
def test_an_exited_connector_process_is_reported_without_stopping_it() -> None:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        identity = windows_login._process_identity(child.pid)
        assert identity is not None
        child.kill()
        child.wait(timeout=10)
        record = {"pid": child.pid, "created": identity[0], "image": identity[1]}
        # The recorded process has exited; the guard must notice instead of failing to stop it.
        assert windows_login._process_identity(child.pid, terminate_if_matches=record) == identity
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)


@pytest.mark.skipif(sys.platform != "win32", reason="the guard needs a real Windows process")
def test_a_matching_live_process_is_stopped_before_the_identity_is_returned() -> None:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        identity = windows_login._process_identity(child.pid)
        assert identity is not None
        record = {"pid": child.pid, "created": identity[0], "image": identity[1]}
        assert windows_login._process_identity(child.pid, terminate_if_matches=record) == identity
        assert child.wait(timeout=10) != 0
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)


class Recorder:
    def __init__(self) -> None:
        self.commands: list[list[str]] = []

    def __call__(self, argv: Sequence[str]) -> int:
        self.commands.append(list(argv))
        if argv[:2] == ["reg.exe", "query"]:
            return 1
        return 113 if argv[1:2] == ["print"] else 0  # launchd: the label is gone


def _agent(tmp_path: Path, *, no_dialogs: bool = False) -> LoginAgent:
    return login.agent(
        Path("/tool/bin/python"),
        port=8791,
        data_dir=tmp_path / "code",
        poll=60.0,
        no_dialogs=no_dialogs,
        log=tmp_path / "ppma-code.log",
        env={"HTTPS_PROXY": "http://proxy:3128", "GITHUB_TOKEN": "never handed on"},
    )


def test_the_agent_serves_the_saved_repos_without_naming_them(tmp_path: Path) -> None:
    info = plistlib.loads(_agent(tmp_path).plist())
    assert info["ProgramArguments"] == [
        str(Path("/tool/bin/python")),
        "-m",
        "ppma_code.main",
        "--port",
        "8791",
        "--data-dir",
        str(tmp_path / "code"),
        "--poll",
        "60.0",
    ]
    assert info["EnvironmentVariables"] == {"HTTPS_PROXY": "http://proxy:3128"}
    assert info["Label"] == login.LABEL
    assert "--no-dialogs" in _agent(tmp_path, no_dialogs=True).arguments


def test_the_connector_installs_support_for_the_socks_proxy_it_preserves() -> None:
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    requirements = [Requirement(item) for item in project["project"]["dependencies"]]
    assert any(req.name == "httpx" and "socks" in req.extras for req in requirements)


@pytest.mark.anyio
async def test_the_github_client_constructs_with_a_preserved_socks_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("https_proxy", "HTTPS_PROXY", "no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("all_proxy", "socks5://127.0.0.1:7897")
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:7897")
    github = GitHub("token")
    await github.aclose()


def test_turn_on_refuses_without_saved_repos(tmp_path: Path) -> None:
    run = Recorder()
    with pytest.raises(LoginError, match="no repositories saved"):
        login.turn_on(_agent(tmp_path), tmp_path / "code", run=run, home=tmp_path, uid=501)
    assert run.commands == []


def test_turn_on_and_off_load_and_unload_the_agent(tmp_path: Path) -> None:
    data = tmp_path / "code"
    config.save_repos(data, [tmp_path / "repo"])
    run = Recorder()
    path = login.turn_on(_agent(tmp_path), data, run=run, home=tmp_path, uid=501, platform="darwin")
    assert run.commands[-1] == ["/bin/launchctl", "bootstrap", "gui/501", str(path)]
    assert login.turn_off(run=run, home=tmp_path, uid=501, platform="darwin")
    assert run.commands[-1] == ["/bin/launchctl", "bootout", f"gui/501/{login.LABEL}"]
    assert not path.exists()


def test_windows_task_runs_for_the_interactive_user_and_restarts_are_bounded(
    tmp_path: Path,
) -> None:
    info = ET.fromstring(windows_login.task_xml(_agent(tmp_path), "S-1-5-21-100"))
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    assert info.findtext("t:Principals/t:Principal/t:UserId", namespaces=ns) == "S-1-5-21-100"
    assert (
        info.findtext("t:Principals/t:Principal/t:LogonType", namespaces=ns) == "InteractiveToken"
    )
    assert info.findtext("t:Settings/t:RestartOnFailure/t:Count", namespaces=ns) == "3"
    assert info.findtext("t:Settings/t:RestartOnFailure/t:Interval", namespaces=ns) == "PT1M"
    assert info.findtext("t:Actions/t:Exec/t:Command", namespaces=ns) == str(
        Path("/tool/bin/python")
    )
    assert "ppma_code.main" in (info.findtext("t:Actions/t:Exec/t:Arguments", namespaces=ns) or "")


def test_windows_task_registers_runs_stops_and_deletes_only_its_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # turn_on stops whatever the machine's real default data dir records; keep that in tmp_path.
    monkeypatch.setenv("PPMA_SUITE_DATA", str(tmp_path))
    data = tmp_path / "code"
    config.save_repos(data, [tmp_path / "repo"])
    commands: list[list[str]] = []
    registered = False
    monkeypatch.setattr(windows_login, "current_sid", lambda: "S-1-5-21-100")

    def run(argv: Sequence[str]) -> int:
        nonlocal registered
        commands.append(list(argv))
        if argv[:2] == ["reg.exe", "query"]:
            return 1
        if argv[1:2] == ["/Query"]:
            return 0 if registered else 1
        if argv[1:2] == ["/Create"]:
            registered = True
        if argv[1:2] == ["/Delete"]:
            registered = False
        return 0

    assert login.turn_on(_agent(tmp_path), data, run=run, platform="win32") == Path(
        windows_login.TASK_NAME
    )
    assert commands[0] == ["schtasks.exe", "/Query", "/TN", windows_login.TASK_NAME]
    assert commands[1][:2] == ["reg.exe", "query"]
    assert commands[2][1:4] == ["/Create", "/TN", windows_login.TASK_NAME]
    assert commands[3] == ["schtasks.exe", "/Run", "/TN", windows_login.TASK_NAME]

    commands.clear()
    assert login.turn_off(run=run, platform="win32")
    assert commands[0][1:2] == ["/Query"]
    assert commands[1] == ["schtasks.exe", "/End", "/TN", windows_login.TASK_NAME]
    assert commands[2] == ["schtasks.exe", "/Delete", "/TN", windows_login.TASK_NAME, "/F"]


def test_windows_uses_current_user_run_key_when_task_scheduler_denies_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "code"
    config.save_repos(data, [tmp_path / "repo"])
    commands: list[list[str]] = []
    run_key_registered = False
    started: list[tuple[str, ...]] = []
    stopped: list[Path] = []
    monkeypatch.setattr(windows_login, "current_sid", lambda: "S-1-5-21-100")

    def start(agent: LoginAgent) -> None:
        started.append(agent.arguments)

    def stop(path: Path) -> bool:
        stopped.append(path)
        return True

    monkeypatch.setattr(windows_login, "_start_now", start)
    monkeypatch.setattr(windows_login, "_stop_tracked", stop)

    def run(argv: Sequence[str]) -> int:
        nonlocal run_key_registered
        commands.append(list(argv))
        if argv[:2] == ["schtasks.exe", "/Query"]:
            return 1
        if argv[:2] == ["schtasks.exe", "/Create"]:
            return 1  # Typical locked-down user: Task Scheduler returns Access denied.
        if argv[:2] == ["reg.exe", "query"]:
            return 0 if run_key_registered else 1
        if argv[:2] == ["reg.exe", "add"]:
            run_key_registered = True
        if argv[:2] == ["reg.exe", "delete"]:
            run_key_registered = False
        return 0

    path = windows_login.turn_on(_agent(tmp_path), run=run, sid="S-1-5-21-100")
    assert path == Path(windows_login.RUN_KEY) / windows_login.RUN_VALUE
    assert run_key_registered
    assert started == [_agent(tmp_path).arguments]
    add = next(command for command in commands if command[:2] == ["reg.exe", "add"])
    assert add[-2] == subprocess.list2cmdline((*_agent(tmp_path).arguments, "--login-fallback"))
    assert windows_login.installed(run)

    assert windows_login.turn_on(_agent(tmp_path), run=run, sid="S-1-5-21-100") == path
    assert len(started) == 2
    assert len(stopped) == 2
    assert windows_login.turn_off(run=run)
    assert not run_key_registered
    assert len(stopped) == 3


def test_windows_task_success_removes_a_stale_run_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "code"
    config.save_repos(data, [tmp_path / "repo"])
    task_registered = False
    run_key_registered = True
    commands: list[list[str]] = []
    monkeypatch.setattr(windows_login, "_stop_tracked", lambda _: True)
    monkeypatch.setattr(windows_login, "current_sid", lambda: "S-1-5-21-100")

    def run(argv: Sequence[str]) -> int:
        nonlocal task_registered, run_key_registered
        commands.append(list(argv))
        if argv[:2] == ["schtasks.exe", "/Query"]:
            return 0 if task_registered else 1
        if argv[:2] == ["schtasks.exe", "/Create"]:
            task_registered = True
        if argv[:2] == ["reg.exe", "query"]:
            return 0 if run_key_registered else 1
        if argv[:2] == ["reg.exe", "delete"]:
            run_key_registered = False
        return 0

    assert windows_login.turn_on(_agent(tmp_path), run=run, sid="S-1-5-21-100") == Path(
        windows_login.TASK_NAME
    )
    assert task_registered
    assert not run_key_registered
    assert [
        "reg.exe",
        "delete",
        windows_login.RUN_KEY,
        "/v",
        windows_login.RUN_VALUE,
        "/f",
    ] in commands


def test_the_run_key_fallback_is_tracked_in_the_default_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_SUITE_DATA", str(tmp_path))
    commands: list[list[str]] = []
    run_key_registered = False
    monkeypatch.setattr(windows_login, "current_sid", lambda: "S-1-5-21-100")

    class Started:
        pid = 4242

        def terminate(self) -> None:
            pass

    def popen(_arguments: Sequence[str], **_kwargs: object) -> Started:
        return Started()

    monkeypatch.setattr(subprocess, "Popen", popen)

    def identity(
        _pid: int, *, terminate_if_matches: dict[str, object] | None = None
    ) -> tuple[int, str]:
        return 123456, r"C:\tool\bin\python.exe"

    monkeypatch.setattr(windows_login, "_process_identity", identity)

    def run(argv: Sequence[str]) -> int:
        nonlocal run_key_registered
        commands.append(list(argv))
        if argv[:2] == ["schtasks.exe", "/Query"]:
            return 1
        if argv[:2] == ["schtasks.exe", "/Create"]:
            return 1  # Typical locked-down user: Task Scheduler returns Access denied.
        if argv[:2] == ["reg.exe", "query"]:
            return 0 if run_key_registered else 1
        if argv[:2] == ["reg.exe", "add"]:
            run_key_registered = True
        if argv[:2] == ["reg.exe", "delete"]:
            run_key_registered = False
        return 0

    # The connector watches a custom data dir; the record must stay findable for --login off.
    agent = login.agent(
        Path("/tool/bin/python"),
        port=8791,
        data_dir=tmp_path / "custom-data",
        poll=60.0,
        no_dialogs=False,
        log=tmp_path / "ppma-code.log",
    )
    assert (
        windows_login.turn_on(agent, run=run, sid="S-1-5-21-100")
        == Path(windows_login.RUN_KEY) / windows_login.RUN_VALUE
    )
    record_path = tmp_path / "code" / windows_login.PROCESS_RECORD
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record == {"pid": 4242, "created": 123456, "image": r"C:\tool\bin\python.exe"}
    assert not (tmp_path / "custom-data" / windows_login.PROCESS_RECORD).exists()

    assert windows_login.turn_off(run=run)
    assert not run_key_registered
    assert not record_path.exists()


def test_a_run_key_child_records_itself_in_the_default_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_SUITE_DATA", str(tmp_path))

    def identity(
        _pid: int, *, terminate_if_matches: dict[str, object] | None = None
    ) -> tuple[int, str]:
        return 777, r"C:\Python\python.exe"

    monkeypatch.setattr(windows_login, "_process_identity", identity)
    windows_login.record_current_process()
    record = json.loads(
        (tmp_path / "code" / windows_login.PROCESS_RECORD).read_text(encoding="utf-8")
    )
    assert record == {"pid": os.getpid(), "created": 777, "image": r"C:\Python\python.exe"}


def test_a_failed_stop_keeps_the_record_for_a_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record_path = tmp_path / windows_login.PROCESS_RECORD
    record_path.write_text(
        json.dumps({"pid": 420, "created": 123, "image": r"C:\Python\python.exe"}),
        encoding="utf-8",
    )

    def refuse(
        _pid: int, *, terminate_if_matches: dict[str, object] | None = None
    ) -> tuple[int, str]:
        raise OSError(5, "could not stop the connector process")

    monkeypatch.setattr(windows_login, "_process_identity", refuse)
    with pytest.raises(OSError, match="could not stop the connector process"):
        windows_login._stop_tracked(record_path)
    assert record_path.exists()


def test_a_failed_stop_during_turn_off_reports_a_login_error_and_keeps_the_run_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record_path = tmp_path / windows_login.PROCESS_RECORD
    record_path.write_text(
        json.dumps({"pid": 420, "created": 123, "image": r"C:\Python\python.exe"}),
        encoding="utf-8",
    )
    commands: list[list[str]] = []

    def refuse(
        _pid: int, *, terminate_if_matches: dict[str, object] | None = None
    ) -> tuple[int, str]:
        raise OSError(5, "could not stop the connector process")

    monkeypatch.setattr(windows_login, "_process_identity", refuse)
    monkeypatch.setattr(windows_login, "_record_path", lambda: record_path)

    def run(argv: Sequence[str]) -> int:
        commands.append(list(argv))
        if argv[:2] == ["schtasks.exe", "/Query"]:
            return 1
        if argv[:2] == ["reg.exe", "query"]:
            return 0
        return 0

    with pytest.raises(LoginError, match="could not be stopped"):
        windows_login.turn_off(run=run)
    assert [
        "reg.exe",
        "delete",
        windows_login.RUN_KEY,
        "/v",
        windows_login.RUN_VALUE,
        "/f",
    ] not in (commands)
    assert record_path.exists()


@pytest.mark.parametrize("body", ["[1, 2]", '"a string"', "17", "{broken"])
def test_an_unusable_record_is_discarded_without_inspecting_a_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str
) -> None:
    record_path = tmp_path / windows_login.PROCESS_RECORD
    record_path.write_text(body, encoding="utf-8")
    inspected: list[int] = []

    def identity(
        pid: int, *, terminate_if_matches: dict[str, object] | None = None
    ) -> tuple[int, str]:
        inspected.append(pid)
        return 1, r"C:\Python\python.exe"

    monkeypatch.setattr(windows_login, "_process_identity", identity)
    assert windows_login._stop_tracked(record_path) is False
    assert inspected == []
    assert not record_path.exists()


def test_a_denied_task_reregistration_removes_the_stale_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_registered = True  # a task from an earlier install is still present
    run_key_registered = False
    commands: list[list[str]] = []
    monkeypatch.setattr(windows_login, "_stop_tracked", lambda _path: True)
    monkeypatch.setattr(windows_login, "current_sid", lambda: "S-1-5-21-100")
    started: list[tuple[str, ...]] = []
    monkeypatch.setattr(windows_login, "_start_now", lambda agent: started.append(agent.arguments))

    def run(argv: Sequence[str]) -> int:
        nonlocal task_registered, run_key_registered
        commands.append(list(argv))
        if argv[:2] == ["schtasks.exe", "/Query"]:
            return 0 if task_registered else 1
        if argv[:2] == ["schtasks.exe", "/Create"]:
            return 1  # re-registration is refused (for example Access denied)
        if argv[:2] == ["schtasks.exe", "/Delete"]:
            task_registered = False
        if argv[:2] == ["reg.exe", "query"]:
            return 0 if run_key_registered else 1
        if argv[:2] == ["reg.exe", "add"]:
            run_key_registered = True
        if argv[:2] == ["reg.exe", "delete"]:
            run_key_registered = False
        return 0

    assert (
        windows_login.turn_on(_agent(tmp_path), run=run, sid="S-1-5-21-100")
        == Path(windows_login.RUN_KEY) / windows_login.RUN_VALUE
    )
    assert not task_registered  # the stale task no longer starts a second connector
    assert run_key_registered
    assert len(started) == 1
    delete = commands.index(["schtasks.exe", "/Delete", "/TN", windows_login.TASK_NAME, "/F"])
    add = next(index for index, command in enumerate(commands) if command[:2] == ["reg.exe", "add"])
    assert delete < add
