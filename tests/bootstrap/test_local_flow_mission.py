"""#773 §20 I04: a mission keeps its own engine while the routing dial is on.

The handoff's I04 asks that Missions and Workers coexist with routing: no tool effect runs twice,
and a running engine is not replaced. §17.5 says how, and names the exact seam: ``mission.run`` does
not enter the ordinary ask's bidirectional switch/shadow chain — it is handed back to the mission
delegate with its own trust and bounds, so the local model never silently becomes a mission
executor. §12 point 1 carries the other half of the rule: the absolute deadline belongs to the
*interactive* entry, so a mission budgeted for minutes must not meet the interactive wait. §8.3.3
then says what the local leg's own wait is: the owner's 120 s for an interactive reply and 300 s for
background work nobody bounded, both clamped by whatever the caller did set.

The gap this file closes was named by the row itself: "no test runs a Mission or Worker with routing
on". The router's own tests cover its parts (a task it cannot compare is not shadowed, H04) and the
I01 flow covers an interactive reply end to end, but nothing ran a dispatch through the composed
app — so a mission the dial had moved onto a local engine, which reads no tools, holds no workspace
and can propose no command, would have passed every one of them.

What this file pins, through ``build()`` rather than a manager handed to a test:

* **The preference is real.** Routing is on at dial 0 (local-first) with a verified model bound, and
  the router on the built chain reads exactly that, so what follows is about a live preference and
  not about a feature that happened to be off.
* **The dispatch reaches its own engine, once.** The configured main engine answers the mission, the
  local engine is never asked to run it, and the roster's fallback names the engine it used.
* **The mission keeps its own bounds.** The engine that answers sees the dispatch's deadline and
  budget, not the local wait the router would give an interactive reply.
* **Nothing is measured about it.** No pair is offered, the skip is counted with its reason, and no
  routed ask is recorded, so a mission cannot inflate the API's share of the dial's statistics.
* **No effect runs twice.** The dispatch answers once with the proposal the engine made, and the
  harness that ran it has no workspace tools of its own to run.

Offline: the install runtime is a stand-in that answers the synthetic checks, and both legs are
counting stand-ins, so no socket is opened and no model is downloaded.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap import build
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.core.mission_control.framing import MISSION_ANSWER_SCHEMA, MISSION_FRAMING
from ppma.hyper_agent.ports.ask import Agent, AskAnswer, AskRequest
from ppma.hyper_agent.ports.harness import (
    Budget,
    ContextItem,
    DispatchEnvelope,
    DispatchOutcome,
)
from ppma.hyper_agent.ports.settings import EngineUpdate, RoutingUpdate
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from tests.bootstrap.test_local_flow_end_to_end import _installed, _router_of
from tests.hyper_agent.test_engine_runtime import MemorySecrets

API_URL = "https://api.example.test/v1"
NOW = datetime(2026, 10, 24, 12, 0, tzinfo=UTC)
MISSION_SECONDS = 600
"""Ten minutes: far longer than the interactive bound, which is the point of the deadline test."""


class _MissionLeg:
    """The configured engine: it answers a ``mission.run`` ask with a mission report."""

    def __init__(self, label: str, report: str) -> None:
        self.label = label
        self.report = report
        self.seen: list[AskRequest] = []

    @property
    def name(self) -> str:
        return self.label

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.seen.append(request)
        return AskAnswer(
            text=self.report,
            json={
                "outcome": "completed",
                "report": self.report,
                "evidence": ["one reading the engine read"],
                "proposed": {
                    "commands": [
                        {"target": "health", "type": "health.schedule_ecg", "args": {"n": 3}}
                    ]
                },
            },
            options=None,
            calibrated=False,
            provenance=ModelProvenance(
                adapter=self.label, model=self.label, at=NOW, request_id="dispatch-1"
            ),
            usage=Usage(input_tokens=40, output_tokens=8),
        )


class _LocalLeg:
    """A bound local engine that would answer anything asked of it, and remembers being asked.

    Its answer carries no JSON, so a mission sent here could not even be parsed: that is the
    failure this file exists to make impossible, and ``seen`` is what names it.
    """

    def __init__(self, label: str = "local") -> None:
        self.label = label
        self.seen: list[AskRequest] = []

    @property
    def name(self) -> str:
        return self.label

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.seen.append(request)
        return AskAnswer(
            text="the local model has no tools and no report",
            json=None,
            options=None,
            calibrated=False,
            provenance=ModelProvenance(
                adapter=self.label, model=self.label, at=NOW, request_id=None
            ),
            usage=Usage(input_tokens=2, output_tokens=1),
        )


def _envelope(tmp_path: Path, *, deadline: datetime) -> DispatchEnvelope:
    """One dispatch with a tool scope and a budget of its own, as the Core builds it.

    The framing and the answer shape ride on the envelope because the Core owns both now
    (ADR-0028 decision 4, #763): a harness renders what it is handed and fails the dispatch
    closed without it, so an envelope built without them is not one the Core would send.
    """
    return DispatchEnvelope(
        dispatch_id="d-1",
        goal="Find out whether the night's heart rate is a concern",
        completion_criteria=("a verdict",),
        context=(ContextItem(ref="context", content="HR 110 at 02:14"),),
        # A tool the mission may *propose*, never call (invariant 4): the effect it names is the
        # thing that must not happen twice.
        tool_scope=("health.schedule_ecg",),
        budget=Budget(max_wall_seconds=MISSION_SECONDS, max_tokens=5000),
        deadline=deadline,
        stop_conditions=(),
        workspace=tmp_path,
        # The dispatch is labelled, as a real one is: the engine that runs it must be cleared for
        # what it reads, which is why the app below is built with that clearance (ADR-0033).
        sensitivity=frozenset({"health"}),
        instructions=MISSION_FRAMING,
        answer_schema=MISSION_ANSWER_SCHEMA,
    )


def _local_first(settings: Path, monkeypatch: pytest.MonkeyPatch, api: Agent, local: Agent) -> None:
    """Save the main slot and the switch, then stand in for both legs."""
    manager = EngineManager(path=settings, secrets=MemorySecrets())
    manager.update("main", EngineUpdate(kind="openai", base_url=API_URL, model="api-model"))
    manager.set_routing(RoutingUpdate(enabled=True))
    monkeypatch.setattr(
        EngineManager,
        "_build",
        lambda self, value, secret: api if value["kind"] else None,
    )
    monkeypatch.setattr(EngineManager, "_build_local", lambda self: local)


def test_a_mission_keeps_its_own_engine_while_the_dial_is_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """I04: the dispatch runs on the configured engine, once, with its own bounds."""
    settings, runtime, attached = _installed(tmp_path, monkeypatch)
    assert attached["local"]["model"] == "qwen3:8b", "the bound local model is a verified one"

    api, local = _MissionLeg("api", "the api wrote the report"), _LocalLeg()
    _local_first(settings, monkeypatch, api, local)

    app = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "data",
        engine_secrets=MemorySecrets(),
        engine_settings_path=settings,
        inference="live",
        # The owner has cleared the configured engine for what this mission reads (ADR-0033); the
        # dial is not a clearance and must not be able to make up for one.
        agent_clear=("health",),
    )
    router = _router_of(app.state.core._events._asks._agent)
    view = router._state()
    # The preference under test is live: the feature is on, the dial is at local-first, and there
    # is a bound local engine the dial could have chosen.
    assert view.settings.enabled is True
    assert view.local.deployment_mode == "external"
    assert view.local.base_url == runtime.base_url, "the dial would have had a real engine to pick"

    deadline = datetime.now(UTC) + timedelta(seconds=MISSION_SECONDS)
    envelope = _envelope(tmp_path, deadline=deadline)
    result = asyncio.run(app.state.runtime._harness.run(envelope))

    # Stage 1: the mission answered on its own engine, and that engine is named on the result.
    assert result.outcome is DispatchOutcome.COMPLETED
    assert result.report == "the api wrote the report"
    assert result.engine == "openai@main:api-model", (
        "the fallback run names the engine that actually answered (#1054), and it is the "
        "configured main slot -- not a CLI, and not the local model"
    )

    # Stage 2: the local engine was never asked to execute a mission (§17.5).
    assert local.seen == [], "the local model has no tools, so it is never a mission executor"
    assert len(api.seen) == 1, "one dispatch, one ask: nothing is replayed for the sample either"

    # Stage 3: the ask carried the dispatch's own bounds, not the interactive ones (§12 point 1).
    mission = api.seen[0]
    assert mission.task == "mission.run"
    assert mission.instructions.startswith(MISSION_FRAMING), (
        "the framing the engine read is the Core's, carried through the routing layer rather than "
        "written by a harness (ADR-0028 decision 4)"
    )
    assert mission.deadline == envelope.deadline, "the mission keeps the deadline it was given"
    assert mission.budget.max_seconds is not None
    # The call policy trims the per-attempt cap by the seconds that really passed while the ask
    # travelled, so this is a bound rather than an equality: what matters is that the mission kept
    # its own ten-minute budget instead of being cut to the local wait (§8.3.3).
    assert mission.budget.max_seconds > MISSION_SECONDS - 5.0, "and the budget it was given"

    # Stage 4: nothing was measured about it. §8.3.4 cancels the local/API comparison in both
    # states, so there is no store that could tell this task apart by a skip: the routed counters
    # below are the whole record, and no routed ask inflates them.
    assert not hasattr(router, "_shadow"), "no comparison store is wired in either state"
    counts = router._stats.snapshot() if router._stats is not None else None
    assert counts is not None
    assert (counts.asks, counts.switched, counts.failed) == (0, 0, 0), (
        "a mission is not a routed ask, so it cannot count towards either engine's share"
    )

    # Stage 5: one answer, one proposal, and no effect of the mission's own was run twice.
    assert result.artifacts == (), "the ask harness has no workspace tools to run"
    proposed: dict[str, Any] = result.proposed_delta
    assert [command["type"] for command in proposed["commands"]] == ["health.schedule_ecg"]
    assert result.evidence == ("one reading the engine read",), (
        "the one reading the mission made travelled once: nothing was replayed to build it a "
        "second answer, so no tool effect and no reading is duplicated"
    )
