"""Dispatch data authorization survives main-engine changes without widening defaults."""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ppma.api.engine_settings import router_for
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.adapters.harnesses.roster import choose
from ppma.hyper_agent.ports.settings import DispatchCheckIn, EngineUpdate, TrustUpdate
from tests.hyper_agent.test_dispatch_roster import _manager, _openai, _which
from tests.hyper_agent.test_engine_runtime import MemorySecrets


def test_cli_clearance_is_explicit_persistent_and_independent_of_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path, monkeypatch)
    _which(monkeypatch, "claude")
    _openai(manager)
    manager.set_trust("main", TrustUpdate(trust="cloud", cleared=["personal"]))
    manager.set_dispatch("claude-code", DispatchCheckIn(checked_in=True))
    assert choose(manager._dispatch_base(), "easy", frozenset({"personal"})) is None
    view = next(v for v in manager.dispatch_agents() if v.id == "claude-code")
    assert view.cleared == []
    assert view.trust_source == "default"

    saved = manager.set_dispatch(
        "claude-code",
        DispatchCheckIn(
            checked_in=True,
            authorization=TrustUpdate(trust="cloud", cleared=["personal"]),
        ),
    )
    assert saved.cleared == ["personal"]
    assert saved.trust_source == "owner"
    assert choose(manager._dispatch_base(), "easy", frozenset({"personal"})) is not None
    assert choose(manager._dispatch_base(), "easy", frozenset({"health"})) is None
    manager.update("main", EngineUpdate(kind="claude-code"))
    _openai(manager)
    reopened = EngineManager(path=manager.path, secrets=MemorySecrets())
    assert choose(reopened._dispatch_base(), "easy", frozenset({"personal"})) is not None
    assert reopened.views()[0].cleared == ["personal"]
    reopened.set_dispatch("claude-code", DispatchCheckIn(checked_in=False))
    assert next(v for v in reopened.dispatch_agents() if v.id == "claude-code").cleared == [
        "personal"
    ]


def test_dispatch_clearance_can_be_revoked_without_unchecking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path, monkeypatch)
    _which(monkeypatch, "claude")
    for labels in [["personal"], []]:
        manager.set_dispatch(
            "claude-code",
            DispatchCheckIn(
                checked_in=True, authorization=TrustUpdate(trust="cloud", cleared=labels)
            ),
        )
    assert choose(manager._dispatch_base(), "easy", frozenset({"personal"})) is None


def test_api_dispatch_authorization_uses_its_existing_slot_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path, monkeypatch)
    _openai(manager)
    with pytest.raises(ValueError, match="slot"):
        manager.set_dispatch(
            "main",
            DispatchCheckIn(
                checked_in=True,
                authorization=TrustUpdate(trust="cloud", cleared=["personal"]),
            ),
        )
    assert not manager.dispatch_agents()[0].checked_in


def test_dispatch_authorization_requires_owner_and_persists_only_after_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path, monkeypatch)
    _which(monkeypatch, "claude")
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    body = {"checked_in": True, "authorization": {"trust": "cloud", "cleared": ["personal"]}}
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 123)) as client:
        path = "/_local/engines/dispatch/claude-code"
        assert client.put(path, json=body).status_code == 401
        client.headers["X-PPMA-Setup-Token"] = manager.setup_token
        assert (
            client.put(path, json=body, headers={"origin": "https://evil.test"}).status_code == 403
        )
        assert client.put(path, json=body).json()["cleared"] == ["personal"]
        assert client.put(path, json={"checked_in": True}).json()["cleared"] == ["personal"]
        monkeypatch.setattr(manager, "_persist", lambda *a, **kw: (_ for _ in ()).throw(OSError()))
        revoked = {"checked_in": True, "authorization": {"trust": "cloud", "cleared": []}}
        assert client.put(path, json=revoked).status_code == 503
        assert client.get("/_local/engines/dispatch").json()[0]["cleared"] == ["personal"]


def test_custom_cli_mission_model_survives_check_in_and_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path, monkeypatch)
    _which(monkeypatch, "claude")
    manager.set_dispatch("claude-code", DispatchCheckIn(checked_in=True, model="  GLM-5.3  "))
    manager.set_dispatch("claude-code", DispatchCheckIn(checked_in=True))
    reopened = EngineManager(path=manager.path, secrets=MemorySecrets())
    choice = choose(reopened._dispatch_base(), "easy", frozenset({"general"}))
    assert choice is not None
    assert choice.model == "GLM-5.3"
    assert reopened.dispatch_agents()[0].model == "GLM-5.3"
    reopened.set_dispatch("claude-code", DispatchCheckIn(checked_in=True, model=None))
    choice = choose(reopened._dispatch_base(), "easy", frozenset({"general"}))
    assert choice is not None
    assert choice.model == "haiku"
