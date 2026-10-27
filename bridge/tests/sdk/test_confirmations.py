"""The SDK's one confirmation loop: every app's asked commands reach the person (#1607)."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from ppma_bridge.sdk import AppRuntime, Confirmation, ManualClock, ToolCall
from ppma_bridge.sdk.confirmations import MAX_DIALOG, Confirmer
from ppma_bridge.sdk.dialogs import (
    ALLOW,
    DONT_ALLOW,
    LATER,
    Choice,
    Confirm,
    DesktopAsker,
    MacAsker,
    NoAnswer,
    NullAsker,
    Why,
    default_asker,
)

from ppma_contracts.envelope import Message

pytestmark = pytest.mark.anyio

CommandFactory = Callable[..., Message]


class FakeAsker:
    """Answers each window with the next scripted answer; an exception is raised instead."""

    def __init__(self, answers: Sequence[str | Exception | None] = ()) -> None:
        self.answers = list(answers)
        self.asked: list[dict[str, Any]] = []
        self.during: Callable[[], Any] | None = None

    async def choose(
        self,
        heading: str,
        prompt: str,
        choices: Sequence[Choice],
        timeout_s: float,
        *,
        kind: str = "decision",
        why: Why | None = None,
        app: str | None = None,
    ) -> str | None:
        self.asked.append(
            {
                "heading": heading,
                "prompt": prompt,
                "choices": [c.label for c in choices],
                "timeout_s": timeout_s,
                "why": why,
                "app": app,
            }
        )
        if self.during is not None:
            await self.during()
        answer = self.answers.pop(0) if self.answers else None
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def notify(self, *args: Any, **kwargs: Any) -> None:
        """Unused by the loop."""

    async def text(self, *args: Any, **kwargs: Any) -> str | None:
        raise NoAnswer("unused")

    async def pick(self, *args: Any, **kwargs: Any) -> str | None:
        raise NoAnswer("unused")


def _asked(runtime: AppRuntime, calls: list[dict[str, Any]]) -> None:
    @runtime.local_tool("demo.ask_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        calls.append(call.args)
        return {"done": True}


async def _pending(runtime: AppRuntime, command: CommandFactory, **kwargs: Any) -> Message:
    cmd = command("demo.ask_thing", args={"x": 1}, confidence=1.0, **kwargs)
    await runtime._handle_command(cmd)
    assert [item.command_id for item in runtime.pending_confirmations()] == [cmd.id]
    return cmd


def _confirmer(runtime: AppRuntime, asker: FakeAsker, clock: ManualClock, **kw: Any) -> Confirmer:
    return Confirmer(runtime, asker, now=clock.now, **kw)


async def test_allow_runs_the_asked_command_once_on_the_asked_path(
    runtime: AppRuntime, backend: Any, command: CommandFactory, clock: ManualClock
) -> None:
    calls: list[dict[str, Any]] = []
    _asked(runtime, calls)
    await _pending(runtime, command)
    asker = FakeAsker([ALLOW])
    confirmer = _confirmer(runtime, asker, clock)

    assert await confirmer.confirm_pending() == 1
    assert await confirmer.confirm_pending() == 0  # settled: never shown twice
    await runtime.deliver_outbox()

    assert calls == [{"x": 1}]
    payload = backend.outcome_posts()[-1]["payload"]
    assert (payload["status"], payload["path"]) == ("executed", "asked")
    window = asker.asked[0]
    assert window["app"] == runtime.manifest.app
    assert window["choices"] == [ALLOW, DONT_ALLOW]
    assert window["heading"].startswith("PPMA wants to:")
    assert "x: 1" in window["prompt"]
    assert confirmer.shown == set()  # gone from the pending list, so forgotten


async def test_dont_allow_rejects_without_running(
    runtime: AppRuntime, backend: Any, command: CommandFactory, clock: ManualClock
) -> None:
    calls: list[dict[str, Any]] = []
    _asked(runtime, calls)
    await _pending(runtime, command)

    await _confirmer(runtime, FakeAsker([DONT_ALLOW]), clock).confirm_pending()
    await runtime.deliver_outbox()

    assert calls == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert (payload["status"], payload["path"]) == ("rejected", "asked")


@pytest.mark.parametrize(
    "silence", [None, NoAnswer("timed out"), RuntimeError("window broke"), "Something else"]
)
async def test_silence_is_not_a_refusal_and_the_question_comes_back(
    runtime: AppRuntime,
    backend: Any,
    command: CommandFactory,
    clock: ManualClock,
    silence: str | Exception | None,
) -> None:
    calls: list[dict[str, Any]] = []
    _asked(runtime, calls)
    await _pending(runtime, command)
    confirmer = _confirmer(runtime, FakeAsker([silence, ALLOW]), clock)

    assert await confirmer.confirm_pending() == 1
    assert len(runtime.pending_confirmations()) == 1  # still asked; nothing reported
    assert backend.outcome_posts() == []
    assert await confirmer.confirm_pending() == 1  # shown again
    assert calls == [{"x": 1}]


async def test_ask_me_later_waits_ten_minutes(
    runtime: AppRuntime, command: CommandFactory, clock: ManualClock
) -> None:
    _asked(runtime, [])
    await _pending(runtime, command, expires_in=3600.0)
    confirmer = _confirmer(runtime, FakeAsker([LATER, DONT_ALLOW]), clock)

    assert await confirmer.confirm_pending() == 1
    clock.advance(timedelta(minutes=9))
    assert await confirmer.confirm_pending() == 0  # put off
    clock.advance(timedelta(minutes=2))
    assert await confirmer.confirm_pending() == 1
    assert runtime.pending_confirmations() == []


async def test_nothing_is_shown_while_not_connected(
    runtime: AppRuntime, command: CommandFactory, clock: ManualClock
) -> None:
    _asked(runtime, [])
    await _pending(runtime, command)
    linked = [False]
    asker = FakeAsker([ALLOW])
    confirmer = _confirmer(runtime, asker, clock, connected=lambda: linked[0])

    assert await confirmer.confirm_pending() == 0
    assert asker.asked == []
    linked[0] = True
    assert await confirmer.confirm_pending() == 1


async def test_a_command_that_expired_while_shown_is_reported_expired(
    runtime: AppRuntime, backend: Any, command: CommandFactory, clock: ManualClock
) -> None:
    calls: list[dict[str, Any]] = []
    _asked(runtime, calls)
    await _pending(runtime, command, expires_in=10)
    asker = FakeAsker([ALLOW])

    async def expire() -> None:
        clock.advance(timedelta(seconds=11))
        await runtime._sweep_expired()

    asker.during = expire
    confirmer = _confirmer(runtime, asker, clock)

    assert await confirmer.confirm_pending() == 1  # the late Allow is logged, not raised
    await runtime.deliver_outbox()

    assert calls == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert (payload["status"], payload["path"]) == ("expired", "asked")
    assert asker.asked[0]["timeout_s"] == pytest.approx(10.0)


async def test_an_asker_that_raises_key_error_is_asked_again(
    runtime: AppRuntime, command: CommandFactory, clock: ManualClock
) -> None:
    """A KeyError means the window failed, not that the command settled: ask again (#1651 F3)."""
    _asked(runtime, [])
    await _pending(runtime, command)
    asker = FakeAsker([KeyError("malformed desktop response"), ALLOW])
    confirmer = _confirmer(runtime, asker, clock)

    assert await confirmer.confirm_pending() == 1
    assert confirmer.shown == set()  # not marked settled: the next pass asks again
    assert await confirmer.confirm_pending() == 1
    assert len(asker.asked) == 2
    await runtime.deliver_outbox()


async def test_a_window_never_waits_past_an_hour(
    runtime: AppRuntime, command: CommandFactory, clock: ManualClock
) -> None:
    _asked(runtime, [])
    await _pending(runtime, command, expires_in=86400.0)
    asker = FakeAsker([None])

    await _confirmer(runtime, asker, clock).confirm_pending()

    assert asker.asked[0]["timeout_s"] == MAX_DIALOG


async def test_an_app_can_word_its_own_question(
    runtime: AppRuntime, command: CommandFactory, clock: ManualClock
) -> None:
    _asked(runtime, [])
    await _pending(runtime, command)
    seen: list[Confirmation] = []

    def describe(item: Confirmation) -> Confirm:
        seen.append(item)
        return Confirm("PPMA wants to: change the thing", "the diff", (Choice(ALLOW),), Why())

    asker = FakeAsker([None])
    await _confirmer(runtime, asker, clock, describe=describe).confirm_pending()

    assert seen[0].args == {"x": 1}
    assert asker.asked[0]["heading"] == "PPMA wants to: change the thing"
    assert asker.asked[0]["prompt"] == "the diff"


async def test_a_failing_description_falls_back_to_the_arguments(
    runtime: AppRuntime, command: CommandFactory, clock: ManualClock
) -> None:
    _asked(runtime, [])
    await _pending(runtime, command)

    def describe(item: Confirmation) -> Confirm:
        raise ValueError("cannot read the note")

    asker = FakeAsker([None])
    await _confirmer(runtime, asker, clock, describe=describe).confirm_pending()

    assert "x: 1" in asker.asked[0]["prompt"]


async def test_a_confirmation_pending_before_a_restart_is_shown_after_it(
    tmp_path: Path,
    runtime_factory: Callable[..., AppRuntime],
    backend: Any,
    command: CommandFactory,
    clock: ManualClock,
) -> None:
    store = tmp_path / "app.db"
    first = runtime_factory(store)
    _asked(first, [])
    await _pending(first, command)
    first.close()

    second = runtime_factory(store)
    calls: list[dict[str, Any]] = []
    _asked(second, calls)
    await _confirmer(second, FakeAsker([ALLOW]), clock).confirm_pending()

    assert calls == [{"x": 1}]


def test_the_default_asker_reaches_the_desktop_app_on_every_os() -> None:
    windows = default_asker(platform="win32")
    mac = default_asker(platform="darwin")

    assert isinstance(windows, DesktopAsker)
    assert isinstance(windows._fallback, NullAsker)
    assert isinstance(mac, DesktopAsker)
    assert isinstance(mac._fallback, MacAsker)
    assert isinstance(default_asker(no_dialogs=True, platform="darwin"), NullAsker)
