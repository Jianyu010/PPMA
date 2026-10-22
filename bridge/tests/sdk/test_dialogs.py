"""How connectors show PPMA to the person (#548, #614, #621): ``ppma_bridge.sdk.dialogs``.

The desktop app is reached over loopback with a bearer token from its notices file; without it
the connector falls back to macOS's own dialogs, whose argv carries values as arguments, never
inside the script.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from ppma_bridge.sdk.dialogs import (
    CHOOSE_SCRIPT,
    KIND_TITLES,
    LATER,
    LATER_LABEL,
    LATER_LABELS,
    NOTIFY_SCRIPT,
    NOTIFY_SUBTITLE_SCRIPT,
    PICK_SCRIPT,
    TEXT_SCRIPT,
    Choice,
    DesktopAsker,
    MacAsker,
    NoAnswer,
    NullAsker,
    Snooze,
    Why,
    dialog_text,
    severity_kind,
)

pytestmark = pytest.mark.anyio

YES_NO = [Choice("Yes", "Says yes"), Choice("No", "Says no")]


# ------------------------------------------------------------------------- the macOS fallback


def test_an_update_notification_has_no_severity_subtitle() -> None:
    # #614: "info" under the title said nothing to the person.
    argv = MacAsker().notify_argv("Request received", "PPMA noted it.", "update")
    assert argv == ["/usr/bin/osascript", "-e", NOTIFY_SCRIPT, "Request received", "PPMA noted it."]


def test_a_notification_that_needs_attention_says_so() -> None:
    argv = MacAsker().notify_argv("Title", "Body", "attention")
    assert argv == [
        "/usr/bin/osascript",
        "-e",
        NOTIFY_SUBTITLE_SCRIPT,
        "Title",
        "Body",
        "Needs your attention",
    ]


def test_severity_maps_to_a_kind() -> None:
    assert severity_kind("info") == "update"
    assert severity_kind(None) == "update"
    assert severity_kind("warning") == "attention"
    assert severity_kind("critical") == "attention"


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


def test_the_dialog_body_leads_with_the_whole_heading_and_says_why() -> None:
    # #621: the matter was the window title, which macOS crops.
    long = "Delete the pending review this connector created on a pull request in the repository"
    text = dialog_text(long, "repo: Jianyu010/PPMA\nnumber: 617", Why(rationale="live check"))
    assert text == f"{long}\n\nrepo: Jianyu010/PPMA\nnumber: 617\n\nWhy: live check"


async def test_a_mac_question_is_titled_by_its_kind_and_offers_ask_me_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []

    async def run(self: MacAsker, argv: list[str], timeout_s: float) -> str | None:
        seen.append(argv)
        return LATER_LABEL

    monkeypatch.setattr(MacAsker, "_run", run)
    answer = await MacAsker().choose("Delete the review?", "number: 617", YES_NO, 60.0)
    assert answer == LATER
    assert seen[0][3] == KIND_TITLES["decision"]
    assert seen[0][4].startswith("Delete the review?")
    assert seen[0][-3:] == ["Yes", "No", LATER_LABEL]


async def test_more_than_three_choices_become_a_list_on_the_mac(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []

    async def run(self: MacAsker, argv: list[str], timeout_s: float) -> str | None:
        seen.append(argv)
        return "c"

    monkeypatch.setattr(MacAsker, "_run", run)
    choices = [Choice(label) for label in "abcd"]
    assert await MacAsker().choose("Which?", "", choices, 60.0) == "c"
    assert seen[0][2] == PICK_SCRIPT
    assert seen[0][-5:] == ["a", "b", "c", "d", LATER_LABEL]


async def test_three_choices_fill_the_buttons_so_a_list_keeps_ask_me_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Review F3: the fallback always offers *Ask me later*, like the desktop window.
    seen: list[list[str]] = []

    async def run(self: MacAsker, argv: list[str], timeout_s: float) -> str | None:
        seen.append(argv)
        return LATER_LABEL

    monkeypatch.setattr(MacAsker, "_run", run)
    choices = [Choice(label) for label in "abc"]
    assert await MacAsker().choose("Which?", "", choices, 60.0) == LATER
    assert seen[0][2] == PICK_SCRIPT
    assert seen[0][-4:] == ["a", "b", "c", LATER_LABEL]


async def test_null_asker_logs_and_can_ask_nothing() -> None:
    asker = NullAsker()
    await asker.notify("Title", "Body", kind="attention")
    with pytest.raises(NoAnswer):
        await asker.choose("t", "p", YES_NO, 1.0)
    with pytest.raises(NoAnswer):
        await asker.text("t", "p", 1.0)
    with pytest.raises(NoAnswer):
        await asker.pick("t", "p", YES_NO, 1.0)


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
    monkeypatch.setattr("ppma_bridge.sdk.dialogs._GIVE_UP_OVERHEAD", 0.0)
    with pytest.raises(NoAnswer):
        await MacAsker()._run(_script("import time; time.sleep(30)"), 0.2)


async def test_an_answer_is_returned() -> None:
    assert await MacAsker()._run(_script("print('Yes')"), 5.0) == "Yes"


async def test_a_cancelled_dialog_kills_its_process(tmp_path: Path) -> None:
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
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


def test_dialogs_that_give_up_raise_the_gave_up_error() -> None:
    assert 'error "gave up" number 1001' in CHOOSE_SCRIPT
    assert 'error "gave up" number 1001' in TEXT_SCRIPT


# --------------------------------------------------------------------------- the desktop app


class Recorder:
    """A fallback asker that records what reached it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    async def notify(
        self, title: str, body: str, *, kind: str = "update", app: Any = None, ref: Any = None
    ) -> None:
        self.calls.append(("notify", (title, body, kind)))

    async def choose(
        self, heading: str, prompt: str, choices: Any, timeout_s: float, **_: Any
    ) -> str:
        self.calls.append(("choose", [c.label for c in choices]))
        return "Yes"

    async def text(self, heading: str, prompt: str, timeout_s: float, **_: Any) -> str:
        self.calls.append(("text", heading))
        return "typed"

    async def pick(
        self, heading: str, prompt: str, choices: Any, timeout_s: float, **_: Any
    ) -> str:
        self.calls.append(("pick", [c.label for c in choices]))
        return "d"


def _desktop(
    tmp_path: Path, answer: dict[str, Any] | None = None, status: int = 200
) -> tuple[DesktopAsker, Recorder, list[tuple[str, dict[str, Any], str]]]:
    notices = tmp_path / "notices.json"
    notices.write_text(json.dumps({"port": 4321, "token": "secret"}))
    seen: list[tuple[str, dict[str, Any], str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            (request.url.path, json.loads(request.content), request.headers["Authorization"])
        )
        return httpx.Response(status, json=answer or {"status": "shown"})

    fallback = Recorder()
    asker = DesktopAsker(fallback, discovery=notices, transport=httpx.MockTransport(handler))
    return asker, fallback, seen


async def test_a_notification_goes_to_the_desktop_app_as_ppma(tmp_path: Path) -> None:
    asker, fallback, seen = _desktop(tmp_path)
    await asker.notify("Request received", "PPMA noted it.", kind="update", app="notify")
    assert seen == [
        (
            "/v1/notify",
            {
                "title": "Request received",
                "body": "PPMA noted it.",
                "kind": "update",
                "app": "notify",
            },
            "Bearer secret",
        )
    ]
    assert fallback.calls == []


async def test_a_question_carries_every_choice_its_effect_and_why(tmp_path: Path) -> None:
    asker, _, seen = _desktop(tmp_path, {"status": "answered", "answer": "No"})
    choices = [
        Choice("Allow", "Deletes it"),
        Choice("Don't allow", "Nothing changes"),
        Choice("Edit"),
    ]
    why = Why(space="me", decision_id="01J0000000000000000000000A", rationale="live check")
    answer = await asker.choose("Delete the pending review?", "number: 617", choices, 30.0, why=why)
    assert answer == "No"
    path, body, _ = seen[0]
    assert path == "/v1/ask"
    assert body["kind"] == "decision"
    assert body["heading"] == "Delete the pending review?"
    assert [c["label"] for c in body["choices"]] == ["Allow", "Don't allow", "Edit"]
    assert body["choices"][0]["effect"] == "Deletes it"
    assert body["why"] == {"space": "me", "decision_id": why.decision_id, "rationale": "live check"}
    assert body["later"]["label"] == LATER_LABEL
    assert body["timeout_s"] == 30


@pytest.mark.parametrize(
    ("status", "expected"), [("later", LATER), ("closed", None), ("dismissed", None)]
)
async def test_later_and_closed_are_told_apart(
    tmp_path: Path, status: str, expected: str | None
) -> None:
    asker, _, _ = _desktop(tmp_path, {"status": status})
    assert await asker.choose("h", "p", YES_NO, 5.0) == expected


async def test_a_timed_out_desktop_question_is_no_answer(tmp_path: Path) -> None:
    asker, _, _ = _desktop(tmp_path, {"status": "timeout"})
    with pytest.raises(NoAnswer):
        await asker.text("h", "p", 5.0)


async def test_without_the_desktop_app_the_fallback_shows_it(tmp_path: Path) -> None:
    fallback = Recorder()
    asker = DesktopAsker(fallback, discovery=tmp_path / "missing.json")
    await asker.notify("t", "b", kind="attention")
    assert await asker.choose("h", "p", YES_NO, 5.0) == "Yes"
    assert await asker.text("h", "p", 5.0) == "typed"
    assert await asker.pick("h", "p", [Choice(x) for x in "abcd"], 5.0) == "d"
    assert [name for name, _ in fallback.calls] == ["notify", "choose", "text", "pick"]


async def test_a_refusing_desktop_app_falls_back(tmp_path: Path) -> None:
    asker, fallback, _ = _desktop(tmp_path, status=401)
    assert await asker.choose("h", "p", YES_NO, 5.0) == "Yes"
    assert fallback.calls == [("choose", ["Yes", "No"])]


def test_snooze_puts_a_question_off_and_forgets_settled_ones() -> None:
    snooze = Snooze(seconds=600)
    assert snooze.due("a", 0.0)
    snooze.later("a", 0.0)
    assert not snooze.due("a", 599.0)
    assert snooze.due("a", 600.0)
    snooze.later("b", 0.0)
    snooze.keep({"a"})
    assert snooze.due("b", 1.0)


async def test_a_dialog_that_could_not_be_shown_is_no_answer_not_a_dismissal() -> None:
    code = "import sys; sys.stderr.write('execution error: Not authorized (-1743)'); sys.exit(1)"
    with pytest.raises(NoAnswer):
        await MacAsker()._run(_script(code), 5.0)


async def test_a_real_choice_worded_ask_me_later_is_an_answer_not_a_snooze(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Review F4: the snooze is a marker, not the button's wording.
    seen: list[list[str]] = []

    async def run(self: MacAsker, argv: list[str], timeout_s: float) -> str | None:
        seen.append(argv)
        return LATER_LABEL

    monkeypatch.setattr(MacAsker, "_run", run)
    choices = [Choice(LATER_LABEL), Choice("Now")]
    assert await MacAsker().choose("When?", "", choices, 60.0) == LATER_LABEL
    assert seen[0][-3:] == [LATER_LABEL, "Now", "Not now"]  # the snooze takes a free wording
    assert LATER != LATER_LABEL


async def test_a_typed_answer_that_reads_ask_me_later_is_an_answer(tmp_path: Path) -> None:
    asker, _, _ = _desktop(tmp_path, {"status": "answered", "answer": LATER_LABEL})
    assert await asker.text("When?", "", 5.0) == LATER_LABEL


async def test_the_desktop_snooze_button_never_shares_a_real_choices_wording(
    tmp_path: Path,
) -> None:
    # Review F1 on #648: the desktop path used to send "Ask me later" anyway.
    asker, _, seen = _desktop(tmp_path, {"status": "later"})
    assert await asker.choose("When?", "", [Choice(LATER_LABEL), Choice("Now")], 5.0) == LATER
    assert seen[-1][1]["later"]["label"] == "Not now"
    taken = [Choice(label) for label in LATER_LABELS]
    await asker.choose("When?", "", taken, 5.0)
    assert seen[-1][1]["later"] is None  # no free wording: no snooze button at all
