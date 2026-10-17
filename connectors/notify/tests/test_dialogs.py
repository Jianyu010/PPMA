"""Tests for the dialogs (#548): argv carries values as arguments, never inside the script."""

from __future__ import annotations

import pytest
from ppma_notify.dialogs import (
    CHOOSE_SCRIPT,
    NOTIFY_SCRIPT,
    NOTIFY_SUBTITLE_SCRIPT,
    PICK_SCRIPT,
    TEXT_SCRIPT,
    MacAsker,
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


async def test_null_asker_logs_and_answers_nothing() -> None:
    asker = NullAsker()
    await asker.notify("Title", "Body", "info")
    assert await asker.choose("t", "p", ["a", "b"], 1.0) is None
    assert await asker.text("t", "p", 1.0) is None
    assert await asker.pick("t", "p", ["a"], 1.0) is None
