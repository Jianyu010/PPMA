"""The owner asks PPMA from its own app: the request box posts a ``user.request`` (#653).

``POST /_local/requests`` is owner-only and loopback-only, like the feed's routes. The built-in
``inbox`` app posts the text as a ``user.request`` in space ``me`` through the doorbell, so the
Commander wakes with ``came_in: inbox`` and its replies land in the feed. The feed shows the
request itself at once, as a ``request`` item (#695): no model call, no decision, no Why?.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.api import inbox as inbox_module
from ppma.api.local import LOCAL_SPACE
from ppma.bootstrap import build
from ppma.core.facade.events import Events
from ppma.core.records import INBOX_APP
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from ppma.hyper_agent.ports.errors import PermanentInferenceError
from ppma_contracts.standard import UI_ASK, USER_REQUEST
from tests.api import helpers
from tests.api import system_helpers as v0

DECIDE = "command.decide"
OWNER = "o" * 40


def _silent() -> FakeAgent:
    return FakeAgent({"ingest.intake": v0.intake_title, DECIDE: v0.SILENT_DECIDE}, clock=v0.utcnow)


class Held(FakeAgent):
    """Answers like ``_silent`` once ``go`` is set; until then every ask waits."""

    def __init__(self) -> None:
        super().__init__(
            {"ingest.intake": v0.intake_title, DECIDE: v0.SILENT_DECIDE}, clock=v0.utcnow
        )
        self.go = asyncio.Event()

    async def ask(self, request: AskRequest) -> AskAnswer:
        await self.go.wait()
        return await super().ask(request)


async def _feed(app: FastAPI) -> list[dict[str, Any]]:
    response = await helpers.request(app, "GET", "/_local/feed", headers=helpers.AUTH)
    assert response.status == 200, response.body
    items: list[dict[str, Any]] = response.json()
    return items


async def _ask(
    app: FastAPI,
    body: bytes,
    *,
    headers: dict[str, str] | None = None,
    client: tuple[str, int] = ("127.0.0.1", 50000),
) -> helpers.Response:
    return await helpers.request(
        app,
        "POST",
        "/_local/requests",
        headers={**(headers if headers is not None else helpers.AUTH), **helpers.JSON_HEADERS},
        body=body,
        client=client,
    )


async def _requests(app: FastAPI) -> list[Any]:
    messages = await v0.ledger_messages(app, space=LOCAL_SPACE)
    return [m for m in messages if m.type == USER_REQUEST]


@pytest.mark.anyio
async def test_a_request_is_a_user_request_from_the_inbox(tmp_path: Path) -> None:
    agent = _silent()
    async with v0.v0_backend(tmp_path, agent) as app:
        response = await _ask(app, b'{"text": "Add a focus block tomorrow at 9"}')
        assert response.status == 202, response.body
        accepted = response.json()

        recorded = await v0.wait_for(lambda: _requests(app))
        assert len(recorded) == 1
        message = recorded[0]
        assert message.id == accepted["id"]
        assert message.source.app == INBOX_APP
        assert message.space == LOCAL_SPACE
        assert message.payload == {"text": "Add a focus block tomorrow at 9"}

        decided = await v0.wait_for(lambda: v0.requests_for(agent, DECIDE))
        assert INBOX_APP in v0.block(decided[0], "WOKE_BY")["came_in"]

        # The answer comes from the converse turn beside the intake (ADR-0040); the Commander
        # stays silent and the Core adds no notice of its own (rule 2 in the inbox).
        async def answered() -> list[dict[str, Any]]:
            return [i for i in await _feed(app) if i["kind"] == "answer"]

        (answer,) = await v0.wait_for(answered)
        assert answer["request_id"] == accepted["id"]
        assert isinstance(answer["decision_id"], str)
        await v0.wait_for(lambda: len(v0.requests_for(agent, DECIDE)) >= 1)
        assert await app.state.runtime.settle(10.0)
        assert [i for i in await _feed(app) if i["kind"] == "notification"] == []


@pytest.mark.anyio
async def test_the_feed_shows_a_request_at_once_and_when_it_is_done(tmp_path: Path) -> None:
    """#695: "PPMA received your request" takes no model call; the item is ``working`` until
    the Commander has decided on the request, then ``done``."""
    agent = Held()
    async with v0.v0_backend(tmp_path, agent) as app:
        response = await _ask(app, b'{"text": "Plan my week"}')
        assert response.status == 202, response.body
        request_id = response.json()["id"]

        (item,) = [i for i in await _feed(app) if i["kind"] == "request"]
        assert item["id"] == request_id
        assert item["body"] == "Plan my week"
        assert item["status"] == "working"
        assert item["decision_id"] is None  # a runtime echo: nothing to explain
        assert v0.requests_for(agent, DECIDE) == []
        why = await helpers.request(
            app, "GET", f"/_local/feed/{request_id}/why", headers=helpers.AUTH
        )
        assert why.status == 404

        agent.go.set()

        async def done() -> list[dict[str, Any]]:
            return [i for i in await _feed(app) if i["kind"] == "request" and i["status"] == "done"]

        await v0.wait_for(done)
        assert v0.requests_for(agent, DECIDE)  # done only once the Commander decided


@pytest.mark.anyio
@pytest.mark.parametrize(
    "body",
    [
        b'{"text": ""}',
        b'{"text": "   "}',
        b"{}",
        b'{"text": " \\ufeff\\u200b "}',
        b'{"text": "\\u2063\\u180e\\u0007"}',
        b'{"text": "\\u3164\\uffa0\\u034f\\u2800"}',
    ],
)
async def test_an_empty_request_is_refused(tmp_path: Path, body: bytes) -> None:
    async with v0.v0_backend(tmp_path, _silent()) as app:
        response = await _ask(app, body)
        assert response.status == 422, response.body
        assert await _requests(app) == []


@pytest.mark.anyio
async def test_only_the_local_owner_may_ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_OWNER_TOKEN", OWNER)
    app = build("default", data_dir=tmp_path / "data", agent_instance=_silent(), auth="strict")
    owner = {"authorization": f"Bearer {OWNER}"}
    body = b'{"text": "Add a focus block"}'
    async with app.router.lifespan_context(app):
        await app.state.core.register_manifest(v0.manifest())
        issued = await app.state.core.issue_app_token(v0.manifest().app, revoke_previous=False)
        as_app = {"authorization": f"Bearer {issued.token}"}

        assert (await _ask(app, body, headers={})).status == 401
        assert (await _ask(app, body, headers=as_app)).status == 403
        remote = await _ask(app, body, headers=owner, client=("10.0.0.4", 4411))
        assert remote.status == 403
        assert await _requests(app) == []

        assert (await _ask(app, body, headers=owner)).status == 202


class GateHeld(FakeAgent):
    """The first gate question waits for ``go``; every ask is noted by task and event type."""

    def __init__(self) -> None:
        super().__init__(
            {
                "ingest.extract": v0.extract_title,
                "ingest.intake": v0.intake_title,
                DECIDE: v0.SILENT_DECIDE,
            },
            clock=v0.utcnow,
        )
        self.go = asyncio.Event()
        self.order: list[tuple[str, str]] = []

    async def ask(self, request: AskRequest) -> AskAnswer:
        event = v0.block(request, "EVENT")
        kind = event.get("type", "") if isinstance(event, dict) else ""
        self.order.append((request.task, kind))
        if len(self.order) == 1:
            await self.go.wait()
        return await super().ask(request)


@pytest.mark.anyio
async def test_a_request_goes_before_queued_background_intake(tmp_path: Path) -> None:
    """#688, after #859: a user request still never waits behind background intakes. The
    background events' gates and extracts run before the ingest lock now, so what queues on
    the lock is their judgment: the request's one ask runs before that of the burst behind it."""
    agent = GateHeld()
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest("notes"))
        first, second = (
            v0.event("notes.page_saved", payload={"title": t}, space=LOCAL_SPACE)
            for t in ("A", "B")
        )
        await v0.post(app, first, second, space=LOCAL_SPACE)

        def asked(kind: str) -> list[int]:
            return [i for i, (_, k) in enumerate(agent.order) if k == kind]

        def tasks(task: str) -> list[int]:
            return [i for i, (t, _) in enumerate(agent.order) if t == task]

        # #1164: wait for each step rather than sleep, so a loaded runner cannot reorder them.
        await v0.wait_for(lambda: agent.order)  # the first gate holds
        await v0.wait_for(lambda: len(asked("notes.page_saved")) >= 3)  # the second prepares
        assert (await _ask(app, b'{"text": "Plan my week"}')).status == 202
        await v0.wait_for(lambda: asked(USER_REQUEST))
        agent.go.set()

        burst = await v0.wait_for(lambda: tasks("ingest.burst_jurisdiction"))
        await asyncio.sleep(0.2)  # room for a wrong second jurisdiction to show up
        assert len(tasks("ingest.gate")) == 2
        assert len(tasks("ingest.burst_jurisdiction")) == 1
        assert asked(USER_REQUEST)[0] < burst[0], "the request is never stuck behind the burst"


@pytest.mark.anyio
async def test_a_working_request_is_not_found_by_listing_every_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #720 (F2): the feed is polled every 2 s by every open client; a working
    request's state is read from its event node and the pending wakes, not from ``decisions/``."""
    agent = Held()
    async with v0.v0_backend(tmp_path, agent) as app:
        state = v0.state_of(app)
        listed: list[str] = []
        original = state.list

        async def counting(space: str, *, prefix: str = "") -> Any:
            listed.append(prefix)
            return await original(space, prefix=prefix)

        monkeypatch.setattr(state, "list", counting)
        assert (await _ask(app, b'{"text": "Plan my week"}')).status == 202
        for _ in range(3):
            assert [i["status"] for i in await _feed(app) if i["kind"] == "request"] == ["working"]
        agent.go.set()

        async def done() -> list[dict[str, Any]]:
            return [i for i in await _feed(app) if i["kind"] == "request" and i["status"] == "done"]

        await v0.wait_for(done)
        assert "decisions/" not in listed


class ExtractHeld(FakeAgent):
    """The request's intake ask waits for ``go``; converse answers from the surface at once."""

    def __init__(self) -> None:
        super().__init__(
            {
                "ingest.intake": v0.intake_title,
                "converse.reply": "You run three times a week.",
                DECIDE: v0.SILENT_DECIDE,
            },
            clock=v0.utcnow,
        )
        self.go = asyncio.Event()

    async def ask(self, request: AskRequest) -> AskAnswer:
        if request.task == "ingest.intake":
            await self.go.wait()
        return await super().ask(request)


@pytest.mark.anyio
async def test_a_question_is_answered_while_the_request_is_taken_in(tmp_path: Path) -> None:
    """#662, ADR-0040: one model call over what PPMA holds answers the request at once; the
    intake and the Commander run beside it, and the answer's decision explains it."""
    agent = ExtractHeld()
    async with v0.v0_backend(tmp_path, agent) as app:
        response = await _ask(app, b'{"text": "what do you know about me"}')
        request_id = response.json()["id"]

        async def answered() -> list[dict[str, Any]]:
            return [i for i in await _feed(app) if i["kind"] == "answer"]

        (answer,) = await v0.wait_for(answered)
        assert answer["body"] == "You run three times a week."
        (request,) = [i for i in await _feed(app) if i["kind"] == "request"]
        assert (request["id"], request["status"]) == (request_id, "working")
        assert v0.requests_for(agent, DECIDE) == []  # the Commander has not even woken
        (turn,) = v0.requests_for(agent, "converse.reply")
        assert "also went to PPMA as a request" in turn.instructions
        assert v0.block(turn, "TURN") == "what do you know about me"

        why = await helpers.request(
            app, "GET", f"/_local/feed/{answer['id']}/why", headers=helpers.AUTH
        )
        assert why.status == 200, why.body
        explained = why.json()
        assert explained["decision_id"] == answer["decision_id"]
        kinds = [ref["kind"] for ref in explained["basis"]]
        assert "cost" in kinds  # like every other decision (#367)
        assert "model" in kinds  # (#368)

        agent.go.set()

        async def done() -> list[dict[str, Any]]:
            return [i for i in await _feed(app) if i["kind"] == "request" and i["status"] == "done"]

        await v0.wait_for(done)


@pytest.mark.anyio
async def test_a_request_no_intake_could_take_in_shows_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lane that gives up on the request records the failure and no intake: the item must not
    say ``working`` for ever."""
    monkeypatch.setattr(inbox_module, "FAILED_CHECK_SECONDS", 0.0)
    ingest = Events.ingest

    async def broken(self: Events, space: str, message: Any) -> Any:
        if message.type == USER_REQUEST:
            raise RuntimeError("intake broke")
        return await ingest(self, space, message)

    monkeypatch.setattr(Events, "ingest", broken)
    async with v0.v0_backend(tmp_path, _silent()) as app:
        assert (await _ask(app, b'{"text": "Plan my week"}')).status == 202

        async def failed() -> list[dict[str, Any]]:
            items = await _feed(app)
            return [i for i in items if i["kind"] == "request" and i["status"] == "failed"]

        await v0.wait_for(failed)


def _batch_extract_one(request: AskRequest) -> dict[str, Any]:
    chunk = v0.block(request, "CHUNK")
    events = chunk if isinstance(chunk, list) else []
    return v0.extract(
        *(
            {"event_id": e["id"], "category": "fact", "text": f"{e['type']} {e['id'][-4:]}"}
            for e in events
            if isinstance(e, dict)
        )
    )


class FirstChunkHeld(FakeAgent):
    """The first chunk's batch extract waits for ``go``; every ask is noted by task."""

    def __init__(self) -> None:
        super().__init__(
            {
                "ingest.batch_extract": _batch_extract_one,
                "ingest.intake": v0.intake_title,
                DECIDE: v0.SILENT_DECIDE,
            },
            clock=v0.utcnow,
        )
        self.go = asyncio.Event()
        self.tasks: list[str] = []

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.tasks.append(request.task)
        if self.tasks.count("ingest.batch_extract") == 1 and request.task == "ingest.batch_extract":
            await self.go.wait()
        return await super().ask(request)


@pytest.mark.anyio
async def test_a_request_does_not_wait_for_a_whole_import(tmp_path: Path) -> None:
    """#688, #662: an import's close ingested every chunk under one hold of the space's lock, so
    a request waited for the whole import (eight chunks of two minutes each, live). Now it goes
    in after the chunk that is running."""
    agent = FirstChunkHeld()
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest("notes"))
        history = [
            v0.event(
                "notes.page_saved",
                payload={"title": f"day {day}", "body": "x" * 40_000},
                occurred_at=datetime(2026, 10, day, 9, tzinfo=UTC),
                correlation_id="imp",
                space=LOCAL_SPACE,
            )
            for day in (1, 2, 3)
        ]
        marker = {"import_id": "imp", "source": "notes history"}
        await v0.post(
            app,
            v0.event("import.started", payload=marker, correlation_id="imp", space=LOCAL_SPACE),
            *history,
            v0.event(
                "import.finished",
                payload={"import_id": "imp"},
                correlation_id="imp",
                space=LOCAL_SPACE,
            ),
            space=LOCAL_SPACE,
        )
        await v0.wait_for(lambda: "ingest.batch_extract" in agent.tasks)
        assert (await _ask(app, b'{"text": "Plan my week"}')).status == 202
        await asyncio.sleep(0.2)
        agent.go.set()

        await v0.wait_for(lambda: agent.tasks.count("ingest.batch_extract") >= 3)
        await v0.wait_for(lambda: "ingest.intake" in agent.tasks)
        chunks = [i for i, task in enumerate(agent.tasks) if task == "ingest.batch_extract"]
        assert agent.tasks.index("ingest.intake") < chunks[1]


@pytest.mark.anyio
async def test_a_restart_keeps_the_request_and_its_answer(tmp_path: Path) -> None:
    """Review of #725 (F1): rule 2's notice no longer stands in the feed for the inbox, so the
    request and its answer are read back from the ledger when the inbox starts again."""
    agent = FakeAgent(
        {
            "ingest.intake": v0.intake_title,
            "converse.reply": "You run three times a week.",
            DECIDE: v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )
    data = tmp_path / "data"
    async with serving(data, agent) as app:
        request_id = (await _ask(app, b'{"text": "what do you know about me"}')).json()["id"]

        async def answered() -> list[dict[str, Any]]:
            return [i for i in await _feed(app) if i["kind"] == "answer"]

        (before,) = await v0.wait_for(answered)
        assert await app.state.runtime.settle(10.0)

    async with serving(data, agent) as app:
        (after,) = await v0.wait_for(answered)
        assert after["id"] == before["id"]
        assert after["body"] == "You run three times a week."
        assert after["decision_id"] == before["decision_id"]
        (request,) = [i for i in await _feed(app) if i["kind"] == "request"]
        assert (request["id"], request["body"]) == (request_id, "what do you know about me")
        await v0.wait_for(
            lambda: _statuses(app, request_id), timeout=10.0
        )  # done again once its progress is read
        why = await helpers.request(
            app, "GET", f"/_local/feed/{after['id']}/why", headers=helpers.AUTH
        )
        assert why.status == 200, why.body


async def _statuses(app: FastAPI, request_id: str) -> bool:
    return any(i["id"] == request_id and i["status"] == "done" for i in await _feed(app))


@asynccontextmanager
async def serving(data: Path, agent: Any) -> AsyncIterator[FastAPI]:
    app = build("default", data_dir=data, agent_instance=agent)
    async with app.router.lifespan_context(app):
        yield app


ANSWER = "You run three times a week."


class AnsweredThenDecides(ExtractHeld):
    """``ExtractHeld`` whose Commander answers the request again with ``commands``."""

    def __init__(self, *commands: dict[str, Any], reply: Any = ANSWER) -> None:
        super().__init__()
        self._script["converse.reply"] = reply
        self._script[DECIDE] = v0.decide(list(commands))


async def _answered_then_decided(app: FastAPI, agent: ExtractHeld) -> list[dict[str, Any]]:
    """Ask, wait for the feed's answer, let intake and the Commander run, return the feed."""
    await _ask(app, b'{"text": "what was my latest achievement?"}')

    async def answered() -> list[dict[str, Any]]:
        return [i for i in await _feed(app) if i["kind"] == "answer"]

    await v0.wait_for(answered)
    agent.go.set()

    async def done() -> list[dict[str, Any]]:
        return [i for i in await _feed(app) if i["kind"] == "request" and i["status"] == "done"]

    await v0.wait_for(done)
    return await _feed(app)


def _again(title: str = "Your latest achievement") -> dict[str, Any]:
    return v0.notify([], target=INBOX_APP, title=title, body="A newer citation.")


@pytest.mark.anyio
async def test_the_commander_sees_the_feed_answer_and_does_not_answer_twice(
    tmp_path: Path,
) -> None:
    """#810: the inbox answered the request from memory (ADR-0040); the Commander's wake shows
    that answer, and a decision that only tells the inbox again is not issued."""
    agent = AnsweredThenDecides(_again())
    async with v0.v0_backend(tmp_path, agent) as app:
        feed = await _answered_then_decided(app, agent)
        (decide,) = v0.requests_for(agent, DECIDE)
        assert v0.block(decide, "WOKE_BY")["answered_in_feed"] == ["You run three times a week."]
        assert "answered_in_feed" in decide.instructions
        assert [i["kind"] for i in feed].count("answer") == 1
        assert [i for i in feed if i["kind"] == "notification"] == []


@pytest.mark.anyio
async def test_a_decision_that_also_acts_still_tells_the_inbox(tmp_path: Path) -> None:
    """#810: the guard holds only a second answer; with an ask beside it, both are issued."""
    ask = {
        "target": INBOX_APP,
        "type": "ui.ask",
        "args": {"question": "Should I track citations weekly?", "options": ["Yes", "No"]},
        "about": [],
        "confidence": 0.9,
        "reason": "offer",
        "expires_at": None,
    }
    agent = AnsweredThenDecides(_again(), ask)
    async with v0.v0_backend(tmp_path, agent) as app:
        feed = await _answered_then_decided(app, agent)
        kinds = [i["kind"] for i in feed]
        assert "notification" in kinds
        assert "question" in kinds


@pytest.mark.anyio
async def test_when_the_feed_could_not_answer_the_commander_may(tmp_path: Path) -> None:
    """#810: a converse reply that could not answer is no answer; the Commander's notice goes."""
    agent = AnsweredThenDecides(_again(), reply=PermanentInferenceError("engine down"))
    async with v0.v0_backend(tmp_path, agent) as app:
        feed = await _answered_then_decided(app, agent)
        decide = v0.requests_for(agent, DECIDE)[0]  # the request's wake, before any outcome's
        assert "answered_in_feed" not in v0.block(decide, "WOKE_BY")
        # issued; a later wake (its outcome) may decide the scripted notice again
        told = [i["title"] for i in feed if i["kind"] == "notification"]
        assert "Your latest achievement" in told


@pytest.mark.anyio
async def test_a_withheld_sibling_does_not_let_the_repeat_out(tmp_path: Path) -> None:
    """#815 review F1: the guard judges what the Core issues, so a notice beside a move the Core
    withholds (here a tool no app has) is still not told twice."""
    unknown = {
        "target": "nowhere",
        "type": "nowhere.do_it",
        "args": {},
        "about": [],
        "confidence": 0.9,
        "reason": "act",
        "expires_at": None,
    }
    agent = AnsweredThenDecides(_again(), unknown)
    async with v0.v0_backend(tmp_path, agent) as app:
        feed = await _answered_then_decided(app, agent)
        assert [i for i in feed if i["kind"] == "notification"] == []


class AnswerWhileDeciding(FakeAgent):
    """The feed's answer is held until the Commander starts deciding, and the decision waits for
    it to be recorded: the answer lands mid-wake (#815 review F5)."""

    def __init__(self) -> None:
        super().__init__(
            {
                "ingest.intake": v0.intake_title,
                "converse.reply": ANSWER,
                DECIDE: v0.decide([_again()]),
            },
            clock=v0.utcnow,
        )
        self.deciding = asyncio.Event()
        self.app: FastAPI | None = None

    async def ask(self, request: AskRequest) -> AskAnswer:
        if request.task == "converse.reply":
            await self.deciding.wait()
        if request.task == DECIDE and not self.deciding.is_set():
            self.deciding.set()
            assert self.app is not None
            for _ in range(500):
                if any(i["kind"] == "answer" for i in await _feed(self.app)):
                    break
                await asyncio.sleep(0.01)
        return await super().ask(request)


@pytest.mark.anyio
async def test_an_answer_recorded_while_deciding_still_stops_the_repeat(tmp_path: Path) -> None:
    """#815 review F5: the guard reads the feed's answer again after the model answers."""
    agent = AnswerWhileDeciding()
    async with v0.v0_backend(tmp_path, agent) as app:
        agent.app = app
        await _ask(app, b'{"text": "what was my latest achievement?"}')

        async def done() -> list[dict[str, Any]]:
            return [i for i in await _feed(app) if i["kind"] == "request" and i["status"] == "done"]

        await v0.wait_for(done)
        feed = await _feed(app)
        decide = v0.requests_for(agent, DECIDE)[0]
        assert "answered_in_feed" not in v0.block(decide, "WOKE_BY")  # asked before the answer
        assert [i["kind"] for i in feed].count("answer") == 1
        assert [i for i in feed if i["kind"] == "notification"] == []


@pytest.mark.anyio
async def test_an_empty_feed_answer_lets_the_commander_tell(tmp_path: Path) -> None:
    """#815 review F7: an engine that returns no text leaves the feed's 'nothing to add yet',
    which answers nothing; the Commander's notice goes."""
    agent = AnsweredThenDecides(_again(), reply="")
    async with v0.v0_backend(tmp_path, agent) as app:
        feed = await _answered_then_decided(app, agent)
        decide = v0.requests_for(agent, DECIDE)[0]
        assert "answered_in_feed" not in v0.block(decide, "WOKE_BY")
        told = [i["title"] for i in feed if i["kind"] == "notification"]
        assert "Your latest achievement" in told


# ---------------------------------------------------------------- the reply's language (#931)


def _language_agent(reply: str = "你每周跑步三次。") -> FakeAgent:
    return FakeAgent(
        {
            "ingest.intake": v0.intake_title,
            "converse.reply": reply,
            DECIDE: v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )


async def _answers(app: FastAPI) -> list[dict[str, Any]]:
    return [i for i in await _feed(app) if i["kind"] == "answer"]


@pytest.mark.anyio
async def test_the_answer_is_asked_for_in_the_language_of_the_turn(tmp_path: Path) -> None:
    """#931: the request box's answer follows the user's turn. The converse framing tells the
    model to write the whole reply in the turn's language whatever language the rest of the
    request — the surface, the memories, the app data — is written in, without translating the
    turn or anything internal."""
    agent = _language_agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        body = helpers.json_body({"text": "我平时运动多吗？"})  # noqa: RUF001
        assert (await _ask(app, body)).status == 202, body

        async def answered() -> list[dict[str, Any]]:
            return await _answers(app)

        await v0.wait_for(answered)
        (turn,) = v0.requests_for(agent, "converse.reply")
        assert "Simplified Chinese" in turn.instructions
        assert "whatever language the rest of this request" in turn.instructions
        assert v0.block(turn, "TURN") == "我平时运动多吗？"  # noqa: RUF001


@pytest.mark.anyio
async def test_a_traditional_turn_is_asked_for_in_traditional(tmp_path: Path) -> None:
    agent = _language_agent("好的，我幫你整理。")  # noqa: RUF001
    async with v0.v0_backend(tmp_path, agent) as app:
        body = helpers.json_body({"text": "請幫我整理明天的行程。"})
        assert (await _ask(app, body)).status == 202, body

        async def answered() -> list[dict[str, Any]]:
            return await _answers(app)

        await v0.wait_for(answered)
        (turn,) = v0.requests_for(agent, "converse.reply")
        assert "Traditional Chinese" in turn.instructions


@pytest.mark.anyio
async def test_the_answers_language_follows_each_turn_as_it_changes(tmp_path: Path) -> None:
    """#931: switching language between turns switches the answer's language at once — and
    back."""
    agent = _language_agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        for text in ("我平时运动多吗？", "What about my sleep?", "再总结一下。"):  # noqa: RUF001
            # The count is snapshotted before the ask: a converse that lands between the 202
            # and the check must not raise the bar above what has already happened (#931 F8).
            before = len(v0.requests_for(agent, "converse.reply"))
            assert (await _ask(app, helpers.json_body({"text": text}))).status == 202
            # Bind the count in a default: the check must not see the loop variable move (B023).
            expected = before + 1

            def asked_for(expected: int = expected) -> bool:
                return len(v0.requests_for(agent, "converse.reply")) >= expected

            await v0.wait_for(asked_for)

        first, second, third = v0.requests_for(agent, "converse.reply")
        assert "Simplified Chinese" in first.instructions
        assert "English" in second.instructions
        assert "Chinese" not in second.instructions
        assert "Simplified Chinese" in third.instructions


@pytest.mark.anyio
async def test_an_ambiguous_turn_falls_back_to_the_last_clear_turn(tmp_path: Path) -> None:
    """#931: a turn that shows no language of its own ("OK") is answered in the language of
    the conversation's last clear turn, read back from the space's own ledger."""
    agent = _language_agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        assert (await _ask(app, helpers.json_body({"text": "我平时运动多吗？"}))).status == 202  # noqa: RUF001
        await v0.wait_for(lambda: v0.requests_for(agent, "converse.reply"))
        assert (await _ask(app, helpers.json_body({"text": "OK"}))).status == 202
        await v0.wait_for(lambda: len(v0.requests_for(agent, "converse.reply")) >= 2)

        first, second = v0.requests_for(agent, "converse.reply")
        assert "The user's turn is written in" in first.instructions
        assert "earlier turns" in second.instructions
        assert "Simplified Chinese" in second.instructions


# ------------------------------------------------ what the Commander writes (#1024)


@pytest.mark.anyio
async def test_a_chinese_request_asks_the_commander_for_chinese_texts(tmp_path: Path) -> None:
    """#1024: what the user reads from a wake — every ``ui.notify`` and ``ui.ask`` text, a
    brief's title, body and resource titles — follows the conversation's language, while what
    is not text the user reads (the JSON, the tool names, the ids, times) is never translated.
    A ``ui.notify``'s body is a command argument and is translated (#1024 review F2)."""
    agent = _language_agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        assert (await _ask(app, helpers.json_body({"text": "明天提醒我交作业。"}))).status == 202

        async def decided() -> list[AskRequest]:
            return v0.requests_for(agent, DECIDE)

        (decide,) = await v0.wait_for(decided)
        assert "Write what the user reads" in decide.instructions
        assert "Simplified Chinese" in decide.instructions
        assert "never translate it" in decide.instructions
        assert "`ui.notify`" in decide.instructions


@pytest.mark.anyio
async def test_an_english_request_leaves_the_commander_framing_unchanged(
    tmp_path: Path,
) -> None:
    """#1024: the framing is English already, so an English conversation carries no language
    bullet — the ask keeps exactly the prompt it always did (and its cacheable prefix)."""
    agent = _language_agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        response = await _ask(app, helpers.json_body({"text": "Add a focus block tomorrow"}))
        assert response.status == 202, response.body

        async def decided() -> list[AskRequest]:
            return v0.requests_for(agent, DECIDE)

        (decide,) = await v0.wait_for(decided)
        assert "never translate it" not in decide.instructions


@pytest.mark.anyio
async def test_an_app_event_follows_the_conversations_language(tmp_path: Path) -> None:
    """#1024: a wake with no user text of its own is not suddenly English — it follows the
    conversation's last clear turn, the same read the reply's fallback makes."""
    agent = _language_agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        assert (await _ask(app, helpers.json_body({"text": "我平时运动多吗？"}))).status == 202  # noqa: RUF001

        async def decided() -> list[AskRequest]:
            return v0.requests_for(agent, DECIDE)

        await v0.wait_for(decided)
        await v0.register(app, v0.manifest("notes"))
        await v0.post(
            app,
            v0.event(
                "notes.add_block",
                app="notes",
                payload={"title": "Focus", "start": "2026-10-28T09:00:00Z"},
                space=LOCAL_SPACE,
            ),
            space=LOCAL_SPACE,
        )

        async def again() -> list[AskRequest]:
            return v0.requests_for(agent, DECIDE)[1:]

        (event_wake,) = await v0.wait_for(again)
        assert "Simplified Chinese" in event_wake.instructions


@pytest.mark.anyio
async def test_a_switch_to_english_holds_for_a_wake_about_older_work(tmp_path: Path) -> None:
    """#1024 review F1: the language is read off the wake's own events. A command issued on a
    Chinese request keeps that request among its ``event_ids`` while it is open, so the wake its
    answer raises carries it as provenance; reading the turn off that would keep answering in
    Chinese after the conversation has moved to English."""

    def ask(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            [
                {
                    "target": "notes",
                    "type": UI_ASK,
                    "args": {"question": "Keep this page?"},
                    "about": v0.external_ids(request)[:1],
                    "confidence": 0.8,
                    "reason": "the decision is the user's",
                    "expires_at": None,
                }
            ]
        )

    agent = FakeAgent(
        {
            "ingest.intake": v0.intake_title,
            "converse.reply": "好的。",
            DECIDE: [ask, v0.SILENT_DECIDE],
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        assert (await _ask(app, helpers.json_body({"text": "把明天的时间留出来。"}))).status == 202

        (first,) = await v0.wait_for(lambda: v0.requests_for(agent, DECIDE))
        assert "Simplified Chinese" in first.instructions
        command = (
            await v0.stream_until(
                app,
                lambda m: m.type == UI_ASK,
                app_id=INBOX_APP,
                space=LOCAL_SPACE,
            )
        )[-1]

        # The conversation moves to English only after the ask has gone out.
        assert (await _ask(app, helpers.json_body({"text": "What about tomorrow?"}))).status == 202
        await v0.wait_for(lambda: len(v0.requests_for(agent, DECIDE)) >= 2)

        await v0.post(
            app,
            v0.event(
                "command.outcome",
                app=INBOX_APP,
                payload={"status": "executed", "path": "auto", "result": {"answer": "Yes"}},
                causation_id=command.id,
                space=LOCAL_SPACE,
            ),
            space=LOCAL_SPACE,
        )
        (answer_wake,) = await v0.wait_for(lambda: v0.requests_for(agent, DECIDE)[2:])
        assert "Simplified Chinese" not in answer_wake.instructions


@pytest.mark.anyio
async def test_the_desktop_poll_lists_the_reply_to_a_request_unbudgeted(tmp_path: Path) -> None:
    """#919: the reply to the owner's request reaches the desktop's poll, as ``ready``, without
    taking an interruption allowance: PPMA did not choose to interrupt, the owner asked."""
    async with v0.v0_backend(tmp_path, _silent()) as app:
        response = await _ask(app, b'{"text": "What is on tomorrow?"}')
        assert response.status == 202, response.body
        request_id = response.json()["id"]

        async def replies() -> list[dict[str, Any]]:
            polled = await helpers.request(
                app, "POST", "/_local/interruptions/poll", headers=helpers.AUTH
            )
            assert polled.status == 200, polled.body
            return [i for i in polled.json() if i["kind"] == "answer"]

        (reply,) = await v0.wait_for(replies)
        assert reply["id"] == f"{request_id}.answer"
        assert reply["interruption"] == "ready"
        assert reply["status"] == "delivered"
        # the request itself is no news, and the reply took no allowance
        polled = await helpers.request(
            app, "POST", "/_local/interruptions/poll", headers=helpers.AUTH
        )
        assert [i["kind"] for i in polled.json()].count("request") == 0
        budget = await helpers.request(app, "GET", "/_local/interruptions", headers=helpers.AUTH)
        assert budget.json()["used"] == 0
