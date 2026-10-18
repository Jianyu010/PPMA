"""Tests for the dialogs (#548): argv carries values as arguments, never inside the script."""

from __future__ import annotations

import asyncio
import os
import sys
from typing import Any

import pytest
from ppma_notify.dialogs import (
    CHOOSE_SCRIPT,
    NOTIFY_SCRIPT,
    NOTIFY_SUBTITLE_SCRIPT,
    PICK_SCRIPT,
    TEXT_SCRIPT,
    MacAsker,
    NoAnswer,
    NullAsker,
)

pytestmark = pytest.mark.anyio


def test_notify_argv_passes_values_as_arguments() -> None:
    argv = MacAsker().notify_argv("Title", "Body", "warning")
    assert argv == ["/usr/bin/osascript", "-e", NOTIFY_SUBTITLE_SCRIPT, "Title", "Body", "warning"]


def test_notify_argv_without_subtitle_uses_plain_script() -> None:
    argv = MacAsker().notify_argv("Title", "Body")
    assert argv == ["/usr/bin/osascript", "-e", NOTIFY_SCRIPT, "Title", "Body"]


def test_choose_argv_passes_buttons_as_arguments() -> None:
    argv = MacAsker().choose_argv("PPMA", "Tea?", ["Yes", "No"], 300.0)
    assert argv == ["/usr/bin/osascript", "-e", CHOOSE_SCRIPT, "PPMA", "Tea?", "300", "Yes", "No"]


def test_choose_argv_never_puts_an_option_in_the_script() -> None:
    hostile = '"; do shell script "rm -rf ~'
    argv = MacAsker().choose_argv("T", "P", [hostile], 10.0)
    assert "rm -rf" not in argv[2]
    assert hostile in argv[3:]


def test_text_argv_uses_a_free_text_dialog() -> None:
    argv = MacAsker().text_argv("PPMA", "How many?", 42.0)
    assert argv == ["/usr/bin/osascript", "-e", TEXT_SCRIPT, "PPMA", "How many?", "42"]
    assert 'default answer ""' in argv[2]


def test_pick_argv_passes_options_as_arguments() -> None:
    argv = MacAsker().pick_argv("PPMA", "Pick?", ["one", "two", "three", "four"])
    assert argv == [
        "/usr/bin/osascript",
        "-e",
        PICK_SCRIPT,
        "PPMA",
        "Pick?",
        "one",
        "two",
        "three",
        "four",
    ]
    assert "choose from list" in argv[2]


async def test_null_asker_logs_and_can_ask_nothing() -> None:
    asker = NullAsker()
    await asker.notify("Title", "Body", "info")
    with pytest.raises(NoAnswer):
        await asker.choose("t", "p", ["a", "b"], 1.0)
    with pytest.raises(NoAnswer):
        await asker.text("t", "p", 1.0)
    with pytest.raises(NoAnswer):
        await asker.pick("t", "p", ["a"], 1.0)


def _script(code: str) -> list[str]:
    """A stand-in for osascript: a Python child that prints and exits like it would."""
    return [sys.executable, "-c", code]


async def test_a_dialog_that_gave_up_is_no_answer_not_a_refusal() -> None:
    code = "import sys; sys.stderr.write('execution error: gave up (1001)'); sys.exit(1)"
    with pytest.raises(NoAnswer):
        await MacAsker()._run(_script(code), 5.0)


async def test_a_closed_dialog_is_none() -> None:
    code = "import sys; sys.stderr.write('execution error: User canceled. (-128)'); sys.exit(1)"
    assert await MacAsker()._run(_script(code), 5.0) is None


async def test_a_dialog_still_open_past_its_timeout_is_killed_and_no_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("ppma_notify.dialogs._GIVE_UP_OVERHEAD", 0.0)
    with pytest.raises(NoAnswer):
        await MacAsker()._run(_script("import time; time.sleep(30)"), 0.2)


async def test_an_answer_is_returned() -> None:
    assert await MacAsker()._run(_script("print('Yes')"), 5.0) == "Yes"


def test_dialogs_that_give_up_raise_the_gave_up_error() -> None:
    assert 'error "gave up" number 1001' in CHOOSE_SCRIPT
    assert 'error "gave up" number 1001' in TEXT_SCRIPT


async def test_a_dialog_that_could_not_be_shown_is_no_answer_not_a_dismissal() -> None:
    code = "import sys; sys.stderr.write('execution error: Not authorized (-1743)'); sys.exit(1)"
    with pytest.raises(NoAnswer):
        await MacAsker()._run(_script(code), 5.0)


async def test_a_cancelled_dialog_kills_its_process(tmp_path: Any) -> None:
    pid_file = tmp_path / "pid"
    code = f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(30)"
    task = asyncio.create_task(MacAsker()._run(_script(code), 30.0))
    for _ in range(200):
        if pid_file.exists() and pid_file.read_text():
            break
        await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    pid = int(pid_file.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
