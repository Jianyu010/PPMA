"""``--check`` always reports and exits, reads only, and runs through the app bundle."""

import json
import subprocess
import sys
import types
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma_eventkit import main
from ppma_eventkit.store import PPMA_NAME, FakeStore, ListInfo, Reminder, check_report


def _no_server(*_: Any, **__: Any) -> None:
    raise AssertionError("--check started the server")


def test_check_with_fake_reports_and_exits(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["ppma-eventkit", "--check", "--fake"])
    monkeypatch.setattr("uvicorn.run", _no_server)
    main.main()
    report = json.loads(capsys.readouterr().out)
    assert report["access"] == "fake"
    assert report["events_in_window"] == 0


def test_check_opens_the_real_store_without_creating_ppma_space(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    opened: list[dict[str, Any]] = []

    class Recording(FakeStore):
        def __init__(self, **kwargs: Any) -> None:
            opened.append(kwargs)
            super().__init__()

    monkeypatch.setitem(
        sys.modules, "ppma_eventkit.macos", types.SimpleNamespace(EventKitStore=Recording)
    )
    monkeypatch.setattr(sys, "argv", ["ppma-eventkit", "--check"])
    monkeypatch.setattr("uvicorn.run", _no_server)
    main.main()
    assert opened == [{"create": False}]
    assert "ppma_calendar_exists" in json.loads(capsys.readouterr().out)


def test_check_writes_nothing_to_the_store() -> None:
    store = FakeStore()
    now = datetime.now(UTC)
    report = store.check(now - timedelta(days=30), now + timedelta(days=60))
    assert store.event_items == {}
    assert store.reminder_items == {}
    assert report["ppma_calendar_exists"] is True
    assert report["ppma_list_exists"] is True


def test_lists_with_one_title_in_two_accounts_are_counted_apart() -> None:
    home, work = ListInfo("home-id", "Errands"), ListInfo("work-id", "Errands")
    reminders = [
        Reminder("r1", "milk", "Errands", list_id="home-id"),
        Reminder("r2", "eggs", "Errands", list_id="home-id"),
        Reminder("r3", "report", "Errands", list_id="work-id"),
    ]
    report = check_report(
        access="fake",
        calendars=1,
        events=0,
        lists=[home, work],
        reminders=reminders,
        ppma_calendar=False,
        ppma_list=False,
    )
    assert report["reminders_per_list"] == {
        "home-id": {"title": "Errands", "reminders": 2, "open": 2, "completed": 0},
        "work-id": {"title": "Errands", "reminders": 1, "open": 1, "completed": 0},
    }


def test_each_list_reports_its_own_open_and_completed_reminders() -> None:
    # #436 review: the open/completed split was only global.
    work, home = ListInfo("work-id", "Work"), ListInfo("home-id", "Home")
    reminders = [
        Reminder("r1", "report", "Work", list_id="work-id"),
        Reminder("r2", "milk", "Home", completed=True, list_id="home-id"),
    ]
    report = check_report(
        access="fake",
        calendars=1,
        events=0,
        lists=[work, home],
        reminders=reminders,
        ppma_calendar=True,
        ppma_list=True,
    )
    assert report["reminders_per_list"] == {
        "work-id": {"title": "Work", "reminders": 1, "open": 1, "completed": 0},
        "home-id": {"title": "Home", "reminders": 1, "open": 0, "completed": 1},
    }


def test_a_report_without_reminders_access_still_says_what_is_missing() -> None:
    # #436 review: a denied kind no longer stops the check before it reports.
    report = check_report(
        access={"calendars": 3, "reminders": 2},
        calendars=4,
        events=7,
        lists=None,
        reminders=None,
        ppma_calendar=True,
        ppma_list=None,
    )
    assert report["access"] == {"calendars": 3, "reminders": 2}
    assert report["events_in_window"] == 7
    assert report["reminder_lists"] is None
    assert report["reminders_per_list"] is None
    assert report["ppma_list_exists"] is None


def test_fake_store_counts_its_own_list_by_identifier() -> None:
    store = FakeStore()
    store.add_reminder("stretch", None)
    now = datetime.now(UTC)
    per_list = store.check(now - timedelta(days=1), now)["reminders_per_list"]
    assert per_list == {
        "fake-ppma-list": {"title": PPMA_NAME, "reminders": 1, "open": 1, "completed": 0}
    }


def _install_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, write_report: bool
) -> tuple[list[Sequence[str]], list[list[str]]]:
    """Run ``--install-app --check`` with the bundle and ``open`` stubbed out."""
    monkeypatch.setenv("HOME", str(tmp_path))
    log = tmp_path / "Library" / "Logs" / "ppma-eventkit.log"
    log.parent.mkdir(parents=True)
    built: list[Sequence[str]] = []
    ran: list[list[str]] = []

    def make_bundle(path: Path, _python: Path, args: Sequence[str], *_: Any) -> Path:
        built.append(args)
        return path

    def run(command: list[str], check: bool) -> subprocess.CompletedProcess[str]:
        ran.append(command)
        with log.open("a") as stream:  # a running connector writes here meanwhile
            stream.write("WARNING ppma_eventkit.connector: unrelated\n")
        if write_report:
            Path(command[command.index("--report") + 1]).write_text('{"calendars": 3}\n')
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr("ppma_eventkit.bundle.make_bundle", make_bundle)
    monkeypatch.setattr("subprocess.run", run)
    monkeypatch.setattr(sys, "argv", ["ppma-eventkit", "--install-app", "--check"])
    main.main()
    return built, ran


def test_install_app_with_check_prints_only_the_check_report(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    built, ran = _install_check(monkeypatch, tmp_path, write_report=True)
    assert "--check" not in built[0]  # the installed app stays the connector
    app = str(tmp_path / "Applications" / "PPMA Calendar Connector.app")
    assert ran[0][:6] == ["open", "-W", "-n", app, "--args", "--check"]
    assert ran[0][6] == "--report"
    assert capsys.readouterr().out == '{"calendars": 3}\n'


def test_install_app_check_that_wrote_no_report_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with pytest.raises(SystemExit) as stopped:
        _install_check(monkeypatch, tmp_path, write_report=False)
    assert "did not finish" in str(stopped.value.code)


def test_check_writes_its_report_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    report = tmp_path / "report.json"
    argv = ["ppma-eventkit", "--check", "--fake", "--report", str(report)]
    monkeypatch.setattr(sys, "argv", argv)
    main.main()
    assert json.loads(report.read_text())["access"] == "fake"


def test_install_app_refuses_fake(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["ppma-eventkit", "--install-app", "--check", "--fake"])
    with pytest.raises(SystemExit) as stopped:
        main.main()
    assert stopped.value.code == 2


def test_no_dialogs_uses_the_null_asker(monkeypatch: pytest.MonkeyPatch) -> None:
    from ppma_bridge.sdk.dialogs import DesktopAsker, NullAsker

    assert isinstance(main._asker(True), NullAsker)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert isinstance(main._asker(False), DesktopAsker)
    assert isinstance(main._asker(True), NullAsker)


@pytest.mark.anyio
async def test_startup_fails_when_the_pairing_dies_before_it_is_ready() -> None:
    import asyncio

    async def dies() -> None:
        raise OSError("port in use")

    ready = asyncio.Event()
    task = asyncio.create_task(dies())
    with pytest.raises(RuntimeError, match="stopped before it was ready"):
        await main.until_ready(ready, task)


@pytest.mark.anyio
async def test_startup_fails_when_the_pairing_never_gets_ready() -> None:
    import asyncio

    ready = asyncio.Event()
    task = asyncio.create_task(asyncio.sleep(30))
    try:
        with pytest.raises(TimeoutError):
            await main.until_ready(ready, task, timeout=0.05)
    finally:
        task.cancel()


@pytest.mark.anyio
async def test_startup_goes_on_once_the_pairing_is_ready() -> None:
    import asyncio

    ready = asyncio.Event()
    task = asyncio.create_task(asyncio.sleep(30))
    ready.set()
    try:
        await main.until_ready(ready, task)
    finally:
        task.cancel()
