"""The JiuwenSwarm A2A backend as a configured engine (#807).

No test opens a socket: the gateway's Agent Card read is replaced, and a saved backend only
carries settings until something is actually asked or dispatched.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap import engine_runtime
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.adapters.agents.jiuwenswarm import JiuwenSwarmAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_a2a import JiuwenSwarmA2AHarness
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_http import (
    A2AEgressError,
    A2AEndpoint,
    AgentCard,
)
from ppma.hyper_agent.adapters.harnesses.roster import choose
from ppma.hyper_agent.ports.settings import DispatchCheckIn, EngineUpdate, TrustUpdate

ENDPOINT = "http://127.0.0.1:19100/a2a"
OTHER_ENDPOINT = "http://127.0.0.1:19101/a2a"


class MemorySecrets:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    def get(self, slot: str) -> str | None:
        return self.data.get(slot)

    def set(self, slot: str, secret: str) -> None:
        self.data[slot] = secret

    def delete(self, slot: str) -> None:
        self.data.pop(slot, None)


def _manager(path: Path, secrets: MemorySecrets | None = None) -> EngineManager:
    return EngineManager(path=path, secrets=secrets or MemorySecrets())


def _a2a(**updates: Any) -> EngineUpdate:
    fields: dict[str, Any] = {
        "kind": "jiuwenswarm-a2a",
        "base_url": ENDPOINT,
        "a2a_attested": True,
        # The gateway listens on loopback over plain HTTP, which the transport admits only when
        # the owner enables it; save applies the same rule (#807 review F4).
        "allow_insecure_http": True,
    }
    fields.update(updates)
    return EngineUpdate(**fields)


def test_a_jiuwenswarm_backend_cannot_be_saved_without_attestation(tmp_path: Path) -> None:
    manager = _manager(tmp_path / "engines.json")
    with pytest.raises(ValueError, match="attesting"):
        manager.update("main", _a2a(a2a_attested=False))
    assert not (tmp_path / "engines.json").exists()


def test_jiuwenswarm_is_not_admitted_as_the_system1_model(tmp_path: Path) -> None:
    manager = _manager(tmp_path / "engines.json")
    with pytest.raises(ValueError, match="OpenAI-compatible"):
        manager.update("system1", _a2a())


def test_a_saved_jiuwenswarm_slot_is_a_delegated_agent_with_no_stored_secret(
    tmp_path: Path,
) -> None:
    path = tmp_path / "engines.json"
    manager = _manager(path)
    view = manager.update("main", _a2a(api_key="owner-token"))

    assert view.kind == "jiuwenswarm-a2a"
    assert view.base_url == ENDPOINT
    assert view.a2a_attested is True
    assert view.has_api_key is True
    selected = manager.agent.selected("main")
    assert isinstance(selected, ClearedAgent)
    assert isinstance(selected.inner, JiuwenSwarmAgent)

    written = path.read_text(encoding="utf-8")
    assert "owner-token" not in written
    assert json.loads(written)["slots"]["main"]["a2a_attested"] is True


def test_a_token_is_bound_to_the_endpoint_it_was_saved_with(tmp_path: Path) -> None:
    path = tmp_path / "engines.json"
    secrets = MemorySecrets()
    manager = _manager(path, secrets)
    manager.update("main", _a2a(api_key="owner-token"))

    # Reopening reads the key only because the entry is bound to this exact URL.
    reopened = _manager(path, secrets)
    assert reopened.views()[0].has_api_key is True

    # A save of the same settings without a key keeps the bound token.
    kept = reopened.update("main", _a2a())
    assert kept.has_api_key is True

    # Pointing the slot at another gateway drops it: no key of one host goes to another.
    moved = reopened.update("main", _a2a(base_url=OTHER_ENDPOINT))
    assert moved.has_api_key is False
    assert secrets.data == {}


def test_the_roster_offers_a_jiuwenswarm_slot_with_its_own_harness(tmp_path: Path) -> None:
    manager = _manager(tmp_path / "engines.json")
    manager.update("main", _a2a())

    roster = manager.dispatch_agents()
    entry = next(item for item in roster if item.id == "main")
    assert entry.kind == "jiuwenswarm-a2a"
    assert entry.workspace is False
    assert entry.available is True
    assert entry.checked_in is False

    manager.set_dispatch("main", DispatchCheckIn(checked_in=True))
    candidates = asyncio.run(manager.dispatch_candidates())
    candidate = next(item for item in candidates if item.id == "main")
    assert isinstance(candidate.harness, JiuwenSwarmA2AHarness)
    assert candidate.agent is not None  # the main agent is still the slot's own engine

    choice = choose(candidates, "medium", frozenset({"general"}))
    assert choice is not None
    assert choice.kind == "jiuwenswarm-a2a"
    assert choice.id == "main"


def test_the_health_probe_reads_the_agent_card_and_never_names_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path / "engines.json")
    manager.update("main", _a2a(api_key="owner-token"))
    monkeypatch.setattr(A2AEndpoint, "parse", lambda *args, **kwargs: object())
    seen: dict[str, Any] = {}

    def card(*args: Any, **kwargs: Any) -> AgentCard:
        seen.update(kwargs)
        return AgentCard(
            name="JiuwenSwarm Gateway A2A Server",
            version="v0.2.7",
            protocol_version="1.0.0",
            url=ENDPOINT,
        )

    monkeypatch.setattr(engine_runtime, "fetch_agent_card", card)
    view = asyncio.run(manager.refresh_health())[0]
    assert view.status == "works"
    assert view.detail is not None
    assert "reachable" in view.detail
    assert seen["token"] == "owner-token"
    assert "owner-token" not in json.dumps(view.model_dump(mode="json"))

    def refuse(*args: Any, **kwargs: Any) -> AgentCard:
        raise A2AEgressError("A2A gateway refused the request (HTTP 401)", status=401)

    monkeypatch.setattr(engine_runtime, "fetch_agent_card", refuse)
    manager._last_health["main"] = 0.0
    failed = asyncio.run(manager.refresh_health())[0]
    assert failed.status == "failing"
    assert failed.detail == "A2A gateway refused the request (HTTP 401)"
    assert "owner-token" not in (failed.detail or "")


def test_a_draft_probe_also_demands_the_attestation(tmp_path: Path) -> None:
    manager = _manager(tmp_path / "engines.json")
    with pytest.raises(ValueError, match="attesting"):
        asyncio.run(manager.probe("main", _a2a(a2a_attested=False)))


def test_the_endpoint_is_the_trust_pin_identity(tmp_path: Path) -> None:
    """Two gateways are two providers: each keeps its own pin, like two API hosts (#789)."""
    manager = _manager(tmp_path / "engines.json")
    manager.update("main", _a2a())
    manager.set_trust("main", TrustUpdate(trust="local", cleared=[]))
    other = manager.update("main", _a2a(base_url=OTHER_ENDPOINT))
    assert other.trust_kept_from == "127.0.0.1:19100"
    backed = manager.update("main", _a2a())
    assert backed.trust == "local"
    assert backed.trust_kept_from is None


def test_a_loopback_plain_http_endpoint_needs_the_switch(tmp_path: Path) -> None:
    """Save applies the transport's rule, so a slot it would always refuse is never saved."""
    manager = _manager(tmp_path / "engines.json")
    with pytest.raises(ValueError, match="loopback"):
        manager.update("main", _a2a(allow_insecure_http=False))
    assert not (tmp_path / "engines.json").exists()


def test_a_remote_plain_http_endpoint_is_refused_at_save(tmp_path: Path) -> None:
    """The insecure switch is for a loopback gateway; a remote one is HTTPS or nothing."""
    manager = _manager(tmp_path / "engines.json")
    with pytest.raises(ValueError, match="HTTPS"):
        manager.update("main", _a2a(base_url="http://gateway.example.com/a2a"))
    assert not (tmp_path / "engines.json").exists()


def test_a_remembered_jiuwenswarm_token_is_found_behind_a_remembered_openai_backend(
    tmp_path: Path,
) -> None:
    """The draft probe matches the URL across every remembered keyed backend, not the first."""
    secrets = MemorySecrets()
    manager = _manager(tmp_path / "engines.json", secrets)
    openai_url = "https://api.example.com/v1"
    manager.update(
        "main",
        EngineUpdate(kind="openai", base_url=openai_url, model="model", api_key="openai-key"),
    )
    manager.update("main", _a2a(api_key="a2a-token"))
    # A CLI slot holds no key of its own; both keyed backends stay remembered (#904).
    manager.update("main", EngineUpdate(kind="claude-code"))

    assert manager._saved_probe_key("main", ENDPOINT) == "a2a-token"
    # The one vault entry is bound to the URL it was saved for, never offered to the other.
    assert manager._saved_probe_key("main", openai_url) is None
