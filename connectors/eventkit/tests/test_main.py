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
        "home-id": {"title": "Errands", "reminders": 2},
        "work-id": {"title": "Errands", "reminders": 1},
    }


def test_fake_store_counts_its_own_list_by_identifier() -> None:
    store = FakeStore()
    store.add_reminder("stretch", None)
    now = datetime.now(UTC)
    per_list = store.check(now - timedelta(days=1), now)["reminders_per_list"]
    assert per_list == {"fake-ppma-list": {"title": PPMA_NAME, "reminders": 1}}


def test_install_app_with_check_runs_the_check_through_the_app(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    log = tmp_path / "Library" / "Logs" / "ppma-eventkit.log"
    log.parent.mkdir(parents=True)
    log.write_text("INFO earlier run\n")
    built: list[Sequence[str]] = []
    ran: list[list[str]] = []

    def make_bundle(path: Path, _python: Path, args: Sequence[str], *_: Any) -> Path:
        built.append(args)
        return path

    def run(command: list[str], check: bool) -> subprocess.CompletedProcess[str]:
        ran.append(command)
        with log.open("a") as stream:
            stream.write('{"calendars": 3}\n')
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr("ppma_eventkit.bundle.make_bundle", make_bundle)
    monkeypatch.setattr("subprocess.run", run)
    monkeypatch.setattr(sys, "argv", ["ppma-eventkit", "--install-app", "--check"])
    main.main()
    assert "--check" not in built[0]  # the installed app stays the connector
    app = str(tmp_path / "Applications" / "PPMA Calendar Connector.app")
    assert ran == [["open", "-W", "-n", app, "--args", "--check"]]
    assert capsys.readouterr().out == '{"calendars": 3}\n'
