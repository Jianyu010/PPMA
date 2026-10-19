"""Issue #855: the dispatch roster — detection, check-in persistence and the local API.

Offline like the rest of #289's coverage: detection is monkeypatched, no CLI runs, no model
call is made (invariant 12).
"""

import json
import shutil
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ppma.api.engine_settings import router_for
from ppma.bootstrap import engine_runtime
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.ports.settings import (
    DispatchCheckIn,
    EngineUpdate,
    Slot,
    TrustUpdate,
)
from ppma.hyper_agent.ports.trust import TrustLevel
from tests.hyper_agent.test_engine_runtime import MemorySecrets, ReplyAgent


def _manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> EngineManager:
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    monkeypatch.setattr(
        manager,
        "_build",
        lambda value, secret: ReplyAgent(value["kind"]) if value["kind"] else None,
    )
    return manager


def _which(monkeypatch: pytest.MonkeyPatch, *commands: str) -> None:
    """Only ``commands`` are installed; nothing else on PATH is detected."""
    monkeypatch.setattr(
        shutil,
        "which",
        lambda command: f"/bin/{command}" if command in commands else None,
    )


def _openai(manager: EngineManager, slot: Slot = "main", *, model: str = "m") -> None:
    manager.update(
        slot, EngineUpdate(kind="openai", base_url="https://models.test/v1", model=model)
    )


def test_detection_lists_clis_by_executable_and_openai_slots_by_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path, monkeypatch)
    _which(monkeypatch, "claude", "codex")
    _openai(manager, "main")
    views = {view.id: view for view in manager.dispatch_agents()}
    assert set(views) == {"claude-code", "codex", "main"}
    assert views["claude-code"].available is True
    assert views["claude-code"].checked_in is False
    assert views["claude-code"].workspace is True
    assert views["codex"].kind == "codex"
    # An openai slot is identified by slot, never by copying its key or endpoint.
    assert views["main"].kind == "openai"
    assert views["main"].available is True
    assert views["main"].workspace is False


def test_detection_without_any_cli_or_openai_slot_lists_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path, monkeypatch)
    _which(monkeypatch)
    assert manager.dispatch_agents() == []


def test_check_in_round_trips_through_engines_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "engines.json"
    manager = _manager(tmp_path, monkeypatch)
    _which(monkeypatch, "claude")
    checked_in = manager.set_dispatch("claude-code", DispatchCheckIn(checked_in=True))
    assert checked_in.checked_in is True
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["dispatch"] == {"claude-code": True}
    reopened = EngineManager(path=path, secrets=MemorySecrets())
    assert {view.id: view.checked_in for view in reopened.dispatch_agents()} == {
        "claude-code": True
    }
    checked_out = manager.set_dispatch("claude-code", DispatchCheckIn(checked_in=False))
    assert checked_out.checked_in is False
    assert json.loads(path.read_text(encoding="utf-8"))["dispatch"] == {}


def test_engines_json_without_the_dispatch_key_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "engines.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "slots": {"main": {"kind": None}}}))
    _which(monkeypatch, "claude")
    manager = EngineManager(path=path, secrets=MemorySecrets())
    assert all(not view.checked_in for view in manager.dispatch_agents())
    # A non-boolean entry is dropped, not read as a check-in.
    path.write_text(
        json.dumps(
            {"version": 1, "slots": {"main": {"kind": None}}, "dispatch": {"claude-code": "yes"}}
        )
    )
    manager = EngineManager(path=path, secrets=MemorySecrets())
    assert all(not view.checked_in for view in manager.dispatch_agents())


def test_check_in_writes_no_secret_and_no_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "engines.json"
    manager = _manager(tmp_path, monkeypatch)
    _which(monkeypatch, "claude")
    _openai(manager, "main", model="plain-model")
    manager.set_dispatch("main", DispatchCheckIn(checked_in=True))
    raw = json.loads(path.read_text(encoding="utf-8"))
    # The roster persists booleans only: no credential, no endpoint, no model choice.
    assert raw["dispatch"] == {"main": True}
    assert all(isinstance(value, bool) for value in raw["dispatch"].values())
    assert "plain-model" not in json.dumps(raw["dispatch"])
    assert "secret" not in path.read_text(encoding="utf-8").lower()


def test_check_in_of_an_unknown_agent_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path, monkeypatch)
    _which(monkeypatch)
    with pytest.raises(ValueError, match="Unknown dispatch agent"):
        manager.set_dispatch("claude-code", DispatchCheckIn(checked_in=True))


def test_a_slot_that_stops_being_openai_loses_its_check_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "engines.json"
    manager = _manager(tmp_path, monkeypatch)
    _which(monkeypatch, "claude")
    _openai(manager, "main")
    manager.set_dispatch("main", DispatchCheckIn(checked_in=True))
    manager.update("main", EngineUpdate(kind="claude-code"))
    assert "main" not in json.loads(path.read_text(encoding="utf-8"))["dispatch"]
    assert {view.id for view in manager.dispatch_agents()} == {"claude-code"}


@pytest.mark.anyio
async def test_candidates_carry_trust_and_opencode_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path, monkeypatch)
    _which(monkeypatch, "claude", "opencode")
    _openai(manager, "main")
    manager.set_trust("main", TrustUpdate(trust="local"))
    listed: list[str] = []

    def fake_models(kind: str, hidden: Path) -> tuple[list[str], str]:
        listed.append(kind)
        return ["vendor/mini", "vendor/pro"], "CLI-reported models"

    monkeypatch.setattr(engine_runtime, "_cli_models", fake_models)
    monkeypatch.setattr(engine_runtime, "_cli_ready", lambda kind, hidden: (True, None))
    candidates = {item.id: item for item in await manager.dispatch_candidates()}
    # Not checked in: opencode's catalog is not listed at all.
    assert listed == []
    assert candidates["main"].trust.level is TrustLevel.LOCAL
    assert candidates["claude-code"].trust.level is TrustLevel.CLOUD
    assert candidates["claude-code"].model is None
    assert candidates["opencode"].models == ()

    manager.set_dispatch("opencode", DispatchCheckIn(checked_in=True))
    candidates = {item.id: item for item in await manager.dispatch_candidates()}
    assert listed == ["opencode"]
    assert candidates["opencode"].models == ("vendor/mini", "vendor/pro")
    assert candidates["main"].agent is not None
    assert candidates["main"].model == "m"


@pytest.mark.anyio
async def test_a_logged_out_cli_is_unavailable_and_probes_are_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#860 review F2/F3: a checked-in CLI that reports a logout is not picked, an
    inconclusive probe keeps it, and neither the login nor opencode's models are re-probed on
    every dispatch."""
    manager = _manager(tmp_path, monkeypatch)
    _which(monkeypatch, "claude", "codex", "opencode")
    probes: list[str] = []
    listed: list[str] = []
    answers = {
        "claude-code": (False, "claude is not logged in"),
        "codex": (False, "CLI login check unavailable or timed out"),
        "opencode": (True, None),
    }

    def fake_ready(kind: str, hidden: Path) -> tuple[bool, str | None]:
        probes.append(kind)
        return answers[kind]

    def fake_models(kind: str, hidden: Path) -> tuple[list[str], str]:
        listed.append(kind)
        return ["vendor/mini"], "CLI-reported models"

    monkeypatch.setattr(engine_runtime, "_cli_ready", fake_ready)
    monkeypatch.setattr(engine_runtime, "_cli_models", fake_models)
    for kind in ("claude-code", "codex", "opencode"):
        manager.set_dispatch(kind, DispatchCheckIn(checked_in=True))

    first = {item.id: item for item in await manager.dispatch_candidates()}
    second = {item.id: item for item in await manager.dispatch_candidates()}
    assert sorted(probes) == ["claude-code", "codex", "opencode"]
    assert listed == ["opencode"]
    for candidates in (first, second):
        assert candidates["claude-code"].available is False
        assert candidates["codex"].available is True
        assert candidates["opencode"].models == ("vendor/mini",)
    views = {view.id: view for view in manager.dispatch_agents()}
    assert views["claude-code"].detail == "claude is not logged in"

    # Checking a CLI in again (the owner just logged in) probes it afresh.
    answers["claude-code"] = (True, None)
    manager.set_dispatch("claude-code", DispatchCheckIn(checked_in=True))
    third = {item.id: item for item in await manager.dispatch_candidates()}
    assert third["claude-code"].available is True
    assert probes.count("claude-code") == 2


@pytest.mark.anyio
async def test_no_cli_is_available_when_the_mission_sandbox_does_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#860 review F1: the startup probe's failure makes every CLI unavailable, with why."""
    manager = _manager(tmp_path, monkeypatch)
    _which(monkeypatch, "claude")
    monkeypatch.setattr(engine_runtime, "_cli_ready", lambda kind, hidden: (True, None))
    manager.set_dispatch("claude-code", DispatchCheckIn(checked_in=True))
    manager.set_mission_sandbox_problem("The mission sandbox does not run on this host")
    (candidate,) = await manager.dispatch_candidates()
    assert candidate.available is False
    (view,) = manager.dispatch_agents()
    assert view.detail == "The mission sandbox does not run on this host"


@pytest.mark.anyio
async def test_a_logout_revokes_a_verified_cli_and_a_failed_listing_is_not_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#860 review F4/F5: an explicit logout wins over an earlier successful call in the slot,
    in both availability and the GUI's detail; an empty model listing is retried next time."""
    manager = _manager(tmp_path, monkeypatch)
    _which(monkeypatch, "claude", "opencode")
    manager.update("main", EngineUpdate(kind="claude-code"))
    manager._cli_verified["main"] = True
    listings: list[list[str]] = [[], ["vendor/mini"]]

    def fake_models(kind: str, hidden: Path) -> tuple[list[str], str]:
        return listings.pop(0), "listed"

    monkeypatch.setattr(
        engine_runtime,
        "_cli_ready",
        lambda kind, hidden: (
            (False, "claude is not logged in") if kind == "claude-code" else (True, None)
        ),
    )
    monkeypatch.setattr(engine_runtime, "_cli_models", fake_models)
    manager.set_dispatch("claude-code", DispatchCheckIn(checked_in=True))
    manager.set_dispatch("opencode", DispatchCheckIn(checked_in=True))

    first = {item.id: item for item in await manager.dispatch_candidates()}
    assert first["claude-code"].available is False
    view = next(view for view in manager.dispatch_agents() if view.id == "claude-code")
    assert (view.available, view.detail) == (False, "claude is not logged in")
    assert first["opencode"].models == ()
    second = {item.id: item for item in await manager.dispatch_candidates()}
    assert second["opencode"].models == ("vendor/mini",)


def test_dispatch_routes_are_owner_only_and_check_agents_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path, monkeypatch)
    _which(monkeypatch, "claude")
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 12345)) as client:
        assert client.get("/_local/engines/dispatch").status_code == 401
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        listed = client.get("/_local/engines/dispatch")
        assert listed.status_code == 200
        assert {view["id"]: view["checked_in"] for view in listed.json()} == {"claude-code": False}
        denied = client.put(
            "/_local/engines/dispatch/claude-code",
            json={"checked_in": True},
            headers={"origin": "https://evil.example"},
        )
        assert denied.status_code == 403
        updated = client.put("/_local/engines/dispatch/claude-code", json={"checked_in": True})
        assert updated.status_code == 200
        assert updated.json()["checked_in"] is True
        unknown = client.put("/_local/engines/dispatch/ghost", json={"checked_in": True})
        assert unknown.status_code == 422
        again = client.get("/_local/engines/dispatch")
        assert again.json()[0]["checked_in"] is True


def test_the_dispatch_routes_reach_the_real_manager(tmp_path: Path) -> None:
    """The built app serves the roster next to the engine settings."""
    from ppma.bootstrap import build

    settings = tmp_path / "engines.json"
    app = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "data",
        engine_settings_path=settings,
        engine_secrets=MemorySecrets(),
    )
    token = settings.with_name("setup-token").read_text().strip()
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 12345)) as client:
        listed = client.get("/_local/engines/dispatch", headers={"X-PPMA-Setup-Token": token})
        assert listed.status_code == 200
        assert isinstance(listed.json(), list)
