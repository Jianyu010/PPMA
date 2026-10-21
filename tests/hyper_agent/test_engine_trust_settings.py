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


def test_a_model_change_on_the_same_provider_keeps_the_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#789: swapping models of one provider changes nothing about what the engine may see."""
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.update("main", LOCAL_URL)
    manager.set_trust("main", TrustUpdate(trust="local"))
    same = manager.update("main", LOCAL_URL.model_copy(update={"allow_insecure_http": True}))
    assert (same.trust, same.trust_source, same.trust_kept_from) == ("local", "owner", None)
    other = manager.update(
        "main", EngineUpdate(kind="openai", base_url=LOCAL_URL.base_url, model="gpt-x")
    )
    assert (other.trust, other.trust_kept_from) == ("local", None)
    assert asyncio.run(manager.agent.ask(_health())).provenance.adapter == "gpt-x"
    manager.set_trust("main", TrustUpdate(trust="cloud", cleared=["health"]))
    manager.update("main", EngineUpdate(kind="claude-code"))
    manager.set_trust("main", TrustUpdate(trust="local"))
    cli = manager.update("main", EngineUpdate(kind="claude-code", model="opus"))
    assert (cli.trust, cli.trust_kept_from) == ("local", None)


def test_switching_backends_and_back_restores_each_ones_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#789/#769: each remembered backend keeps its own pin, across switches and restarts."""
    path = tmp_path / "engines.json"
    manager = _manager(path, monkeypatch)
    manager.update("main", LOCAL_URL)
    manager.set_trust("main", TrustUpdate(trust="cloud", cleared=["health"]))
    manager.update("main", EngineUpdate(kind="codex"))
    manager.set_trust("main", TrustUpdate(trust="local"))

    back = manager.update("main", LOCAL_URL)
    assert (back.trust, back.cleared, back.trust_kept_from) == ("cloud", ["health"], None)
    assert asyncio.run(manager.agent.ask(_health())).provenance.adapter == "llama"

    restarted = _manager(path, monkeypatch)
    again = restarted.update("main", EngineUpdate(kind="codex"))
    assert (again.trust, again.cleared, again.trust_kept_from) == (
        "local",
        ["financial", "health", "personal"],
        None,
    )
    saved = json.loads(path.read_text())["pins"]["main"]
    assert saved[f"openai {LOCAL_URL.base_url}"]["cleared"] == ["health"]
    assert "trust" not in again.remembered["openai"].model_dump()


def test_two_api_endpoints_in_one_slot_keep_their_own_pins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#939 review F2: pins are kept per provider, so two URLs of one kind never share one."""
    path = tmp_path / "engines.json"
    vendor = EngineUpdate(kind="openai", base_url="https://vendor.example/v1", model="m")
    manager = _manager(path, monkeypatch)
    manager.update("main", LOCAL_URL)
    manager.set_trust("main", TrustUpdate(trust="local"))
    manager.update("main", vendor)
    manager.set_trust("main", TrustUpdate(trust="approved-cloud", cleared=["health"]))

    back = _manager(path, monkeypatch).update("main", LOCAL_URL)
    assert (back.trust, back.cleared, back.trust_kept_from) == (
        "local",
        ["financial", "health", "personal"],
        None,
    )
    again = manager.update("main", vendor)
    assert (again.trust, again.cleared, again.trust_kept_from) == (
        "approved-cloud",
        ["health"],
        None,
    )

    # Unpinning a provider forgets its pin; the other provider's stays.
    manager.set_trust("main", TrustUpdate(trust=None))
    assert list(json.loads(path.read_text())["pins"]["main"]) == [f"openai {LOCAL_URL.base_url}"]


def test_a_new_provider_keeps_the_previous_pin_for_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#789: a provider with no pin of its own keeps the old one, marked for review."""
    path = tmp_path / "engines.json"
    manager = _manager(path, monkeypatch)
    manager.update("main", EngineUpdate(kind="codex"))
    manager.set_trust("main", TrustUpdate(trust="local"))
    moved = manager.update(
        "main", EngineUpdate(kind="openai", base_url="https://vendor.example/v1", model="m")
    )
    assert (moved.trust, moved.trust_source, moved.trust_kept_from) == ("local", "owner", "codex")
    assert asyncio.run(manager.agent.ask(_health())).provenance.adapter == "m"

    # The mark survives a restart and a model change, and names where the pin came from.
    restarted = _manager(path, monkeypatch)
    assert restarted.views()[0].trust_kept_from == "codex"
    swapped = restarted.update(
        "main", EngineUpdate(kind="openai", base_url="https://vendor.example/v1", model="n")
    )
    assert swapped.trust_kept_from == "codex"
    other = restarted.update(
        "main", EngineUpdate(kind="openai", base_url="https://other.example/v1", model="n")
    )
    assert (other.trust, other.trust_kept_from) == ("local", "codex")

    # The owner's answer settles it; a kept pin is never remembered as the new provider's own.
    kept = restarted.set_trust("main", TrustUpdate(trust="local"))
    assert kept.trust_kept_from is None
    assert "trust_kept_from" not in json.loads(path.read_text())["slots"]["main"]
    host = restarted.update(
        "main", EngineUpdate(kind="openai", base_url="https://vendor.example/v1", model="n")
    )
    assert (host.trust, host.trust_kept_from) == ("local", "other.example")


def test_an_unpinned_slot_stays_on_the_default_across_a_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path / "engines.json", monkeypatch)
    manager.update("main", LOCAL_URL)
    switched = manager.update("main", EngineUpdate(kind="claude-code"))
    assert (switched.trust, switched.trust_source, switched.trust_kept_from) == (
        "cloud",
        "default",
        None,
    )
    removed = manager.update("main", EngineUpdate(kind=None))
    assert removed.trust_kept_from is None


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
