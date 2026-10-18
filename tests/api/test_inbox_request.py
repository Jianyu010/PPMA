"""The owner asks PPMA from its own app: the request box posts a ``user.request`` (#653).

``POST /_local/requests`` is owner-only and loopback-only, like the feed's routes. The built-in
``inbox`` app posts the text as a ``user.request`` in space ``me`` through the doorbell, so the
Commander wakes with ``came_in: inbox`` and its replies land in the feed. The feed shows the
request itself at once, as a ``request`` item (#695): no model call, no decision, no Why?.
"""

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.api.local import LOCAL_SPACE
from ppma.bootstrap import build
from ppma.core.records import INBOX_APP
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from ppma_contracts.standard import USER_REQUEST
from tests.api import helpers
from tests.api import system_helpers as v0

DECIDE = "command.decide"
OWNER = "o" * 40


def _silent() -> FakeAgent:
    return FakeAgent(
        {"ingest.extract": v0.extract_title, DECIDE: v0.SILENT_DECIDE}, clock=v0.utcnow
    )


class Held(FakeAgent):
    """Answers like ``_silent`` once ``go`` is set; until then every ask waits."""

    def __init__(self) -> None:
        super().__init__(
            {"ingest.extract": v0.extract_title, DECIDE: v0.SILENT_DECIDE}, clock=v0.utcnow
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

        # The model stays silent and its review is the result (rule 2 for the inbox): never a
        # second "Request received", the request item already said that.
        async def answered() -> list[dict[str, Any]]:
            return [i for i in await _feed(app) if i["kind"] == "notification"]

        (result,) = await v0.wait_for(answered)
        assert result["title"] != "Request received"
        assert result["body"] == v0.SILENT_DECIDE["review"]
        assert isinstance(result["decision_id"], str)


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
            {"ingest.extract": v0.extract_title, DECIDE: v0.SILENT_DECIDE}, clock=v0.utcnow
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
    """#688: the space's ingest lock let waiters in by arrival, so a request waited for every
    background intake queued before it, each one or more model calls."""
    agent = GateHeld()
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest("notes"))
        first, second = (
            v0.event("notes.page_saved", payload={"title": t}, space=LOCAL_SPACE)
            for t in ("A", "B")
        )
        await v0.post(app, first, second, space=LOCAL_SPACE)
        await v0.wait_for(lambda: agent.order)  # the first holds the lock, the second waits
        await asyncio.sleep(0.2)
        assert (await _ask(app, b'{"text": "Plan my week"}')).status == 202
        await asyncio.sleep(0.2)
        agent.go.set()

        def asked(kind: str) -> list[int]:
            return [i for i, (_, k) in enumerate(agent.order) if k == kind]

        await v0.wait_for(lambda: len(asked("notes.page_saved")) >= 4)
        await v0.wait_for(lambda: asked(USER_REQUEST))
        background = [i for i, (t, k) in enumerate(agent.order) if t == "ingest.gate"]
        assert len(background) == 2
        assert asked(USER_REQUEST)[0] < background[1]
