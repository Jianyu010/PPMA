"""#433: each configured engine slot has its own trust, pinned by the owner in the app (ADR-0033).

Offline: the manager builds ``ReplyAgent`` stand-ins, never a provider.
"""

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ppma.api.engine_settings import router_for
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports.ask import AskBudget, AskRequest, OptionsShape, TextShape
from ppma.hyper_agent.ports.errors import NotClearedError
from ppma.hyper_agent.ports.settings import EngineUpdate, TrustUpdate
from ppma.hyper_agent.ports.trust import EngineTrust, TrustLevel
from tests.hyper_agent.test_engine_runtime import MemorySecrets, ReplyAgent

LOCAL_URL = EngineUpdate(kind="openai", base_url="http://127.0.0.1:11434/v1", model="llama")


def _manager(path: Path, monkeypatch: pytest.MonkeyPatch, **kwargs: object) -> EngineManager:
    monkeypatch.setattr(
        EngineManager,
        "_build",
        lambda self, value, secret: (
            ReplyAgent(value.get("model") or value["kind"]) if value["kind"] else None
        ),
    )
    return EngineManager(path=path, secrets=MemorySecrets(), **kwargs)  # type: ignore[arg-type]


def _health() -> AskRequest:
    return AskRequest(
        task="test",
        instructions="test",
        question="test",
        shape=TextShape(),
        budget=AskBudget(max_seconds=1),
        sensitivity=frozenset({"health"}),
    )


def test_an_engine_on_this_machines_address_is_still_cloud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-0033 decision 6: local is never inferred from an address (a tunnel listens there too)."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    view = manager.update("main", LOCAL_URL)
    assert (view.trust, view.cleared, view.trust_source) == ("cloud", [], "default")
    assert isinstance(manager.agent.selected("main"), ClearedAgent)
    with pytest.raises(NotClearedError, match="not cleared for health"):
        asyncio.run(manager.agent.ask(_health()))


def test_the_owner_pins_a_slot_and_the_next_ask_uses_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "engines.json"
    manager = _manager(path, monkeypatch)
    manager.update("main", LOCAL_URL)
    engine = manager.agent.selected("main")
    view = manager.set_trust("main", TrustUpdate(trust="local"))
    assert (view.trust, view.cleared, view.trust_source) == (
        "local",
        ["financial", "health", "personal"],
        "owner",
    )
    selected = manager.agent.selected("main")
    assert isinstance(engine, ClearedAgent)
    assert isinstance(selected, ClearedAgent)
    assert selected.inner is engine.inner, "the engine is kept; only its check changes"
    answer = asyncio.run(manager.agent.ask(_health()))
    assert answer.provenance.adapter == "llama"
    saved = json.loads(path.read_text())["slots"]["main"]
    assert (saved["trust"], saved["cleared"]) == ("local", ["financial", "health", "personal"])

    restarted = _manager(path, monkeypatch)
    assert restarted.views()[0].trust == "local"
    assert asyncio.run(restarted.agent.ask(_health())).provenance.adapter == "llama"

    narrowed = restarted.set_trust("main", TrustUpdate(trust="approved-cloud", cleared=[]))
    assert (narrowed.trust, narrowed.cleared) == ("approved-cloud", [])
    with pytest.raises(NotClearedError):
        asyncio.run(restarted.agent.ask(_health()))
    unpinned = restarted.set_trust("main", TrustUpdate(trust=None))
    assert (unpinned.trust, unpinned.trust_source) == ("cloud", "default")
    assert "trust" not in json.loads(path.read_text())["slots"]["main"]


def test_a_pin_never_follows_the_slot_to_another_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.update("main", LOCAL_URL)
    manager.set_trust("main", TrustUpdate(trust="local"))
    same = manager.update("main", LOCAL_URL.model_copy(update={"allow_insecure_http": True}))
    assert same.trust == "local", "the same engine keeps the owner's pin"
    other = manager.update(
        "main", EngineUpdate(kind="openai", base_url=LOCAL_URL.base_url, model="gpt-x")
    )
    assert other.trust_source == "default", "a gateway URL may front another vendor's model"
    manager.set_trust("main", TrustUpdate(trust="local"))
    moved = manager.update(
        "main", EngineUpdate(kind="openai", base_url="https://vendor.example/v1", model="m")
    )
    assert (moved.trust, moved.trust_source) == ("cloud", "default")
    manager.set_trust("main", TrustUpdate(trust="local"))
    switched = manager.update("main", EngineUpdate(kind="claude-code"))
    assert (switched.trust, switched.trust_source) == ("cloud", "default")


def test_an_unpinned_slot_takes_the_install_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(
        tmp_path / "engines.json",
        monkeypatch,
        default_trust=EngineTrust.of(TrustLevel.APPROVED_CLOUD, ("health",)),
    )
    view = manager.update("main", EngineUpdate(kind="claude-code"))
    assert (view.trust, view.cleared, view.trust_source) == (
        "approved-cloud",
        ["health"],
        "default",
    )
    assert asyncio.run(manager.agent.ask(_health())).provenance.adapter == "claude-code"


def test_trust_needs_an_engine_and_cleared_labels_need_a_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    with pytest.raises(ValueError, match="Configure an engine"):
        manager.set_trust("main", TrustUpdate(trust="local"))
    manager.update("main", EngineUpdate(kind="claude-code"))
    with pytest.raises(ValueError, match="need a trust level"):
        manager.set_trust("main", TrustUpdate(trust=None, cleared=["health"]))


def test_the_connection_test_carries_nothing_and_passes_any_trust(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.update("main", EngineUpdate(kind="claude-code"))
    assert asyncio.run(manager.test("main")).status == "works"


def test_the_trust_route_is_local_and_validated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 12345)) as client:
        assert client.put("/_local/engines/main/trust", json={"trust": "local"}).status_code == 401
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        unconfigured = client.put("/_local/engines/main/trust", json={"trust": "local"})
        assert unconfigured.status_code == 422
        assert client.put("/_local/engines/main", json={"kind": "claude-code"}).status_code == 200
        unknown = client.put(
            "/_local/engines/main/trust", json={"trust": "local", "cleared": ["secrets"]}
        )
        assert unknown.status_code == 422
        pinned = client.put(
            "/_local/engines/main/trust", json={"trust": "approved-cloud", "cleared": ["health"]}
        )
        assert pinned.status_code == 200
        assert (pinned.json()["trust"], pinned.json()["cleared"]) == ("approved-cloud", ["health"])
        listed = client.get("/_local/engines").json()[0]
        assert listed["trust_source"] == "owner"


def test_a_system1_trust_refusal_goes_to_main_and_is_not_a_broken_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.update("main", EngineUpdate(kind="claude-code"))
    manager.update(
        "system1", EngineUpdate(kind="openai", base_url="https://s1.example/v1", model="s1")
    )
    manager.set_trust("main", TrustUpdate(trust="local"))
    request = replace(_health(), shape=OptionsShape(("yes", "no")))
    answer = asyncio.run(manager.agent.ask(request))
    assert answer.provenance.adapter == "claude-code"
    assert manager.views()[1].status == "untested", "a refusal sent nothing: S1 is not failing"
    manager.set_trust("main", TrustUpdate(trust=None))
    with pytest.raises(NotClearedError):
        asyncio.run(manager.agent.ask(request))
