"""Saved demo configuration, startup failures and owned-process cleanup (PPMA#378)."""

import json
import os
import signal
import socket
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import httpx
import pytest

from scripts import bridge_demo as demo
from scripts import bridge_demo_process as process_demo
from scripts.bridge_demo_process import (
    LauncherBusy,
    alive,
    check_ports,
    launcher_lock,
    save,
    spawn,
    stop,
)


def test_ports_in_use_are_reported_before_another_app_is_started() -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        with pytest.raises(RuntimeError, match="occupied"):
            check_ports([listener.getsockname()[1]])


def test_duplicate_configured_ports_are_rejected_before_binding() -> None:
    with pytest.raises(RuntimeError, match="must be unique"):
        check_ports([8765, 8001, 8001, 8099])


def test_posix_port_probe_enables_reuseaddr(monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform == "win32":
        pytest.skip("POSIX-specific socket probe")
    calls: list[tuple[Any, ...]] = []

    class Probe:
        def __enter__(self) -> "Probe":
            return self

        def __exit__(self, *_: Any) -> None:
            pass

        def setsockopt(self, *args: Any) -> None:
            calls.append(args)

        def bind(self, address: tuple[str, int]) -> None:
            calls.append(("bind", address))

    monkeypatch.setattr(process_demo.socket, "socket", lambda: Probe())
    check_ports([8765])
    assert (socket.SOL_SOCKET, socket.SO_REUSEADDR, 1) in calls


def test_launcher_lock_rejects_overlapping_lifecycle_commands(tmp_path: Path) -> None:
    lock = tmp_path / "launcher.lock"
    with launcher_lock(lock):
        with pytest.raises(LauncherBusy, match="already running"):
            with launcher_lock(lock):
                pass
    with launcher_lock(lock):
        pass


def test_stop_refuses_reused_pid_and_stops_its_own_child(tmp_path: Path) -> None:
    (tmp_path / "logs").mkdir()
    record = spawn(
        "test",
        [sys.executable, "-c", "import time; time.sleep(30)"],
        tmp_path,
        dict(os.environ),
        tmp_path,
    )
    try:
        assert alive(record)
        stop([{**record, "identity": "a different process"}])
        assert alive(record)
    finally:
        stop([record])
    assert not alive(record)


def test_tracked_child_liveness_does_not_spawn_ps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "logs").mkdir()
    record = spawn(
        "test",
        [sys.executable, "-c", "import time; time.sleep(30)"],
        tmp_path,
        dict(os.environ),
        tmp_path,
    )
    try:
        monkeypatch.setattr(
            process_demo.subprocess,
            "run",
            lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("ps should not run")),
        )
        assert alive(record)
    finally:
        stop([record])


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /proc process identity")
def test_linux_process_identity_uses_start_ticks() -> None:
    value = process_demo.identity(os.getpid())
    assert value is not None
    assert value.startswith("linux:")
    assert value.removeprefix("linux:").isdigit()


def test_windows_spawn_uses_hidden_private_console(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "logs").mkdir()
    popen_kwargs: dict[str, Any] = {}

    class StartupInfo:
        def __init__(self) -> None:
            self.dwFlags = 0
            self.wShowWindow = None

    class Process:
        pid = 123

        def poll(self) -> None:
            return None

    def popen(*_: Any, **kwargs: Any) -> Process:
        popen_kwargs.update(kwargs)
        return Process()

    monkeypatch.setattr(process_demo.sys, "platform", "win32")
    monkeypatch.setattr(process_demo.subprocess, "STARTUPINFO", StartupInfo, raising=False)
    monkeypatch.setattr(process_demo.subprocess, "STARTF_USESHOWWINDOW", 1, raising=False)
    monkeypatch.setattr(process_demo.subprocess, "SW_HIDE", 0, raising=False)
    monkeypatch.setattr(process_demo.subprocess, "CREATE_NEW_CONSOLE", 16, raising=False)
    monkeypatch.setattr(process_demo.subprocess, "Popen", popen)
    monkeypatch.setattr(process_demo, "identity", lambda _: "test")

    record = spawn("test", ["python", "-c", "pass"], tmp_path, {}, tmp_path)
    assert record == {"name": "test", "pid": 123, "identity": "test"}
    assert popen_kwargs["creationflags"] == 16
    startupinfo = popen_kwargs["startupinfo"]
    assert startupinfo.dwFlags & 1
    assert startupinfo.wShowWindow == 0
    assert popen_kwargs["start_new_session"] is False
    process_demo._CHILDREN.pop(123, None)
    process_demo._CHILD_IDENTITIES.pop(123, None)


def test_windows_stop_tries_graceful_tree_shutdown_before_force(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    forced_calls: list[list[str]] = []
    graceful_calls: list[int] = []
    running = True

    def graceful(pid: int) -> bool:
        graceful_calls.append(pid)
        return True

    def run(args: list[str], **_: Any) -> None:
        nonlocal running
        forced_calls.append(args)
        if "/F" in args:
            running = False

    monkeypatch.setattr(process_demo.sys, "platform", "win32")
    monkeypatch.setattr(process_demo, "alive", lambda _: running)
    monkeypatch.setattr(process_demo, "_graceful_windows_stop", graceful)
    monkeypatch.setattr(process_demo.subprocess, "run", run)
    monkeypatch.setattr(process_demo.time, "sleep", lambda _: None)
    stop([{"pid": 123, "identity": "test", "name": "test"}])
    assert graceful_calls == [123]
    assert forced_calls == [["taskkill", "/PID", "123", "/T", "/F"]]


def test_graceful_windows_stop_uses_attach_console_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    class Result:
        returncode = 0

    def run(args: list[str], **kwargs: Any) -> Result:
        calls.append((args, kwargs))
        return Result()

    monkeypatch.setattr(process_demo.signal, "CTRL_BREAK_EVENT", 1, raising=False)
    monkeypatch.setattr(process_demo.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(process_demo.subprocess, "run", run)

    assert process_demo._graceful_windows_stop(123)
    args, kwargs = calls[0]
    assert args[:3] == [sys.executable, "-c", process_demo._WINDOWS_BREAK_HELPER]
    assert args[3] == "123"
    assert "AttachConsole" in process_demo._WINDOWS_BREAK_HELPER
    assert "GenerateConsoleCtrlEvent(1, 0)" in process_demo._WINDOWS_BREAK_HELPER
    assert kwargs["creationflags"] == 0x08000000
    assert kwargs["timeout"] == 2


def test_graceful_windows_stop_is_safe_without_ctrl_break(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr(process_demo.signal, "CTRL_BREAK_EVENT", raising=False)
    assert not process_demo._graceful_windows_stop(123)


def test_posix_stop_escalates_from_sigterm_to_sigkill(monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform == "win32":
        pytest.skip("POSIX-specific signal escalation")
    running = True
    signals: list[signal.Signals] = []

    def killpg(_: int, sent: signal.Signals) -> None:
        nonlocal running
        signals.append(sent)
        if sent == signal.SIGKILL:
            running = False

    monkeypatch.setattr(process_demo, "alive", lambda _: running)
    monkeypatch.setattr(process_demo.os, "killpg", killpg)
    monkeypatch.setattr(process_demo.time, "sleep", lambda _: None)
    stop([{"pid": 123, "identity": "test", "name": "test"}])
    assert signals == [signal.SIGTERM, signal.SIGKILL]


def test_saved_setup_uses_environment_once_and_does_not_echo_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PPMA_LLM_BASE_URL", "http://model.test/v1")
    monkeypatch.setenv("PPMA_LLM_MODEL", "test-model")
    monkeypatch.setenv("PPMA_LLM_API_KEY", "test-secret-value")
    monkeypatch.setattr("builtins.input", lambda _: "")
    monkeypatch.setattr("scripts.bridge_demo.getpass.getpass", lambda _: "")
    path = tmp_path / "settings.json"
    demo.setup(path)
    assert json.loads(path.read_text(encoding="utf-8"))["api_key"] == "test-secret-value"
    assert "test-secret-value" not in capsys.readouterr().out


def test_setup_rejects_non_object_settings(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(RuntimeError, match="JSON object"):
        demo.setup(path)


def test_stop_reports_an_owned_service_that_did_not_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scripts.bridge_demo_process.alive", lambda _: True)
    monkeypatch.setattr("scripts.bridge_demo_process.subprocess.run", lambda *args, **kwargs: None)
    monkeypatch.setattr("scripts.bridge_demo_process.os.killpg", lambda *args: None, raising=False)
    monkeypatch.setattr("scripts.bridge_demo_process.time.sleep", lambda _: None)
    with pytest.raises(RuntimeError, match="Could not stop owned services: test"):
        stop([{"pid": 123, "identity": "test", "name": "test"}])


def test_ready_honors_stop_request_before_http_probe(tmp_path: Path) -> None:
    cancel = tmp_path / "stop-requested.json"
    cancel.write_text("{}", encoding="utf-8")

    class Client:
        def get(self, _: str) -> None:
            raise AssertionError("cancelled readiness must not issue an HTTP request")

    with pytest.raises(RuntimeError, match="cancelled by stop request"):
        demo.ready(Client(), "http://127.0.0.1:8765/app/", [], cancel)  # type: ignore[arg-type]


def test_stop_demo_requests_cancel_when_start_lock_is_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "settings.json"
    events: list[tuple[str, bool]] = []

    @contextmanager
    def fake_lock(lock_path: Path, *, blocking: bool = False) -> Iterator[None]:
        events.append((lock_path.name, blocking))
        if lock_path.name == "startup.lock" and not blocking:
            raise LauncherBusy("Another demo launcher command is already running.")
        if lock_path.name == "startup.lock" and blocking:
            assert (tmp_path / "stop-requested.json").exists()
        yield

    monkeypatch.setattr(demo, "launcher_lock", fake_lock)
    monkeypatch.setattr(demo, "stop", lambda _: None)
    demo.stop_demo(path)
    assert ("startup.lock", False) in events
    assert ("startup.lock", True) in events
    assert not (tmp_path / "stop-requested.json").exists()


def test_stop_demo_does_not_misclassify_other_lock_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "settings.json"

    @contextmanager
    def failed_lock(_: Path, *, blocking: bool = False) -> Iterator[None]:
        del blocking
        raise RuntimeError("lock backend failed")
        yield

    monkeypatch.setattr(demo, "launcher_lock", failed_lock)
    with pytest.raises(RuntimeError, match="lock backend failed"):
        demo.stop_demo(path)
    assert not (tmp_path / "stop-requested.json").exists()


@pytest.fixture
def startup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    suite = tmp_path / "suite"
    for name in (*demo.APPS, "megaentrance"):
        ui = suite / "apps" / name / "ui" / "dist"
        ui.mkdir(parents=True)
        (ui / "index.html").touch()
    (suite / "guide").mkdir()
    (suite / "guide" / "bridge-user-demo.md").touch()
    path = tmp_path / "run" / "settings.json"
    save(
        path,
        {
            "suite": str(suite),
            "agent": "openai",
            "base_url": "http://model.test",
            "model": "test-model",
            "api_key": "model-secret",
        },
    )
    state: dict[str, Any] = {"path": path, "children": [], "requests": [], "stopped": []}
    monkeypatch.setattr(demo, "python_at", lambda _: "test-python")
    monkeypatch.setattr(demo, "check_ports", lambda _: None)
    monkeypatch.setattr(demo, "alive", lambda record: record not in state["stopped"])

    def spawned(name: str, args: Any, cwd: Any, env: Any, root: Any) -> dict[str, Any]:
        state["children"].append((name, dict(env)))
        return {"name": name, "pid": len(state["children"]), "identity": "test"}

    def handler(request: httpx.Request) -> httpx.Response:
        state["requests"].append(request)
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"token": "feed-only-token"})
        return httpx.Response(200, json=[])

    client_class = httpx.Client

    def client(**kwargs: Any) -> httpx.Client:
        return client_class(**kwargs, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(demo, "spawn", spawned)
    monkeypatch.setattr(demo, "stop", lambda records: state["stopped"].extend(records))
    monkeypatch.setattr("scripts.bridge_demo.httpx.Client", client)
    return state


def test_start_keeps_owner_and_model_secrets_out_of_apps(startup: dict[str, Any]) -> None:
    demo.start(startup["path"], open_pages=False)
    children = dict(startup["children"])
    assert children["ppma"]["PPMA_LLM_API_KEY"] == "model-secret"
    for name in (*demo.APPS, "megaentrance"):
        assert "PPMA_OWNER_TOKEN" not in children[name]
        assert "PPMA_LLM_API_KEY" not in children[name]
    assert children["megaentrance"]["PPMA_TOKEN"] == "feed-only-token"
    paths = [request.url.path for request in startup["requests"]]
    assert paths[0] == "/app/"
    assert "/_local/apps" not in paths
    for request in startup["requests"]:
        if request.url.port != 8765:
            assert "authorization" not in request.headers
    records = json.loads((startup["path"].parent / "processes.json").read_text())
    assert len(records) == 7
    assert "model-secret" not in json.dumps(records)


def test_start_rechecks_each_service_port_immediately_before_spawn(
    startup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    checks: list[list[int]] = []
    monkeypatch.setattr(demo, "check_ports", lambda ports: checks.append(list(ports)))
    demo.start(startup["path"], open_pages=False)
    all_ports = [8765, *demo.APPS.values(), 8099]
    assert checks[0] == all_ports
    assert checks[1:] == [[8765], *[[port] for port in demo.APPS.values()], [8099]]


def test_browser_failure_does_not_stop_ready_services(
    startup: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(_: str) -> bool:
        raise demo.webbrowser.Error("no browser")

    monkeypatch.setattr(demo.webbrowser, "open", fail)
    demo.start(startup["path"], open_pages=True)
    assert startup["stopped"] == []
    records = json.loads((startup["path"].parent / "processes.json").read_text())
    assert len(records) == 7
    assert "Demo browser warning" in capsys.readouterr().err


def test_partial_startup_failure_cleans_up_owned_services(
    startup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def failed(*_: Any) -> None:
        raise RuntimeError("test startup failed")

    monkeypatch.setattr(demo, "ready", failed)
    with pytest.raises(RuntimeError, match="startup failed"):
        demo.start(startup["path"], open_pages=False)
    assert len(startup["stopped"]) == 1
    assert (startup["path"].parent / "processes.json").read_text().strip() == "[]"


def test_missing_suite_guide_fails_before_starting_services(startup: dict[str, Any]) -> None:
    guide = startup["path"].parent.parent / "suite" / "guide" / "bridge-user-demo.md"
    guide.unlink()
    with pytest.raises(RuntimeError, match="Update the suite"):
        demo.start(startup["path"], open_pages=False)
    assert startup["children"] == []


def test_setup_preserves_custom_suite_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {"suite": "/custom/suite", "model": "existing", "base_url": "http://model.test"}
        )
    )
    monkeypatch.setattr("builtins.input", lambda _: "")
    monkeypatch.setattr("scripts.bridge_demo.getpass.getpass", lambda _: "")
    demo.setup(path)
    assert json.loads(path.read_text())["suite"] == "/custom/suite"


def test_save_does_not_follow_predictable_symlink(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_text("untouched")
    path = tmp_path / "settings.json"
    legacy_temp = path.with_suffix(".tmp")
    try:
        legacy_temp.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks unavailable")
    save(path, {"api_key": "secret"})
    assert target.read_text() == "untouched"
    assert json.loads(path.read_text())["api_key"] == "secret"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process reaping")
def test_exited_child_is_not_alive(tmp_path: Path) -> None:
    (tmp_path / "logs").mkdir()
    record = spawn("short", [sys.executable, "-c", "pass"], tmp_path, dict(os.environ), tmp_path)
    import time

    for _ in range(100):
        if not alive(record):
            break
        time.sleep(0.01)
    assert not alive(record)
    stop([record])
