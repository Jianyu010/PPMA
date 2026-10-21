"""``--check`` reports and exits, reads only; ``--login`` runs the device-code flow."""

import asyncio
import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ppma_outlook import main
from ppma_outlook.auth import AuthError
from ppma_outlook.store import FakeStore


def _no_server(*_: Any, **__: Any) -> None:
    raise AssertionError("--check started the server")


def test_check_with_fake_reports_and_exits(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["ppma-outlook", "--check", "--fake"])
    monkeypatch.setattr("uvicorn.run", _no_server)
    main.main()
    report = json.loads(capsys.readouterr().out)
    assert report["access"] == "fake"
    assert report["events_in_window"] == 0


def test_check_opens_the_real_store_and_closes_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    opened: list[tuple[object, ...]] = []
    closed: list[bool] = []

    class Recording(FakeStore):
        def __init__(self, *args: object, **kwargs: Any) -> None:
            opened.append(args)
            super().__init__()

        async def aclose(self) -> None:
            closed.append(True)

    monkeypatch.setattr(main, "GraphStore", Recording)
    monkeypatch.setattr(sys, "argv", ["ppma-outlook", "--check"])
    monkeypatch.setattr("uvicorn.run", _no_server)
    main.main()
    assert len(opened) == 1  # GraphStore(TokenSource())
    assert closed == [True]  # the store's HTTP client is released
    assert "ppma_calendar_exists" in json.loads(capsys.readouterr().out)


def test_check_writes_nothing_to_the_store() -> None:
    store = FakeStore()
    now = datetime.now(UTC)
    report = asyncio.run(store.check(now, now))
    assert store.event_items == {}
    assert store.task_items == {}
    assert report["ppma_calendar_exists"] is True
    assert report["ppma_list_exists"] is True


def test_check_writes_its_report_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    report = tmp_path / "report.json"
    argv = ["ppma-outlook", "--check", "--fake", "--report", str(report)]
    monkeypatch.setattr(sys, "argv", argv)
    main.main()
    assert json.loads(report.read_text())["access"] == "fake"


def test_login_runs_the_device_flow(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def fake_login(tell: Callable[[str], None]) -> None:
        tell("Visit the page and enter CODE")

    monkeypatch.setattr(main, "device_login", fake_login)
    monkeypatch.setattr(sys, "argv", ["ppma-outlook", "--login"])
    main.main()
    out = capsys.readouterr().out
    assert "Visit the page and enter CODE" in out  # the user was told what to do
    assert "Signed in" in out


def test_login_failure_exits_with_the_safe_message(monkeypatch: pytest.MonkeyPatch) -> None:
    async def refused(tell: Callable[[str], None]) -> None:
        raise AuthError("No Microsoft app is configured; set PPMA_OUTLOOK_CLIENT_ID.")

    monkeypatch.setattr(main, "device_login", refused)
    monkeypatch.setattr(sys, "argv", ["ppma-outlook", "--login"])
    with pytest.raises(SystemExit) as stopped:
        main.main()
    assert "PPMA_OUTLOOK_CLIENT_ID" in str(stopped.value.code)


def test_login_runs_on_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["ppma-outlook", "--login", "--check"])
    with pytest.raises(SystemExit) as stopped:
        main.main()
    assert stopped.value.code == 2


def test_no_dialogs_uses_the_null_asker() -> None:
    from ppma_bridge.sdk.dialogs import DesktopAsker, NullAsker

    assert isinstance(main._asker(True), NullAsker)
    assert isinstance(main._asker(False), DesktopAsker)  # the PPMA desktop app asks


def test_check_without_a_sign_in_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    class Unsigned(FakeStore):
        def __init__(self, tokens: object) -> None:
            super().__init__()

        async def check(self, start: Any, end: Any) -> dict[str, object]:
            raise AuthError("The connector is not signed in; run `ppma-outlook --login`.")

    monkeypatch.setattr(main, "GraphStore", Unsigned)
    monkeypatch.setattr(sys, "argv", ["ppma-outlook", "--check"])
    with pytest.raises(SystemExit) as stopped:
        main.main()
    assert "--login" in str(stopped.value.code)


@pytest.mark.anyio
async def test_startup_fails_when_the_pairing_dies_before_it_is_ready() -> None:
    async def dies() -> None:
        raise OSError("port in use")

    ready = asyncio.Event()
    task = asyncio.create_task(dies())
    with pytest.raises(RuntimeError, match="stopped before it was ready"):
        await main.until_ready(ready, task)


@pytest.mark.anyio
async def test_startup_fails_when_the_pairing_never_gets_ready() -> None:
    ready = asyncio.Event()
    task = asyncio.create_task(asyncio.sleep(30))
    try:
        with pytest.raises(TimeoutError):
            await main.until_ready(ready, task, timeout=0.05)
    finally:
        task.cancel()


@pytest.mark.anyio
async def test_startup_goes_on_once_the_pairing_is_ready() -> None:
    ready = asyncio.Event()
    task = asyncio.create_task(asyncio.sleep(30))
    ready.set()
    try:
        await main.until_ready(ready, task)
    finally:
        task.cancel()
