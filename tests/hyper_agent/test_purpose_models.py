"""Issue #857: optional per-purpose routing never alters the single-agent default."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ppma.api.engine_settings import router_for
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.adapters.agents.runtime import RuntimeAgent, purpose_of
from ppma.hyper_agent.ports.ask import (
    AskAnswer,
    AskBudget,
    AskRequest,
    Attachment,
    OptionsShape,
    TextShape,
)
from ppma.hyper_agent.ports.errors import EngineUnavailableError
from ppma.hyper_agent.ports.settings import EngineUpdate, PurposeRouteUpdate
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from tests.hyper_agent.test_engine_runtime import MemorySecrets


class RecordingAgent:
    def __init__(self, name: str, *, cost_known: bool = False) -> None:
        self.name = name
        self.cost_known = cost_known
        self.requests: list[AskRequest] = []

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.requests.append(request)
        return AskAnswer(
            text="ok" if isinstance(request.shape, TextShape) else None,
            json=None,
            options={"yes": 1.0, "no": 0.0} if isinstance(request.shape, OptionsShape) else None,
            calibrated=False,
            provenance=ModelProvenance(adapter=self.name, model="m", at=datetime.now(UTC)),
            usage=Usage(
                input_tokens=10, output_tokens=2, cost_usd=0.005, cost_known=self.cost_known
            ),
        )


def _request(task: str = "ingest.extract", *, options: bool = False) -> AskRequest:
    return AskRequest(
        task=task,
        instructions="offline",
        question="offline",
        shape=OptionsShape(("yes", "no")) if options else TextShape(),
        budget=AskBudget(effort="high"),
    )


@pytest.mark.anyio
async def test_unconfigured_purposes_keep_one_main_agent_and_optional_legacy_s1() -> None:
    runtime = RuntimeAgent()
    main, s1 = RecordingAgent("main"), RecordingAgent("s1")
    runtime.replace("main", main)
    assert (await runtime.ask(_request())).provenance.adapter == "main"
    runtime.replace("system1", s1)
    assert (await runtime.ask(_request("command.decide", options=True))).provenance.adapter == "s1"
    assert (await runtime.ask(_request("unknown.task"))).provenance.adapter == "main"
    assert (await runtime.ask(_request("mission.run"))).provenance.adapter == "main"


@pytest.mark.anyio
async def test_explicit_route_preserves_other_tasks() -> None:
    runtime = RuntimeAgent()
    main, s1 = RecordingAgent("main"), RecordingAgent("openai", cost_known=True)
    runtime.replace("main", main)
    runtime.replace("system1", s1)
    runtime.set_purpose("extract", "system1", "low", False)
    response = await runtime.ask(_request())
    assert response.provenance.adapter == "openai"
    assert s1.requests[0].budget.effort == "low"
    assert s1.requests[0].budget.thinking is False
    assert (await runtime.ask(_request("command.decide"))).provenance.adapter == "main"
    assert main.requests[-1].budget.effort == "high"
    metrics = runtime.purpose_stats("extract")
    assert metrics["asks"] == metrics["calls"] == 1
    assert isinstance(metrics["mean_latency_ms"], float)
    assert metrics["cost_usd"] == 0.005
    runtime.set_purpose("extract", None, None, None)
    assert (await runtime.ask(_request())).provenance.adapter == "main"
    assert runtime.purpose_stats("extract")["cost_usd"] is None  # unknown is not zero


@pytest.mark.anyio
async def test_an_explicit_missing_or_incompatible_model_never_silently_uses_main() -> None:
    runtime = RuntimeAgent()
    main = RecordingAgent("main")
    runtime.replace("main", main)
    runtime.set_purpose("extract", "system1", None, None)
    with pytest.raises(EngineUnavailableError, match="not configured"):
        await runtime.ask(_request())
    assert not main.requests
    runtime.replace("system1", RecordingAgent("cli"))
    runtime.set_purpose("extract", "system1", None, False)
    with pytest.raises(EngineUnavailableError, match="OpenAI-compatible"):
        await runtime.ask(_request())
    assert not main.requests


def test_purpose_classifier_preserves_unrelated_missions_and_prioritizes_images() -> None:
    assert purpose_of(_request("ingest.gate")) == "intake"
    assert purpose_of(_request("ingest.batch_extract")) == "extract"
    assert purpose_of(_request("ingest.jurisdiction")) == "judging"
    assert purpose_of(_request("command.decide")) == "deciding"
    assert purpose_of(_request("converse.reply")) == "chat"
    assert purpose_of(_request("mission.run")) is None
    picture = Attachment(name="photo.jpg", mime_type="image/jpeg", data=b"image")
    assert purpose_of(replace(_request(), attachments=(picture,))) == "vision"


def test_purpose_settings_are_optional_secretless_atomic_and_persisted(tmp_path: Path) -> None:
    path = tmp_path / "engines.json"
    keys = MemorySecrets()
    manager = EngineManager(path=path, secrets=keys)
    assert all(view.slot is None and view.asks == 0 for view in manager.purposes())
    manager.update("main", EngineUpdate(kind="claude-code"))
    manager.update(
        "system1",
        EngineUpdate(
            kind="openai", base_url="https://models.example/v1", model="qwen", api_key="private-key"
        ),
    )
    changed = manager.set_purpose(
        "extract", PurposeRouteUpdate(slot="system1", effort="low", thinking=False)
    )
    assert (changed.slot, changed.effort, changed.thinking) == ("system1", "low", False)
    saved = path.read_text(encoding="utf-8")
    assert json.loads(saved)["purposes"]["extract"] == {
        "slot": "system1",
        "effort": "low",
        "thinking": False,
    }
    assert "private-key" not in saved
    reopened = EngineManager(path=path, secrets=keys)
    route = next(view for view in reopened.purposes() if view.purpose == "extract")
    assert (route.slot, route.effort, route.thinking) == ("system1", "low", False)
    with pytest.raises(ValueError, match="OpenAI-compatible"):
        manager.set_purpose("chat", PurposeRouteUpdate(slot="main", thinking=False))
    with pytest.raises(ValueError, match="default route"):
        manager.set_purpose("chat", PurposeRouteUpdate(effort="high"))
    assert "chat" not in json.loads(path.read_text())["purposes"]
    manager.set_purpose("extract", PurposeRouteUpdate(slot=None))
    assert "extract" not in json.loads(path.read_text())["purposes"]


def test_advanced_settings_api_is_owner_only_and_never_dials_a_model(tmp_path: Path) -> None:
    manager = EngineManager(path=tmp_path / "engines.json", secrets=MemorySecrets())
    manager.update("main", EngineUpdate(kind="claude-code"))
    app = FastAPI()
    app.include_router(router_for(manager, setup_token="owner-token"))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1)) as client:
        assert client.get("/_local/engines/purposes").status_code == 401
        headers = {"X-PPMA-Setup-Token": "owner-token"}
        response = client.get("/_local/engines/purposes", headers=headers)
        assert response.status_code == 200
        assert len(response.json()) == 6
        changed = client.put(
            "/_local/engines/purposes/chat",
            headers={**headers, "Content-Type": "application/json"},
            json={"slot": "main", "effort": "low"},
        )
        assert changed.status_code == 200
        assert changed.json()["effort"] == "low"
        invalid = client.put(
            "/_local/engines/purposes/unknown",
            headers={**headers, "Content-Type": "application/json"},
            json={"slot": "main"},
        )
        assert invalid.status_code == 422


@pytest.mark.anyio
async def test_hot_swapping_a_purpose_does_not_cancel_inflight_asks() -> None:
    started, release = asyncio.Event(), asyncio.Event()

    class Slow(RecordingAgent):
        async def ask(self, request: AskRequest) -> AskAnswer:
            started.set()
            await release.wait()
            return await super().ask(request)

    runtime = RuntimeAgent()
    old, new = Slow("old"), RecordingAgent("new")
    runtime.replace("main", old)
    runtime.replace("system1", new)
    pending = asyncio.create_task(runtime.ask(_request()))
    await started.wait()
    runtime.set_purpose("extract", "system1", "low", None)
    release.set()
    assert (await pending).provenance.adapter == "old"
    assert (await runtime.ask(_request())).provenance.adapter == "new"


def _routed_manager(tmp_path: Path) -> tuple[EngineManager, Path, MemorySecrets]:
    path, keys = tmp_path / "engines.json", MemorySecrets()
    manager = EngineManager(path=path, secrets=keys)
    manager.update("main", EngineUpdate(kind="claude-code"))
    manager.update(
        "system1",
        EngineUpdate(
            kind="openai", base_url="https://models.example/v1", model="qwen", api_key="private-key"
        ),
    )
    manager.set_purpose("extract", PurposeRouteUpdate(slot="system1", effort="low", thinking=False))
    return manager, path, keys


def test_disconnecting_a_routed_slot_stops_applying_its_route(tmp_path: Path) -> None:
    """A route left pointing at a disconnected slot fails every ask of its purpose (#857 F1)."""
    manager, path, keys = _routed_manager(tmp_path)
    manager.update("system1", EngineUpdate(kind=None))
    assert next(view for view in manager.purposes() if view.purpose == "extract").slot is None
    # A Disconnect keeps the owner's route for the reconnect, as it keeps the slot's settings.
    assert json.loads(path.read_text(encoding="utf-8"))["purposes"]["extract"]["slot"] == "system1"
    reopened = EngineManager(path=path, secrets=keys)
    assert next(view for view in reopened.purposes() if view.purpose == "extract").slot is None


def test_reconnecting_a_slot_restores_its_saved_route_without_a_new_save(tmp_path: Path) -> None:
    """A route kept for the reconnect must be applied again, not silently dropped (#857 F8)."""
    manager, path, keys = _routed_manager(tmp_path)
    manager.update("system1", EngineUpdate(kind=None))
    manager.update(
        "system1",
        EngineUpdate(
            kind="openai", base_url="https://models.example/v1", model="qwen", api_key="private-key"
        ),
    )
    route = next(view for view in manager.purposes() if view.purpose == "extract")
    assert (route.slot, route.effort, route.thinking) == ("system1", "low", False)
    # A save of another slot must not erase the kept route from the file.
    manager.update("main", EngineUpdate(kind="claude-code"))
    assert json.loads(path.read_text(encoding="utf-8"))["purposes"]["extract"]["slot"] == "system1"
    reopened = EngineManager(path=path, secrets=keys)
    route = next(view for view in reopened.purposes() if view.purpose == "extract")
    assert (route.slot, route.effort, route.thinking) == ("system1", "low", False)


def test_forgetting_a_routed_slot_erases_its_route(tmp_path: Path) -> None:
    manager, path, keys = _routed_manager(tmp_path)
    manager.update("system1", EngineUpdate(kind=None, forget=True))
    assert next(view for view in manager.purposes() if view.purpose == "extract").slot is None
    assert "extract" not in json.loads(path.read_text(encoding="utf-8"))["purposes"]
    reopened = EngineManager(path=path, secrets=keys)
    assert next(view for view in reopened.purposes() if view.purpose == "extract").slot is None


def test_repurposing_a_routed_slot_drops_only_the_thinking_override(tmp_path: Path) -> None:
    path = tmp_path / "engines.json"
    manager = EngineManager(path=path, secrets=MemorySecrets())
    manager.update(
        "main",
        EngineUpdate(
            kind="openai", base_url="https://models.example/v1", model="qwen", api_key="k"
        ),
    )
    manager.set_purpose("chat", PurposeRouteUpdate(slot="main", effort="low", thinking=False))
    manager.update("main", EngineUpdate(kind="claude-code"))
    route = next(view for view in manager.purposes() if view.purpose == "chat")
    assert (route.slot, route.effort, route.thinking) == ("main", "low", None)
    assert "thinking" not in json.loads(path.read_text(encoding="utf-8"))["purposes"]["chat"]
