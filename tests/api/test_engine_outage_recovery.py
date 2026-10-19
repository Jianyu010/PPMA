"""A new PPMA process recovers observations accepted without a configured engine (#679)."""

import json
from pathlib import Path

import pytest

from ppma.bootstrap import build
from ppma.bootstrap.engine_runtime import EngineManager
from ppma_contracts.ingest import MessageBatch
from tests.api import helpers, system_helpers
from tests.hyper_agent.test_engine_runtime import MemorySecrets
from tests.runtime import helpers as runtime_helpers


@pytest.mark.anyio
async def test_sqlite_observation_survives_disconnected_shutdown_and_new_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = runtime_helpers.fake_agent()
    monkeypatch.setattr(
        EngineManager, "_build", lambda self, value, secret: agent if value["kind"] else None
    )
    settings = tmp_path / "config" / "engines.json"
    data = tmp_path / "data"
    app = build(
        "default",
        agent="configured",
        data_dir=data,
        engine_settings_path=settings,
        engine_secrets=MemorySecrets(),
        agent_clear=("health", "financial", "personal"),
    )
    message = runtime_helpers.event("me", "notes.created", payload={"text": "offline observation"})
    async with app.router.lifespan_context(app):
        response = await helpers.request(
            app,
            "POST",
            "/v0/spaces/me/messages",
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=MessageBatch(messages=[message]).model_dump_json().encode(),
        )
        assert response.status == 202
        assert not agent.requests
        assert not await system_helpers.records(app, "decisions/", space="me")

    # Rebuild the entire object graph from the same SQLite data, not just lane memory.
    app = build(
        "default",
        agent="configured",
        data_dir=data,
        engine_settings_path=settings,
        engine_secrets=MemorySecrets(),
        agent_clear=("health", "financial", "personal"),
    )
    token = settings.with_name("setup-token").read_text().strip()
    async with app.router.lifespan_context(app):
        response = await helpers.request(
            app,
            "PUT",
            "/_local/engines/main",
            headers={"host": "127.0.0.1", "X-PPMA-Setup-Token": token, **helpers.JSON_HEADERS},
            body=json.dumps(
                {"kind": "openai", "base_url": "https://example.test/v1", "model": "fake"}
            ).encode(),
        )
        assert response.status == 200

        async def processed() -> bool:
            return bool(await system_helpers.records(app, "surface/entries/", space="me"))

        await system_helpers.wait_for(processed, timeout=5)
        entries = await system_helpers.records(app, "surface/entries/", space="me")
        assert any(record["claim"]["text"] == "offline observation" for record in entries.values())
