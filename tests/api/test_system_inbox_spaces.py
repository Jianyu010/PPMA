"""The inbox is a tool only in the space it reads (#646).

The inbox follows one stream, the owner's space ``me``; its manifest is global, so without a
check the Commander sees it in TOOLS in every space. In any other space (the system tests'
``s1``) it is not offered there, and a ``ui.*`` the model sends it anyway is unmet with a
reason naming the space — never a command nobody follows, waiting unseen for its expiry. In
``me`` the notice still issues and shows in the feed.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.api.local import LOCAL_SPACE
from ppma.core.records import INBOX_APP
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.flow import Sensitivity
from ppma_contracts.manifest import AppManifest, EventTypeDecl
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.api.system_helpers import SPACE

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
"""General information needs no clearance (rule 13), so only the space the inbox reads decides
whether its commands can issue here."""


def _agent(command: Callable[[], dict[str, Any]]) -> FakeAgent:
    """Decide ``command`` once, then stay silent (an answer wakes the Commander again)."""
    calls = 0

    def answer(request: AskRequest) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return v0.decide([command()]) if calls == 1 else v0.SILENT_DECIDE

    return FakeAgent({DECIDE: answer}, clock=v0.utcnow)


async def _wake(app: FastAPI, agent: FakeAgent, *, space: str) -> None:
    """Register ``notes`` and post one of its events in ``space``; the decide has run."""
    await v0.register(app, NOTES)
    await v0.post(
        app,
        v0.event("notes.page_saved", payload={"title": "Tennis with Sam"}, space=space),
        space=space,
    )
    await v0.wait_for(lambda: v0.requests_for(agent, DECIDE))


def _tools(agent: FakeAgent) -> set[str]:
    """The app ids of the first decide's ``TOOLS`` block."""
    block = v0.block(v0.requests_for(agent, DECIDE)[0], "TOOLS")
    return {app["app"] for app in block["apps"]}


async def _unmet_notes(app: FastAPI, ref: str, *, space: str) -> list[str]:
    """The unmet reasons of ``ref`` in the committed decisions of ``space``."""
    return [
        str(item.get("note", ""))
        for record in (await v0.records(app, "decisions/", space)).values()
        for item in record.get("basis", [])
        if item.get("kind") == "unmet" and item.get("ref") == ref
    ]


async def _feed(app: FastAPI) -> list[dict[str, Any]]:
    response = await helpers.request(app, "GET", "/_local/feed", headers=helpers.AUTH)
    assert response.status == 200, response.body
    return list(response.json())


@pytest.mark.anyio
async def test_in_another_space_the_inbox_is_no_tool_and_a_command_to_it_is_unmet(
    tmp_path: Path,
) -> None:
    agent = _agent(lambda: v0.notify([], target=INBOX_APP, title="Season starts soon"))
    async with v0.v0_backend(tmp_path, agent) as app:
        await _wake(app, agent, space=SPACE)

        # TOOLS offers the apps of this space; the inbox follows no stream here.
        apps = _tools(agent)
        assert "notes" in apps
        assert INBOX_APP not in apps

        # The notice is unmet with a reason naming the space the inbox reads and this one.
        notes = await v0.wait_for(lambda: _unmet_notes(app, f"{INBOX_APP}.ui.notify", space=SPACE))
        assert len(notes) == 1
        assert "reads only space `me`" in notes[0]
        assert f"`{SPACE}`" in notes[0]

        # Nothing was issued to it: no command waits unseen for its expiry.
        commands = [m for m in await v0.ledger_messages(app) if m.kind.value == "command"]
        assert not [m for m in commands if m.target == INBOX_APP]


@pytest.mark.anyio
async def test_in_me_the_inbox_is_a_tool_and_the_notice_shows_in_the_feed(
    tmp_path: Path,
) -> None:
    agent = _agent(lambda: v0.notify([], target=INBOX_APP, title="Season starts soon"))
    async with v0.v0_backend(tmp_path, agent) as app:
        await _wake(app, agent, space=LOCAL_SPACE)

        assert INBOX_APP in _tools(agent)

        async def shown() -> dict[str, Any] | None:
            items = await _feed(app)
            return next(
                (
                    item
                    for item in items
                    if item["kind"] == "notification" and item["title"] == "Season starts soon"
                ),
                None,
            )

        item = await v0.wait_for(shown)
        assert item["status"] == "delivered"


@pytest.mark.anyio
async def test_the_rule_2_acknowledgement_to_the_inbox_in_another_space_is_unmet(
    tmp_path: Path,
) -> None:
    """A request the model leaves unanswered still gets the Core's acknowledgement (rule 2);
    in a space the inbox does not read, that acknowledgement is unmet rather than a command
    nobody follows (#646)."""
    agent = FakeAgent({DECIDE: v0.SILENT_DECIDE}, clock=v0.utcnow)
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, NOTES)
        await v0.post(
            app,
            v0.event("user.request", payload={"text": "remind me"}, app=INBOX_APP),
        )
        await v0.wait_for(lambda: v0.requests_for(agent, DECIDE))

        notes = await v0.wait_for(lambda: _unmet_notes(app, f"{INBOX_APP}.ui.notify", space=SPACE))
        assert len(notes) == 1
        assert "reads only space `me`" in notes[0]
        commands = [m for m in await v0.ledger_messages(app) if m.kind.value == "command"]
        assert not [m for m in commands if m.target == INBOX_APP]
