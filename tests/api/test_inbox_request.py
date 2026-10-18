"""The owner asks PPMA from its own app: the request box posts a ``user.request`` (#653).

``POST /_local/requests`` is owner-only and loopback-only, like the feed's routes. The built-in
``inbox`` app posts the text as a ``user.request`` in space ``me`` through the doorbell, so the
Commander wakes with ``came_in: inbox`` and its acknowledgement lands in the feed.
"""

from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.api.local import LOCAL_SPACE
from ppma.bootstrap import build
from ppma.core.records import INBOX_APP
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma_contracts.standard import USER_REQUEST
from tests.api import helpers
from tests.api import system_helpers as v0

DECIDE = "command.decide"
OWNER = "o" * 40


def _silent() -> FakeAgent:
    return FakeAgent(
        {"ingest.extract": v0.extract_title, DECIDE: v0.SILENT_DECIDE}, clock=v0.utcnow
    )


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

        # the model stays silent: rule 2's acknowledgement goes to the app it came in, the feed
        async def acknowledged() -> list[dict[str, Any]]:
            feed = await helpers.request(app, "GET", "/_local/feed", headers=helpers.AUTH)
            return [i for i in feed.json() if i["kind"] == "notification"]

        assert await v0.wait_for(acknowledged)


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
