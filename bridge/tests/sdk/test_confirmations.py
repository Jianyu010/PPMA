"""The SDK's one confirmation loop: every app's asked commands reach the person (#1607)."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from ppma_bridge.sdk import AppRuntime, Confirmation, ManualClock, ToolCall
from ppma_bridge.sdk.confirmations import (
    MAX_DIALOG,
    Action,
    Confirmer,
    NotOffered,
    Stale,
    digest,
)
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
from ppma_bridge.sdk.pairing import NativePairing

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


# ----------------------------------------------------------------- the Feed's copy (#1650)


async def test_the_listing_says_what_the_window_would_ask(
    runtime: AppRuntime, command: CommandFactory, clock: ManualClock
) -> None:
    _asked(runtime, [])
    cmd = await _pending(runtime, command)
    confirmer = _confirmer(runtime, FakeAsker(), clock)

    [listed] = confirmer.listing()

    question = confirmer.question(runtime.pending_confirmations()[0])
    assert listed["command_id"] == cmd.id
    assert listed["app"] == runtime.manifest.app
    assert (listed["heading"], listed["prompt"]) == (question.heading, question.prompt)
    assert [c["label"] for c in listed["choices"]] == [ALLOW, DONT_ALLOW]
    assert listed["decision_id"] == cmd.decision_id
    assert listed["occurred_at"] == cmd.occurred_at.isoformat()
    assert listed["digest"] == digest(question)


@pytest.mark.parametrize(
    ("action", "status", "runs"),
    [("allow", "executed", 1), ("dont_allow", "rejected", 0), ("dismiss", "dismissed", 0)],
)
async def test_a_feed_answer_settles_the_command_once(
    runtime: AppRuntime,
    backend: Any,
    command: CommandFactory,
    clock: ManualClock,
    action: Action,
    status: str,
    runs: int,
) -> None:
    calls: list[dict[str, Any]] = []
    _asked(runtime, calls)
    cmd = await _pending(runtime, command)
    confirmer = _confirmer(runtime, FakeAsker(), clock)
    shown = confirmer.listing()[0]["digest"]

    assert await confirmer.decide(cmd.id, action, shown) == status
    with pytest.raises(KeyError):
        await confirmer.decide(cmd.id, action, shown)  # never twice
    await runtime.deliver_outbox()

    assert len(calls) == runs
    payload = backend.outcome_posts()[-1]["payload"]
    assert (payload["status"], payload["path"]) == (status, "asked")


async def test_a_feed_answer_to_changed_words_is_refused(
    runtime: AppRuntime, command: CommandFactory, clock: ManualClock
) -> None:
    calls: list[dict[str, Any]] = []
    _asked(runtime, calls)
    cmd = await _pending(runtime, command)
    wording = ["first words"]

    def describe(item: Confirmation) -> Confirm:
        return Confirm("PPMA wants to: x", wording[0], (Choice(ALLOW), Choice(DONT_ALLOW)), Why())

    confirmer = _confirmer(runtime, FakeAsker(), clock, describe=describe)
    shown = confirmer.listing()[0]["digest"]
    wording[0] = "the note changed meanwhile"

    with pytest.raises(Stale):
        await confirmer.decide(cmd.id, "allow", shown)
    assert calls == []
    assert len(runtime.pending_confirmations()) == 1  # still asked; look again


async def test_a_window_closes_once_its_command_is_settled_elsewhere(
    runtime: AppRuntime, command: CommandFactory, clock: ManualClock
) -> None:
    _asked(runtime, [])
    cmd = await _pending(runtime, command)
    closed = asyncio.Event()

    class Hanging(FakeAsker):
        async def choose(self, *args: Any, **kwargs: Any) -> str | None:
            self.asked.append({})
            try:
                await asyncio.Event().wait()  # nobody touches the window
            finally:
                closed.set()
            return None

    asker = Hanging()
    confirmer = Confirmer(runtime, asker, now=clock.now, settled_poll=0.01)
    showing = asyncio.create_task(confirmer.confirm_pending())
    while not asker.asked:
        await asyncio.sleep(0)

    await confirmer.decide(cmd.id, "dont_allow", confirmer.listing()[0]["digest"])

    assert await asyncio.wait_for(showing, 2) == 1
    assert closed.is_set()
    assert runtime.pending_confirmations() == []


async def test_the_pairing_port_lists_and_answers_confirmations(
    tmp_path: Path, runtime: AppRuntime, command: CommandFactory
) -> None:
    calls: list[dict[str, Any]] = []
    _asked(runtime, calls)
    cmd = await _pending(runtime, command)
    pairing = NativePairing(
        runtime, runtime.manifest, tmp_path / "pair.db", "http://127.0.0.1:8002"
    )
    app = FastAPI()
    app.include_router(pairing.router())
    key = {"X-PPMA-Pairing-Key": pairing.key}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8002"
    ) as http:
        assert (await http.get("/_ppma/confirmations")).status_code == 403  # pairing key only
        listed = (await http.get("/_ppma/confirmations", headers=key)).json()["confirmations"]
        assert [item["command_id"] for item in listed] == [cmd.id]
        path = f"/_ppma/confirmations/{cmd.id}"

        stale = await http.post(path, headers=key, json={"action": "allow", "digest": "0" * 64})
        assert stale.status_code == 409
        answer = {"action": "allow", "digest": listed[0]["digest"]}
        done = await http.post(path, headers=key, json=answer)
        assert done.status_code == 200
        assert done.json() == {"command_id": cmd.id, "status": "executed"}
        assert (await http.post(path, headers=key, json=answer)).status_code == 404
        bad = await http.post(path, headers=key, json={"action": "maybe", "digest": "0" * 64})
        assert bad.status_code == 422

    assert calls == [{"x": 1}]


async def test_an_answer_the_question_does_not_offer_is_refused(
    tmp_path: Path, runtime: AppRuntime, command: CommandFactory, clock: ManualClock
) -> None:
    """#1660 F2: an Allow to a question offering only Don't allow never runs the command."""
    calls: list[dict[str, Any]] = []
    _asked(runtime, calls)
    cmd = await _pending(runtime, command)
    shown: list[str] = []

    def describe(item: Confirmation) -> Confirm:
        return Confirm("PPMA wants to: x", "cannot show it", (Choice(DONT_ALLOW),), Why())

    confirmer = _confirmer(
        runtime,
        FakeAsker(),
        clock,
        describe=describe,
        presented=lambda item, question: shown.append(question.prompt),
    )
    pairing = NativePairing(
        runtime, runtime.manifest, tmp_path / "pair.db", "http://127.0.0.1:8002"
    )
    pairing.confirmer = confirmer
    assert confirmer.listing()
    assert shown == []  # listing presents nothing (#1660 F1)
    app = FastAPI()
    app.include_router(pairing.router())
    key = {"X-PPMA-Pairing-Key": pairing.key}
    answer = {"action": "allow", "digest": confirmer.listing()[0]["digest"]}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8002"
    ) as http:
        refused = await http.post(f"/_ppma/confirmations/{cmd.id}", headers=key, json=answer)

    assert refused.status_code == 422
    assert calls == []
    assert len(runtime.pending_confirmations()) == 1
    with pytest.raises(NotOffered):
        await confirmer.decide(cmd.id, "allow", answer["digest"])
    assert await confirmer.decide(cmd.id, "dont_allow", answer["digest"]) == "rejected"
    assert shown == ["cannot show it"]  # presented once, when the matching answer came in
