"""#559: the list of recent engine refusals survives a restart.

On the default path (SQLite, a temporary data dir) an uncleared engine refuses an ingestion ask;
the refusal is committed with its details and served from state, not only from the in-memory
tally. Rebuilding the app on the same data dir still shows it, and once the engine is cleared the
entry reads as cleared (``blocked: false``).
"""

import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.bootstrap import build
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma_contracts.manifest import AppManifest, EventTypeDecl
from tests.api import helpers
from tests.api import system_helpers as v0

SPACE = v0.SPACE
MEAL = "diet.meal_logged"
ALL = ("health", "financial", "personal")


def _manifest() -> AppManifest:
    return AppManifest(
        app="diet",
        version="1.0.0",
        display_name="Diet",
        emits=(
            EventTypeDecl(
                type=MEAL, description="A meal.", payload_schema={}, sensitivity="health"
            ),
        ),
    )


@asynccontextmanager
async def _serving(data: Path, *, clear: Sequence[str]) -> AsyncIterator[FastAPI]:
    """The default path with a handed-in fake engine pinned to ``clear`` (cloud: nothing else)."""
    app = build(
        "default",
        data_dir=data,
        agent_instance=FakeAgent(clock=v0.utcnow),
        agent_trust="cloud",
        agent_clear=clear,
    )
    async with app.router.lifespan_context(app):
        yield app


async def _status(app: FastAPI) -> dict[str, Any]:
    response = await helpers.request(app, "GET", f"/_local/status?space={SPACE}", headers=v0.AUTH)
    assert response.status == 200, response.body
    data: dict[str, Any] = json.loads(response.body)
    return data


async def _recent(app: FastAPI) -> list[dict[str, Any]]:
    status = await _status(app)
    recent: list[dict[str, Any]] = status["flow"]["refused"]["recent"]
    return recent


@pytest.mark.anyio
async def test_a_refusal_survives_restart_and_reads_cleared_after_clearance(tmp_path: Path) -> None:
    data = tmp_path / "data"
    async with _serving(data, clear=()) as app:
        await v0.register(app, _manifest())
        await v0.post(app, v0.event(MEAL, app="diet", payload={"kcal": 1400}))

        async def refused() -> list[dict[str, Any]]:
            return await _recent(app)

        recent = await v0.wait_for(refused)
        entry = recent[-1]
        assert entry["engine"] == "fake"
        assert entry["level"] == "cloud"
        assert entry["missing"] == ["health"]
        assert entry["task"] == "ingest.gate"
        assert entry["trigger"], "the concerned event is named"
        assert entry["blocked"] is True

    async with _serving(data, clear=ALL) as app:
        recent = await _recent(app)
        assert recent, "the refusal is durable across a restart"
        entry = recent[-1]
        assert entry["engine"] == "fake"
        assert entry["missing"] == ["health"]
        assert entry["blocked"] is False
