"""System tests for ``--core v0`` through the real HTTP API on a scripted ``FakeAgent``.

The flows the spec verifies by function (§17): an event becomes an entry on the right surface
and ``about_me`` announces it; the Commander issues a command that reaches ``/stream`` and whose
answer comes back; ``explain`` reads well; an unknown tool is recorded, never dropped with the
others. The agent answers by task from the plan's prompts, never from a scenario script.
"""

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap import build
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.fake import block_value as _block
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.envelope import Message
from ppma_contracts.explain import Explanation
from ppma_contracts.ingest import MessageBatch
from ppma_contracts.manifest import AppManifest, ToolDecl
from ppma_contracts.memory import MemoryView
from ppma_contracts.standard import PPMA_MEMORY_UPDATED, UI_NOTIFY
from tests.api import helpers

AUTH = helpers.AUTH
JSON = helpers.JSON_HEADERS
SPACE = "s1"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def external_ids(request: AskRequest) -> list[str]:
    """The entry ids on the request's ``SURFACE_EXTERNAL`` block."""
    value = _block(request, "SURFACE_EXTERNAL")
    if isinstance(value, list):
        return [str(item.get("id")) for item in value if isinstance(item, dict)]
    content = next((b.content for b in request.context if b.label == "SURFACE_EXTERNAL"), "")
    ids: list[str] = []
    for line in content.splitlines():
        line = line.strip().rstrip(",")
        if line.startswith("{"):
            ids.append(str(json.loads(line).get("id")))
    return ids


def notify_script(
    commands: Callable[[AskRequest], list[dict[str, Any]]],
) -> dict[str, Any]:
    """A Commander answer that issues ``commands`` for the entries in view."""

    def decide(request: AskRequest) -> dict[str, Any]:
        return {
            "review": "The user logged something worth a nudge.",
            "commands": commands(request),
            "dispatch": None,
            "plans": [],
            "unmet": [],
            "silence": None,
        }

    return {"command.decide": decide}


@asynccontextmanager
async def v0_backend(tmp_path: Path, agent: FakeAgent) -> AsyncIterator[Any]:
    """Build the fake-profile app on ``--core v0`` with ``agent`` and run its lifespan."""
    app = build("fake", sandbox_root=tmp_path, core="v0", agent_instance=agent)
    async with app.router.lifespan_context(app):
        yield app


def _manifest(app: str = "notes") -> AppManifest:
    return AppManifest(
        app=app,
        version="1.0.0",
        display_name=app.title(),
        tools=(
            ToolDecl(
                name=f"{app}.add_block",
                description="Add a block",
                input_schema={"type": "object"},
                effect="create",
                reversible=True,
            ),
        ),
    )


async def _register(app: Any, manifest: AppManifest) -> None:
    response = await helpers.request(
        app,
        "PUT",
        f"/v0/apps/{manifest.app}/manifest",
        headers={**AUTH, **JSON},
        body=helpers.json_body(manifest),
    )
    assert response.status == 200, response.body


async def _post(app: Any, message: Message) -> None:
    response = await helpers.request(
        app,
        "POST",
        f"/v0/spaces/{SPACE}/messages",
        headers={**AUTH, **JSON},
        body=helpers.json_body(MessageBatch(messages=[message])),
    )
    assert response.status == 202, response.body


async def _stream_until(app: Any, predicate: Callable[[Message], bool]) -> list[Message]:
    _, _, events = await helpers.read_sse(
        app,
        "GET",
        f"/v0/spaces/{SPACE}/stream?app=notes",
        headers=AUTH,
        predicate=lambda sse: (
            sse.event in ("command", "event") and predicate(Message.model_validate_json(sse.data))
        ),
        timeout=10.0,
    )
    return [Message.model_validate_json(sse.data) for sse in events if sse.data]


@pytest.mark.anyio
async def test_an_event_becomes_an_entry_and_a_command(tmp_path: Path) -> None:
    def commands(request: AskRequest) -> list[dict[str, Any]]:
        ids = external_ids(request)
        return [
            {
                "target": "notes",
                "type": UI_NOTIFY,
                "args": {"title": "Noted", "body": "Your page is on record."},
                "about": ids[:1],
                "confidence": 0.9,
                "reason": "acknowledge the page",
                "expires_at": None,
            },
            {
                "target": "notes",
                "type": "notes.no_such_tool",
                "args": {},
                "about": ids[:1],
                "confidence": 0.9,
                "reason": "a tool the app does not have",
                "expires_at": None,
            },
        ]

    agent = FakeAgent(notify_script(commands), clock=_utcnow)
    async with v0_backend(tmp_path, agent) as app:
        await _register(app, _manifest())
        await _post(app, helpers.event(SPACE, "notes.page_saved", payload={"title": "Plan"}))

        seen = await _stream_until(app, lambda m: m.type == UI_NOTIFY)
        command = seen[-1]
        assert command.target == "notes"
        assert command.confidence is not None
        assert command.decision_id is not None
        assert any(m.type == PPMA_MEMORY_UPDATED for m in seen)

        # about_me renders the external surface
        view = await helpers.request(
            app, "GET", f"/v0/spaces/{SPACE}/memory/views/about_me", headers=AUTH
        )
        assert view.status == 200, view.body
        about_me = MemoryView.model_validate_json(view.body)
        assert about_me.statements, "the event should have produced an external entry"
        assert all(s.origin.value == "inferred" for s in about_me.statements)

        # explain: readable, cites the entry and the unmet capability
        explained = await helpers.request(
            app,
            "GET",
            f"/v0/spaces/{SPACE}/decisions/{command.decision_id}/explain",
            headers=AUTH,
        )
        assert explained.status == 200, explained.body
        explanation = Explanation.model_validate_json(explained.body)
        kinds = {item.kind for item in explanation.basis}
        assert "memory" in kinds
        assert "unmet" in kinds, explanation.basis
        assert "cost" in kinds
        assert explanation.summary, explanation
        assert "no_such_tool" not in (explanation.summary or "")

        # the answer settles the open work and wakes the Commander again (one more decide ask)
        decides_before = sum(1 for r in agent.requests if r.task == "command.decide")
        await _post(
            app,
            helpers.event(
                SPACE,
                "command.outcome",
                payload={"status": "executed", "path": "auto"},
                causation_id=command.id,
            ),
        )
        await _stream_until(app, lambda m: m.type == UI_NOTIFY and m.id != command.id)
        assert sum(1 for r in agent.requests if r.task == "command.decide") > decides_before
        tasks = [r.task for r in agent.requests]
        assert tasks[:3] == ["ingest.gate", "ingest.extract", "ingest.jurisdiction"]


@pytest.mark.anyio
async def test_user_request_is_answered_even_when_the_model_is_silent(tmp_path: Path) -> None:
    silent = {
        "command.decide": {
            "review": "nothing to do",
            "commands": [],
            "dispatch": None,
            "plans": [],
            "unmet": [],
            "silence": "nothing worth doing",
        },
        "ingest.jurisdiction": {"apply": [], "deviations": []},
    }
    agent = FakeAgent(silent, clock=_utcnow)
    async with v0_backend(tmp_path, agent) as app:
        await _register(app, _manifest())
        await _post(app, helpers.event(SPACE, "user.request", payload={"text": "remind me"}))
        seen = await _stream_until(app, lambda m: m.type == UI_NOTIFY)
        assert seen[-1].target == "notes"
        assert not any(r.task == "ingest.gate" for r in agent.requests)
        view = await helpers.request(
            app, "GET", f"/v0/spaces/{SPACE}/memory/views/about_me", headers=AUTH
        )
        about_me = MemoryView.model_validate_json(view.body)
        assert any("remind me" in s.text for s in about_me.statements)
        assert any(s.origin.value == "user" for s in about_me.statements)
