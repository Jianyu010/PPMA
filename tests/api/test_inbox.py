"""The PPMA app's own ``inbox`` app: the home feed with no mega-entrance (#599).

The inbox is an app like any other: it is in TOOLS, a ``ui.notify`` to it is executed on receipt
and listed in ``/_local/feed``, and a ``ui.ask`` waits in the feed until the owner answers or
dismisses it there, or its ``expires_at`` passes; each is a ``command.outcome`` from ``inbox`` on
the one ingestion path, and an answer wakes the Commander like any app's answer.
"""

import asyncio
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.api import inbox as inbox_module
from ppma.api.local import LOCAL_SPACE
from ppma.core.records import IMPORTER_APP, INBOX_APP, stream_key
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.flow import Sensitivity
from ppma_contracts.manifest import AppManifest, EventTypeDecl
from ppma_contracts.standard import COMMAND_OUTCOME, UI_ASK
from tests.api import helpers
from tests.api import system_helpers as v0

DECIDE = "command.decide"

NOTES = AppManifest(
    app="notes",
    version="1.0.0",
    display_name="Notes",
    emits=(
        EventTypeDecl(
            type="notes.page_saved",
            description="A page was saved.",
            payload_schema={"type": "object"},
            sensitivity=Sensitivity.GENERAL,
        ),
    ),
)
"""General information needs no clearance for the inbox (rule 13), so the commands issue."""


def _ask(expires_at: str | None = None) -> dict[str, Any]:
    return {
        "target": INBOX_APP,
        "type": UI_ASK,
        "args": {"question": "Which Saturday?", "options": ["Sat 24 Oct", "Sat 31 Oct"]},
        "about": [],
        "confidence": 0.9,
        "reason": "the choice is the user's",
        "expires_at": expires_at,
    }


def _agent(command: Callable[[], dict[str, Any]]) -> FakeAgent:
    """Decide ``command`` once, then stay silent (an answer wakes the Commander again)."""
    calls = 0

    def answer(request: AskRequest) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return v0.decide([command()]) if calls == 1 else v0.SILENT_DECIDE

    return FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "ingest.intake": v0.intake_title,
            DECIDE: answer,
        },
        clock=v0.utcnow,
    )


async def _saved(app: FastAPI) -> None:
    await v0.register(app, NOTES)
    page = v0.event("notes.page_saved", payload={"title": "Tennis with Sam"}, space=LOCAL_SPACE)
    await v0.post(app, page, space=LOCAL_SPACE)


async def _feed(app: FastAPI) -> list[dict[str, Any]]:
    response = await helpers.request(app, "GET", "/_local/feed", headers=helpers.AUTH)
    assert response.status == 200, response.body
    return list(response.json())


async def _question(app: FastAPI, status: str = "pending") -> dict[str, Any] | None:
    return next(
        (i for i in await _feed(app) if i["kind"] == "question" and i["status"] == status), None
    )


async def _committed(app: FastAPI, item_id: str, status: str) -> bool:
    """Whether the Core's own records show ``item_id`` closed (not just the feed's overlay)."""
    listed = await app.state.views.feed_items(LOCAL_SPACE)
    return any(i["id"] == item_id and i["status"] == status for i in listed)


async def _outcomes(app: FastAPI) -> list[dict[str, Any]]:
    messages = await v0.ledger_messages(app, space=LOCAL_SPACE)
    return [m.payload for m in messages if m.type == COMMAND_OUTCOME and m.source.app == INBOX_APP]


@pytest.mark.anyio
async def test_a_notice_to_the_inbox_is_in_the_feed(tmp_path: Path) -> None:
    agent = _agent(lambda: v0.notify([], target=INBOX_APP, title="Tennis noted"))
    async with v0.v0_backend(tmp_path, agent) as app:
        await _saved(app)
        await v0.wait_for(lambda: v0.requests_for(agent, DECIDE))
        tools = {
            item["app"] for item in v0.block(v0.requests_for(agent, DECIDE)[0], "TOOLS")["apps"]
        }
        assert INBOX_APP in tools

        item = await v0.wait_for(lambda: _first(app))
        assert item["kind"] == "notification"
        assert item["title"] == "Tennis noted"
        assert item["status"] == "delivered"
        # The feed lists the notice when the command is committed; the inbox reports its outcome
        # on its own follow loop, so wait for it here as the other outcome assertions do.
        outcomes = await v0.wait_for(lambda: _outcomes(app))
        assert outcomes == [{"status": "executed", "path": "auto"}]


async def _stream_record(app: FastAPI, app_id: str) -> object:
    record = await v0.state_of(app).get(LOCAL_SPACE, stream_key(app_id))
    return record is not None and record.value["state"] == "ok"


async def _first(app: FastAPI) -> dict[str, Any] | None:
    items = await _feed(app)
    return items[0] if items else None


@pytest.mark.anyio
async def test_an_answer_in_the_feed_is_the_questions_outcome(tmp_path: Path) -> None:
    agent = _agent(_ask)
    async with v0.v0_backend(tmp_path, agent) as app:
        await _saved(app)
        question = await v0.wait_for(lambda: _question(app))
        assert question["title"] == "Which Saturday?"
        assert question["options"] == ["Sat 24 Oct", "Sat 31 Oct"]

        response = await helpers.request(
            app,
            "POST",
            f"/_local/feed/{question['id']}/answer",
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=b'{"answer": "Sat 31 Oct", "option_index": 1}',
        )
        assert response.status == 202, response.body
        assert response.json()["status"] == "answered"  # the item as the answer leaves it
        answered = await v0.wait_for(lambda: _question(app, "answered"))
        assert answered["answer"] == {"answer": "Sat 31 Oct", "option_index": 1}
        # the answer woke the Commander, as any app's answer does
        await v0.wait_for(lambda: len(v0.requests_for(agent, DECIDE)) > 1)

        again = await helpers.request(
            app,
            "POST",
            f"/_local/feed/{question['id']}/answer",
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=b'{"answer": "Sat 24 Oct", "option_index": 0}',
        )
        assert again.status == 409


@pytest.mark.anyio
async def test_a_dismissed_question_is_dismissed(tmp_path: Path) -> None:
    agent = _agent(_ask)
    async with v0.v0_backend(tmp_path, agent) as app:
        await _saved(app)
        question = await v0.wait_for(lambda: _question(app))
        response = await helpers.request(
            app, "POST", f"/_local/feed/{question['id']}/dismiss", headers=helpers.AUTH
        )
        assert response.status == 202, response.body
        assert response.json()["status"] == "dismissed"
        await v0.wait_for(lambda: _question(app, "dismissed"))
        assert await _outcomes(app) == [{"status": "dismissed", "path": "asked"}]


class _HeldCommit:
    """Hold every state commit until released, so an outcome stays uncommitted for the test.

    The window's answer is reported on the doorbell at once, but the Core commits the outcome on
    its lane later: holding that commit keeps the records saying ``pending``, which is exactly the
    window the feed must paper over (#954).
    """

    def __init__(self, store: Any) -> None:
        self._real = store.commit
        self.release = asyncio.Event()

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        await self.release.wait()
        return await self._real(*args, **kwargs)


@pytest.mark.anyio
async def test_an_answer_in_its_window_shows_in_the_feed_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#954: the panel shows the answer when the window closes, not one commit and a tick later."""
    agent = _agent(_ask)
    async with v0.v0_backend(tmp_path, agent) as app:
        await _saved(app)
        question = await v0.wait_for(lambda: _question(app))
        held = _HeldCommit(app.state.views._state)
        monkeypatch.setattr(app.state.views._state, "commit", held)

        response = await helpers.request(
            app,
            "POST",
            f"/_local/feed/{question['id']}/answer",
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=b'{"answer": "Sat 31 Oct", "option_index": 1}',
        )
        assert response.status == 202, response.body
        # The Core has not committed the outcome; the feed shows the answer anyway.
        shown = next(i for i in await _feed(app) if i["id"] == question["id"])
        assert shown["status"] == "answered"
        assert shown["answer"] == {"answer": "Sat 31 Oct", "option_index": 1}

        held.release.set()
        await v0.wait_for(lambda: _committed(app, question["id"], "answered"))
        await _feed(app)  # the overlay forgets once the Core has caught up
        assert question["id"] not in app.state.inbox._closings


@pytest.mark.anyio
async def test_a_second_answer_while_the_core_catches_up_is_refused_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#960 F3: the feed shows the question closed, so a retry gets 409 without waiting."""
    agent = _agent(_ask)
    async with v0.v0_backend(tmp_path, agent) as app:
        await _saved(app)
        question = await v0.wait_for(lambda: _question(app))
        held = _HeldCommit(app.state.views._state)
        monkeypatch.setattr(app.state.views._state, "commit", held)
        path = f"/_local/feed/{question['id']}/answer"
        headers = {**helpers.AUTH, **helpers.JSON_HEADERS}
        body = b'{"answer": "Sat 31 Oct", "option_index": 1}'
        first = await helpers.request(app, "POST", path, headers=headers, body=body)
        assert first.status == 202, first.body

        started = time.monotonic()
        again = await helpers.request(app, "POST", path, headers=headers, body=body)
        assert again.status == 409
        assert time.monotonic() - started < 1.0
        # Still at once after the closing stopped being shown (#960 F5).
        monkeypatch.setattr(inbox_module, "CLOSING_SHOWN_SECONDS", 0.0)
        await _feed(app)
        assert question["id"] not in app.state.inbox._closings
        started = time.monotonic()
        late = await helpers.request(app, "POST", path, headers=headers, body=body)
        assert late.status == 409
        assert time.monotonic() - started < 1.0
        held.release.set()


@pytest.mark.anyio
async def test_a_closing_the_core_never_commits_is_shown_only_for_a_while(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#960 F1: an outcome the Core never commits stops reading as closed."""
    agent = _agent(_ask)
    async with v0.v0_backend(tmp_path, agent) as app:
        await _saved(app)
        question = await v0.wait_for(lambda: _question(app))
        held = _HeldCommit(app.state.views._state)
        monkeypatch.setattr(app.state.views._state, "commit", held)
        response = await helpers.request(
            app, "POST", f"/_local/feed/{question['id']}/dismiss", headers=helpers.AUTH
        )
        assert response.status == 202, response.body
        monkeypatch.setattr(inbox_module, "CLOSING_SHOWN_SECONDS", 0.0)

        shown = next(i for i in await _feed(app) if i["id"] == question["id"])
        assert shown["status"] == "pending"
        assert question["id"] not in app.state.inbox._closings
        held.release.set()


@pytest.mark.anyio
async def test_a_dismissal_in_the_window_shows_in_the_feed_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = _agent(_ask)
    async with v0.v0_backend(tmp_path, agent) as app:
        await _saved(app)
        question = await v0.wait_for(lambda: _question(app))
        held = _HeldCommit(app.state.views._state)
        monkeypatch.setattr(app.state.views._state, "commit", held)

        response = await helpers.request(
            app, "POST", f"/_local/feed/{question['id']}/dismiss", headers=helpers.AUTH
        )
        assert response.status == 202, response.body
        shown = next(i for i in await _feed(app) if i["id"] == question["id"])
        assert shown["status"] == "dismissed"

        held.release.set()
        await v0.wait_for(lambda: _committed(app, question["id"], "dismissed"))
        await _feed(app)
        assert question["id"] not in app.state.inbox._closings


@pytest.mark.anyio
async def test_the_feed_stream_carries_a_window_answer_without_waiting_twice(
    tmp_path: Path,
) -> None:
    """An open panel is woken when the answer is reported, not on its next two-second tick."""
    agent = _agent(_ask)
    async with v0.v0_backend(tmp_path, agent) as app:
        await _saved(app)
        question = await v0.wait_for(lambda: _question(app))
        status, _, body = await helpers.open_stream(
            app, "GET", "/_local/feed/events", headers=helpers.AUTH
        )
        assert status == 200
        try:
            assert (await anext(body)).startswith(b"data: ")
            started = time.monotonic()
            response = await helpers.request(
                app,
                "POST",
                f"/_local/feed/{question['id']}/answer",
                headers={**helpers.AUTH, **helpers.JSON_HEADERS},
                body=b'{"answer": "Sat 31 Oct", "option_index": 1}',
            )
            assert response.status == 202, response.body
            async with asyncio.timeout(1.0):
                while True:
                    chunk = (await anext(body)).decode()
                    if '"status": "answered"' in chunk and question["id"] in chunk:
                        break
            assert time.monotonic() - started < 1.0
        finally:
            await body.aclose()


@pytest.mark.anyio
async def test_a_question_left_open_expires(tmp_path: Path) -> None:
    agent = _agent(lambda: _ask((v0.utcnow() + timedelta(seconds=1)).isoformat()))
    async with v0.v0_backend(tmp_path, agent) as app:
        await _saved(app)
        await v0.wait_for(lambda: _question(app))
        await v0.wait_for(lambda: _question(app, "expired"), timeout=15.0)
        outcomes = await v0.wait_for(lambda: _outcomes(app))
        assert outcomes == [{"status": "expired", "path": "asked"}]


@pytest.mark.anyio
async def test_a_notice_is_not_answered_twice_after_a_restart(tmp_path: Path) -> None:
    agent = _agent(lambda: v0.notify([], target=INBOX_APP))
    async with v0.v0_backend(tmp_path, agent) as app:
        await _saved(app)
        await v0.wait_for(lambda: _first(app))
        assert await app.state.runtime.settle(10.0)
    async with v0.v0_backend(tmp_path, agent) as app:
        assert await app.state.runtime.settle(10.0)
        assert len(await _outcomes(app)) == 1


@pytest.mark.anyio
@pytest.mark.parametrize("built_in", [INBOX_APP, IMPORTER_APP])
async def test_the_built_in_app_ids_are_reserved(tmp_path: Path, built_in: str) -> None:
    """No linked app can claim ``inbox`` or ``files``: they are PPMA's own (Codex P1, F6)."""
    claimed = AppManifest(app=built_in, version="1.0.0", display_name="Claimed")
    async with v0.v0_backend(tmp_path, _agent(_ask)) as app:
        manifest = await helpers.request(
            app,
            "PUT",
            f"/v0/apps/{built_in}/manifest",
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=helpers.json_body(claimed),
        )
        assert manifest.status == 403, manifest.body
        token = await helpers.request(
            app,
            "POST",
            f"/v0/apps/{built_in}/token",
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=b"{}",
        )
        assert token.status == 403, token.body


@pytest.mark.anyio
async def test_a_token_an_earlier_inbox_app_held_is_revoked_on_start(tmp_path: Path) -> None:
    async with v0.v0_backend(tmp_path, _agent(_ask)) as app:
        issued = await app.state.core.issue_app_token(INBOX_APP, revoke_previous=False)
        assert await app.state.core.app_for_token(issued.token) == INBOX_APP
    async with v0.v0_backend(tmp_path, _agent(_ask)) as app:
        assert await app.state.core.app_for_token(issued.token) is None


@pytest.mark.anyio
@pytest.mark.parametrize(
    "body",
    [
        b'{"answer": "Sat 31 Oct", "option_index": 5}',
        b'{"answer": "Sat 24 Oct", "option_index": 1}',
    ],
)
async def test_an_answer_that_does_not_fit_the_question_is_refused(
    tmp_path: Path, body: bytes
) -> None:
    async with v0.v0_backend(tmp_path, _agent(_ask)) as app:
        await _saved(app)
        question = await v0.wait_for(lambda: _question(app))
        response = await helpers.request(
            app,
            "POST",
            f"/_local/feed/{question['id']}/answer",
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=body,
        )
        assert response.status == 422, response.body
        assert await _question(app) is not None  # still open
        assert await _outcomes(app) == []


@pytest.mark.anyio
async def test_free_text_is_refused_when_the_question_allows_none(tmp_path: Path) -> None:
    def closed() -> dict[str, Any]:
        command = _ask()
        command["args"]["allow_free_text"] = False
        return command

    async with v0.v0_backend(tmp_path, _agent(closed)) as app:
        await _saved(app)
        question = await v0.wait_for(lambda: _question(app))
        response = await helpers.request(
            app,
            "POST",
            f"/_local/feed/{question['id']}/answer",
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=b'{"answer": "Sunday instead"}',
        )
        assert response.status == 422, response.body


@pytest.mark.anyio
async def test_a_notice_whose_handling_fails_once_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transient failure does not consume the command: the stream retries it (Codex P2)."""
    monkeypatch.setattr(inbox_module, "RETRY_DELAYS", (0.01, 0.01))
    agent = _agent(lambda: v0.notify([], target=INBOX_APP, title="Tennis noted"))
    async with v0.v0_backend(tmp_path, agent) as app:
        views = app.state.views
        real = views.has_outcome
        failures = 0

        async def flaky(space: str, command_id: str) -> bool:
            nonlocal failures
            if failures == 0:
                failures += 1
                raise OSError("state store hiccup")
            return bool(await real(space, command_id))

        monkeypatch.setattr(views, "has_outcome", flaky)
        await _saved(app)
        await v0.wait_for(lambda: _outcomes(app))
        assert failures == 1
        assert await _outcomes(app) == [{"status": "executed", "path": "auto"}]


@pytest.mark.anyio
async def test_a_question_to_another_app_is_asked_in_the_inbox(tmp_path: Path) -> None:
    """#738: three asks to `code` (`came_in`) came back rejected and the user never saw them.
    In the owner's space every `ui.ask` is issued to `inbox`, the one place that can take its
    answer, and so it is in the feed."""
    agent = _agent(lambda: _ask() | {"target": "notes"})
    async with v0.v0_backend(tmp_path, agent) as app:
        await _saved(app)
        question = await v0.wait_for(lambda: _question(app))
        assert question["title"] == "Which Saturday?"
        assert question["app"] == INBOX_APP
        issued = [m for m in await v0.ledger_messages(app, space=LOCAL_SPACE) if m.type == UI_ASK]
        assert [m.target for m in issued] == [INBOX_APP]


@pytest.mark.anyio
async def test_a_plan_step_question_is_asked_in_the_inbox_too(tmp_path: Path) -> None:
    """#738 review: a ``ui.ask`` installed as a plan step is routed like one issued now."""
    due = datetime.now(UTC) + timedelta(hours=1)
    step = {
        "step_id": "s1",
        "kind": "effect",
        "at": due.isoformat(),
        "command": {"target": "notes", "type": UI_ASK, "args": {"question": "Still on?"}},
    }
    plan = {"op": "install", "plan_id": "p1", "about": [], "ends": None, "steps": [step]}
    calls = 0

    def answer(request: AskRequest) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return v0.decide(plans=[plan]) if calls == 1 else v0.SILENT_DECIDE

    agent = FakeAgent({"ingest.extract": v0.extract_title, DECIDE: answer}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await _saved(app)

        async def installed() -> dict[str, Any] | None:
            plans = await v0.records(app, "surface/plans/", LOCAL_SPACE)
            return plans.get("surface/plans/p1")

        stored = await v0.wait_for(installed)
        assert [s["command"]["target"] for s in stored["steps"]] == [INBOX_APP]


@pytest.mark.anyio
async def test_a_request_answered_by_a_question_in_the_inbox_gets_no_second_notice(
    tmp_path: Path,
) -> None:
    """#738 review: the question meant for the requesting app went to the inbox; rule 2 still
    counts the request as answered, so no "received" notice is added to the app."""
    agent = _agent(lambda: _ask() | {"target": "notes"})
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, NOTES)
        request = v0.event(
            "user.request", payload={"text": "which Saturday for tennis?"}, space=LOCAL_SPACE
        )
        await v0.post(app, request, space=LOCAL_SPACE)
        await v0.wait_for(lambda: _question(app))
        assert await app.state.runtime.settle(10.0)
        issued = [
            (m.target, m.type)
            for m in await v0.ledger_messages(app, space=LOCAL_SPACE)
            if m.kind.value == "command"
        ]
        assert issued == [(INBOX_APP, UI_ASK)]
