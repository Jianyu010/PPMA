"""#773 §20 I01: install, shadow and routing are one flow, and their evidence agrees.

The handoff's I01 asks that "install finished → shadow → normal routing" be walked as one thing:
the install's own record says the model is ready, the routing state that record produces is what
the next ask reads, a sampled shadow pair measures the local model without making the reply wait,
and the owner still gets exactly one answer. Each half has a test of its own — the install walk in
``test_engine_routing_settings.py``, the draw and the store in ``test_shadow_pairs.py``, the two
legs under replay in ``test_local_leg_replay.py`` — and none of them starts from a *finished
install* and then asks through the composed chain, so a binding the install writes but the chain
does not read (or a chain that reads a different engine than the one whose bytes were verified)
would pass all three.

What this file pins:

* **The binding the install wrote is the one the ask reaches.** The engine is built by ``build()``
  from the saved settings, not handed to the router, so the route from ``engines.json`` to the
  leg that answers is the one exercised.
* **One reply, from the API, with one counted call.** With the dial at 100 the API is the target
  that answers; no switch happens, and the shadow does not make the reply wait for it.
* **The shadow measures that same request, and only itself.** The pair is drawn for the frozen
  request, settles to the local model's own words, and its spend lands in the local counters —
  not in the reply's usage, which stays the API's single call.
* **Nothing is promoted when nothing failed.** A successful API reply is not a fallback, so the
  promotion counters stay at zero even though a pair exists.

Offline: the install runtime is a stand-in that answers the synthetic checks, and both legs are
counting stand-ins, so no socket is opened and no model is downloaded.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ppma.api.engine_settings import router_for
from ppma.bootstrap import build
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.adapters.agents.local_router import LocalRouterAgent
from ppma.hyper_agent.adapters.agents.shadow_pairs import ShadowCounts, ShadowPairs
from ppma.hyper_agent.ports.ask import (
    Agent,
    AskAnswer,
    AskBudget,
    AskRequest,
    TextShape,
)
from ppma.hyper_agent.ports.settings import (
    POLICY_VERSION,
    EngineUpdate,
    RoutingUpdate,
    ShadowUpdate,
)
from ppma.hyper_agent.ports.shadow import ShadowRecord
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from tests.hyper_agent.test_engine_routing_settings import (
    _FakeRuntime,
    _fixed_machine,
    _manager,
    _ready,
)
from tests.hyper_agent.test_engine_runtime import MemorySecrets

API_URL = "https://api.example.test/v1"
NOW = datetime(2026, 10, 24, 12, 0, tzinfo=UTC)


class _Leg:
    """A stand-in leg: it answers in its own words, and remembers being asked at all."""

    def __init__(self, label: str, text: str, *, request_id: str | None = None) -> None:
        self.label = label
        self.text = text
        self.request_id = request_id
        self.seen: list[AskRequest] = []

    @property
    def name(self) -> str:
        return self.label

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.seen.append(request)
        return AskAnswer(
            text=self.text,
            json=None,
            options=None,
            calibrated=False,
            provenance=ModelProvenance(
                adapter=self.label, model=self.label, at=NOW, request_id=self.request_id
            ),
            usage=Usage(input_tokens=2, output_tokens=1),
        )


def _interactive_ask() -> AskRequest:
    """One interactive reply, the task the shadow is allowed to sample (``SHADOW_TASKS``)."""
    return AskRequest(
        task="converse.reply",
        instructions="Answer in one word.",
        question="Which city is the capital of France?",
        shape=TextShape(),
        budget=AskBudget(max_seconds=30),
        sensitivity=frozenset(),
    )


def _router_of(agent: Agent) -> LocalRouterAgent:
    """The router inside the composed chain, whatever wrappers the profile put around it."""
    seen: list[object] = []
    node: Any = agent
    while node is not None and len(seen) < 12:
        if isinstance(node, LocalRouterAgent):
            return node
        seen.append(node)
        node = getattr(node, "_inner", None)
    raise AssertionError(f"no LocalRouterAgent in the chain: {[type(n).__name__ for n in seen]}")


def _installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, _FakeRuntime, dict[str, Any]]:
    """Walk the install flow to a bound, enabled engine; return its path and the attach body."""
    _fixed_machine(monkeypatch)
    settings = tmp_path / "engines.json"
    runtime = _FakeRuntime()
    manager = _manager(settings, monkeypatch, install_runtime=runtime)
    app = FastAPI()
    app.include_router(router_for(manager, setup_token=manager.setup_token))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        client.headers.update({"X-PPMA-Setup-Token": manager.setup_token})
        job = _ready(client)
        assert job["phase"] == "ready_unprofiled", "the walk must reach a verified model first"
        attached = client.post(f"/_local/routing/local/install/{job['job_id']}/attach").json()
    return settings, runtime, attached


def _prefer_api_and_sample(
    settings: Path, monkeypatch: pytest.MonkeyPatch, api: _Leg, local: _Leg
) -> None:
    """Save the main slot, the dial at 100 and the shadow switch, then stand in for both legs."""
    manager = EngineManager(path=settings, secrets=MemorySecrets())
    manager.update("main", EngineUpdate(kind="openai", base_url=API_URL, model="api-model"))
    manager.set_routing(
        RoutingUpdate(enabled=True, strictness=100, shadow=ShadowUpdate(enabled=True))
    )
    monkeypatch.setattr(
        EngineManager,
        "_build",
        lambda self, value, secret: api if value["kind"] else None,
    )
    monkeypatch.setattr(EngineManager, "_build_local", lambda self: local)


def test_install_then_shadow_then_routing_agree_on_one_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """I01: the finished install is the engine the ask reaches, and the pair measures that ask."""
    settings, runtime, attached = _installed(tmp_path, monkeypatch)

    # Stage 1, the install's own evidence: a verified model bound as the local engine, with routing
    # switched on by the same save (not a second step), timed by the probe the flow ran.
    assert attached["local"]["model"] == "qwen3:8b"
    assert attached["local"]["deployment_mode"] == "external"
    assert attached["local"]["base_url"] == runtime.base_url, "the binding names the verified store"
    assert attached["local"]["status"] == "works", "the install measured this model answering"
    assert attached["settings"]["enabled"] is True

    api, local = (
        _Leg("api", "the api said this", request_id="ask-1"),
        _Leg("local", "the local said this"),
    )
    _prefer_api_and_sample(settings, monkeypatch, api, local)

    # Stage 2, the composed chain reading that saved binding, not a manager handed to a test.
    app = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "data",
        engine_secrets=MemorySecrets(),
        engine_settings_path=settings,
        inference="live",
    )
    router = _router_of(app.state.core._events._asks._agent)
    store = router._shadow
    # The chain carries the same object the manager reports coverage from, so the counters read
    # here are the ones a card would show rather than a test's own bookkeeping.
    assert isinstance(store, ShadowPairs), (
        "the built chain must carry the shadow store it was told to"
    )
    request = _interactive_ask()

    async def scenario() -> tuple[AskAnswer, ShadowRecord | None, ShadowCounts]:
        answer = await app.state.core._events._asks._agent.ask(request)
        record = store.shadow_for(request, policy_version=POLICY_VERSION)
        assert record is not None, "the request the API answered must be the pair on offer"
        settled = await store.settle(record, timeout=2.0)
        return answer, settled, store.counts()

    answer, settled, counts = asyncio.run(scenario())

    # Stage 3, the reply: one answer from the preferred leg, one counted call, no switch.
    assert (answer.text, answer.provenance.adapter) == ("the api said this", "api")
    assert answer.calls == 1, "the shadow is its own run, not a second call of the reply"
    assert len(api.seen) == 1, "the API answered once"
    assert len(local.seen) == 1, (
        "the shadow asked the local engine once, about the same frozen request the API answered"
    )

    # Stage 4, the shadow's evidence: the same request, the local model's own words, its own spend.
    assert settled is not None, "the pair settled inside the slice it was given"
    assert settled.failure is None, "the local leg answered, so nothing is recorded as a failure"
    assert settled.local_text == "the local said this"
    assert settled.local_provenance is not None
    assert settled.local_provenance.adapter == "local"
    assert (counts.stored, counts.answered) == (1, 1)
    assert (counts.costed, counts.uncosted) == (1, 0)
    assert (counts.local_input_tokens, counts.local_output_tokens) == (2, 1), (
        "the pair's spend is counted where it belongs, and it is the local leg's"
    )

    # Nothing failed, so nothing was promoted: a successful reply is not a fallback (§13 point 7).
    assert (counts.promoted, counts.promoted_input_tokens, counts.promoted_output_tokens) == (
        0,
        0,
        0,
    )

    # The binding survives the process, which is what makes stage 2 reproducible: a fresh manager
    # reads the same engine and the same switch off the same file.
    reopened = EngineManager(path=settings, secrets=MemorySecrets()).routing()
    assert reopened.local.model == "qwen3:8b"
    assert reopened.local.deployment_mode == "external"
    assert (reopened.settings.enabled, reopened.settings.strictness) == (True, 100)
    assert reopened.settings.shadow.enabled is True
