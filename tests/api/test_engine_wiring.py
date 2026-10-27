"""GUI settings reach the real Core, with no process restart or live provider in CI."""

import json
from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap import build
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.adapters.agents.call_policy import CallPolicyAgent
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports.trust import TrustLevel
from tests.api import helpers, system_helpers
from tests.api.test_imports import _jobs, _one_record_per_event, _upload
from tests.hyper_agent.test_engine_runtime import MemorySecrets


@pytest.mark.anyio
async def test_gui_saved_engine_is_used_by_core_and_imports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = FakeAgent(
        {
            "ingest.batch_extract": _one_record_per_event,
            "command.decide": system_helpers.SILENT_DECIDE,
        }
    )
    monkeypatch.setattr(EngineManager, "_build", lambda self, value, secret: agent)
    settings = tmp_path / "config" / "engines.json"
    app = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "data",
        engine_settings_path=settings,
        engine_secrets=MemorySecrets(),
        # A configured engine is cloud (ADR-0033); this file is synthetic, so it may see it all.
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
                {
                    "kind": "openai",
                    "base_url": "https://models.example/v1",
                    "model": "stub",
                    "api_key": "offline-test-key",
                }
            ).encode(),
        )
        assert response.status == 200
        assert b"offline-test-key" not in response.body
        assert "offline-test-key" not in settings.read_text()
        accepted = await _upload(app, [("note.txt", "text/plain", b"Synthetic wiring check")])
        assert accepted.status == 202

        async def done() -> bool:
            return any(job["status"] == "done" for job in await _jobs(app))

        await system_helpers.wait_for(done, timeout=10)
        assert system_helpers.requests_for(agent, "ingest.batch_extract")
        assert await system_helpers.records(app, "surface/entries/", space="me")
        observed = await helpers.request(app, "GET", "/_local/status", headers=helpers.AUTH)
        assert observed.status == 200


@pytest.mark.anyio
async def test_settings_and_owner_auth_share_one_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PPMA_OWNER_TOKEN", raising=False)
    settings = tmp_path / "engines.json"
    app = build(
        "default",
        agent="configured",
        auth="strict",
        data_dir=tmp_path / "data",
        engine_settings_path=settings,
        engine_secrets=MemorySecrets(),
    )
    token = settings.with_name("setup-token").read_text().strip()
    async with app.router.lifespan_context(app):
        for route in ("/_local/engines", "/_local/status"):
            response = await helpers.request(
                app,
                "GET",
                route,
                headers={
                    "host": "127.0.0.1",
                    "X-PPMA-Setup-Token": token,
                    "Authorization": f"Bearer {token}",
                },
            )
            assert response.status == 200


def test_configured_runtime_preserves_the_original_gui(tmp_path: Path) -> None:
    """The engine API is additive: the original feed/settings/apps/import shell stays served."""
    from fastapi.testclient import TestClient

    from ppma.api.gui import ASSETS

    app = build(
        "default",
        agent="configured",
        auth="strict",
        data_dir=tmp_path / "data",
        engine_settings_path=tmp_path / "engines.json",
        engine_secrets=MemorySecrets(),
    )
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 12345)) as client:
        root = client.get("/", follow_redirects=False)
        assert root.status_code == 307
        assert root.headers["location"] == "/app/"
        index = client.get("/app/")
        assert index.status_code == 200
        assert "<title>PPMA</title>" in index.text
        for asset in (
            "styles.css",
            "icon.svg",
            "js/main.js",
            "js/feed.js",
            "js/model.js",
            "js/apps.js",
            "js/imports.js",
            "js/privacy.js",
            "js/client.js",
        ):
            served = client.get(f"/app/{asset}")
            assert served.status_code == 200, asset
            assert served.content == (ASSETS / asset).read_bytes(), asset
        main = client.get("/app/js/main.js").text
        for existing_view in (
            "Configure your model",
            "Configure app",
            "Privacy",
            "Import",
            "renderFeed(feedRoot",
        ):
            assert existing_view in main
        # Both interfaces coexist on the same server; the GUI isn't supplanted
        # by a separate settings server or a rebuilt frontend.
        token = (tmp_path / "setup-token").read_text(encoding="ascii").strip()
        engines = client.get("/_local/engines", headers={"X-PPMA-Setup-Token": token})
        assert engines.status_code == 200
        assert {view["slot"] for view in engines.json()} == {"main", "system1"}
        for route in ("/_local/apps", "/_local/apps/available"):
            apps = client.get(route, headers={"Authorization": f"Bearer {token}"})
            assert apps.status_code == 200, route
            assert isinstance(apps.json(), list)


def test_an_engine_configured_in_the_app_is_cloud_until_the_owner_clears_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-0033: the app may configure any vendor, so its engine sees only ``general``; the
    check is per slot (#433), so nothing wraps the whole runtime agent in one trust."""
    monkeypatch.setattr(EngineManager, "_build", lambda self, value, secret: FakeAgent())
    settings = tmp_path / "config" / "engines.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"version": 1, "slots": {"main": {"kind": "claude-code"}}}))
    app = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "data",
        engine_settings_path=settings,
        engine_secrets=MemorySecrets(),
    )
    agent: Any = app.state.core._events._asks._agent
    while hasattr(agent, "_inner"):
        assert not isinstance(agent, ClearedAgent), "no install-wide trust around the runtime"
        agent = agent._inner
    selected = agent.selected("main")
    assert isinstance(selected, ClearedAgent)
    assert (selected.trust.level, selected.trust.cleared) == (TrustLevel.CLOUD, frozenset())


def test_agent_trust_flags_are_the_default_of_an_unpinned_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(EngineManager, "_build", lambda self, value, secret: FakeAgent())
    settings = tmp_path / "config" / "engines.json"
    settings.parent.mkdir()
    settings.write_text(
        json.dumps(
            {
                "version": 1,
                "slots": {
                    "main": {"kind": "claude-code"},
                    "system1": {
                        "kind": "openai",
                        "base_url": "https://s1.example/v1",
                        "model": "s1",
                        "trust": "cloud",
                        "cleared": [],
                    },
                },
            }
        )
    )
    app = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "data",
        engine_settings_path=settings,
        engine_secrets=MemorySecrets(),
        agent_trust="approved-cloud",
        agent_clear=("health",),
    )
    runtime = _runtime_agent(app)
    main, system1 = runtime.selected("main"), runtime.selected("system1")
    assert isinstance(main, ClearedAgent)
    assert isinstance(system1, ClearedAgent)
    assert (main.trust.level, main.trust.cleared) == (
        TrustLevel.APPROVED_CLOUD,
        frozenset({"health"}),
    )
    assert (system1.trust.level, system1.trust.cleared) == (TrustLevel.CLOUD, frozenset())


def _runtime_agent(app: Any) -> Any:
    agent: Any = app.state.core._events._asks._agent
    while hasattr(agent, "_inner"):
        agent = agent._inner
    return agent


def test_configured_engines_retry_inside_the_runtime_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#852: the call policy runs per slot, so a retried 429 never marks the slot failing."""
    monkeypatch.setattr(EngineManager, "_build", lambda self, value, secret: FakeAgent())
    settings = tmp_path / "config" / "engines.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"version": 1, "slots": {"main": {"kind": "claude-code"}}}))
    app = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "data",
        engine_settings_path=settings,
        engine_secrets=MemorySecrets(),
    )
    agent: Any = app.state.core._events._asks._agent
    while hasattr(agent, "_inner"):
        assert not isinstance(agent, CallPolicyAgent), "no retry around the outage translation"
        agent = agent._inner
    assert isinstance(agent._wrap(agent.selected("main")), CallPolicyAgent)
    tester = agent.retrying(agent.selected("main"))
    assert isinstance(tester, CallPolicyAgent)
    assert tester._policy.max_attempts == 2, "Test connection answers within seconds"


@pytest.mark.anyio
async def test_the_fallback_rate_is_unknown_until_a_system1_engine_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#161 F1: no System-1 slot means no fallback route; the rate is null, never zero."""
    engine = FakeAgent({})
    monkeypatch.setattr(EngineManager, "_build", lambda self, value, secret: engine)
    settings = tmp_path / "config" / "engines.json"
    app = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "data",
        engine_settings_path=settings,
        engine_secrets=MemorySecrets(),
        # A configured engine is cloud (ADR-0033); this file is synthetic, so it may see it all.
        agent_clear=("health", "financial", "personal"),
    )
    token = settings.with_name("setup-token").read_text().strip()

    async def connect(slot: str) -> None:
        response = await helpers.request(
            app,
            "PUT",
            f"/_local/engines/{slot}",
            headers={"host": "127.0.0.1", "X-PPMA-Setup-Token": token, **helpers.JSON_HEADERS},
            body=json.dumps(
                {
                    "kind": "openai",
                    "base_url": "https://models.example/v1",
                    "model": "stub",
                    "api_key": "offline-test-key",
                }
            ).encode(),
        )
        assert response.status == 200, response.body

    async def fallbacks() -> Any:
        response = await helpers.request(app, "GET", "/_local/status", headers=helpers.AUTH)
        assert response.status == 200, response.body
        return response.json()["inference"]["classes"]["system1"]["fallbacks"]

    async with app.router.lifespan_context(app):
        assert await fallbacks() is None  # no engine at all: no route, no measurement
        await connect("main")
        assert await fallbacks() is None  # a main engine alone cannot fall back
        await connect("system1")
        assert await fallbacks() == 0  # a route now exists, and it has not been used
