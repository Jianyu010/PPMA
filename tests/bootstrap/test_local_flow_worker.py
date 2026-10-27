"""#773 §20 I04: a Worker's mission keeps the engine its transcript ran on.

The handoff's I04 asks that Missions and Workers coexist with routing: no tool effect runs twice,
and a running engine is not replaced. The Mission half is next door (``test_local_flow_mission.py``)
and covers a fresh dispatch. This file is the half the row's own wording named — "no test runs a
Mission or Worker with routing on" — for the case that has a checkpoint behind it: a dispatch that
resumes a Worker's transcript.

A Worker makes those two rules sharper than a fresh mission does.

* **It has an engine of its own.** ADR-0041 point 7 keeps the engine and model the Worker's last
  mission ran on, so the transcript's prefix cache still hits. A dial at 0 (local-first) may not
  re-pin that mission onto the local model — which reads no tools, holds no workspace and can
  propose no command — and it may not re-pin it onto the other configured API slot either: both
  would be replacing a running engine, and either one silently restarts what the Worker remembers.
* **It has a transcript.** The messages the Core kept must reach the answering engine verbatim, in
  order, with their own labels, under the mission's bounds — a mission resumes, it does not restart.
* **It has a checkpoint to write.** The result names the engine, model and trust generation the
  Worker's partition records (ADR-0041 point 7). The Core compares those; an unchanged pair is "same
  engine, same generation", while a different engine is a ``model`` reset that discards the very
  transcript this test replays.

What this file pins, through ``build()`` rather than a manager handed to a test:

* **The preference is real.** Workers are on (`PPMA_WORKERS` at its default), routing is on at dial
  0 (local-first) with a verified model bound, and two API slots are checked in, so the local engine
  is a target the dial could have chosen and the *other* API slot is one the roster could have
  picked on its own.
* **The Worker's own engine answers, once.** The slot the partition records answers the mission,
  the main slot and the local model are never asked, and the run is not replayed anywhere.
* **The transcript arrives.** The ask carries the Worker's messages as its history, in order, with
  each message's labels, and the mission's own deadline and budget rather than the interactive
  slices.
* **The dial never sees it.** This path reaches the slot's agent directly — the router sits on the
  fallback leg — so there is not even a skip to count, and no routed ask to inflate either engine's
  share.
* **No effect runs twice.** The dispatch answers once with the proposal the engine made, and the
  result carries the words the Worker's next checkpoint would keep.

And the failure half: a Worker's engine that fails ends the mission. The local model — installed,
bound, and preferred by the dial — is never asked to finish, rewrite or retry it.

Offline: the install runtime is a stand-in that answers the synthetic checks, and every leg is a
counting stand-in, so no socket is opened and no model is downloaded.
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
from ppma.core.surface.entry import EventSource
from ppma.core.workers import (
    MessageKind,
    Partition,
    TranscriptMessage,
    WorkerRecord,
    WorkerStatus,
    parse_worker,
    worker_delta,
)
from ppma.core.workers.replay import history
from ppma.core.workers.route import preference
from ppma.hyper_agent.adapters.agents.shadow_pairs import ShadowPairs
from ppma.hyper_agent.ports.ask import Agent, AskAnswer, AskRequest
from ppma.hyper_agent.ports.errors import PermanentInferenceError
from ppma.hyper_agent.ports.harness import (
    Budget,
    ContextItem,
    DispatchEnvelope,
    DispatchOutcome,
)
from ppma.hyper_agent.ports.settings import (
    DispatchCheckIn,
    EngineUpdate,
    RoutingUpdate,
    ShadowUpdate,
    Slot,
    TrustUpdate,
)
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from ppma.missions.worker import run_dispatch
from ppma_contracts.flow import Sensitivity
from tests.bootstrap.test_local_flow_end_to_end import _installed, _router_of
from tests.hyper_agent.test_engine_runtime import MemorySecrets

API_URL = "https://api.example.test/v1"
SECOND_URL = "https://second.example.test/v1"
NOW = datetime(2026, 10, 24, 12, 0, tzinfo=UTC)
MISSION_SECONDS = 600
"""Ten minutes: far longer than the interactive bound, which is the point of the deadline check."""
SPACE = "me"

WORKER_SLOT: Slot = "system1"
"""The slot the Worker's last mission ran on. Not ``main``: the app's own ask chain is ``main``, so
a dispatch that lost its preference would land somewhere this test can see."""
WORKER_MODEL = "system-model"
WORKER_ENGINE = f"openai@{WORKER_SLOT}:{WORKER_MODEL}"


class _ApiLeg:
    """One configured API slot: it answers a ``mission.run`` ask with a mission report, or fails.

    The failure is permanent on purpose: a transient one is retried on that same engine by the call
    policy, which is a different rule (and would sleep through its backoff here). What this file
    asks is whether the mission moves to *another* engine, and a failure a retry cannot fix is the
    moment that would happen if anything were going to.
    """

    def __init__(self, label: str, report: str, *, fails: bool = False) -> None:
        self.label = label
        self.report = report
        self.fails = fails
        self.seen: list[AskRequest] = []

    @property
    def name(self) -> str:
        return self.label

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.seen.append(request)
        if self.fails:
            raise PermanentInferenceError("the engine could not read the transcript")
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
                "report_for_worker": "Read the night window; two spikes, one worth an ECG.",
                "handoff_note": "Next: compare the two spikes against the last week.",
                "handoff_applied": True,
            },
            options=None,
            calibrated=False,
            provenance=ModelProvenance(
                adapter=self.label, model=self.label, at=NOW, request_id="dispatch-2"
            ),
            usage=Usage(input_tokens=60, output_tokens=12),
        )


class _LocalLeg:
    """The dial's local engine: it would answer anything asked of it, and remembers being asked.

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


def _transcript() -> tuple[TranscriptMessage, ...]:
    """The messages a Worker holds after one mission on it, reviewed and accepted (#916)."""
    labels = (Sensitivity.HEALTH,)
    return (
        TranscriptMessage(
            kind=MessageKind.BASE,
            text="Base: the linked entries and one hop — HR 110 at 02:14 was flagged twice.",
            labels=labels,
            sources=(EventSource(app="code", type="code.issue_opened"),),
        ),
        TranscriptMessage(
            kind=MessageKind.INPUT,
            text="Decide whether last night's heart rate needs an ECG.",
            labels=labels,
        ),
        TranscriptMessage(
            kind=MessageKind.REPORT,
            text="Read the night window; the two spikes are 40 minutes apart.",
            labels=labels,
        ),
        TranscriptMessage(kind=MessageKind.VERDICT, text="accepted", labels=labels),
    )


def _worker(generation: int) -> WorkerRecord:
    """A live Worker whose last mission ran on ``WORKER_ENGINE`` at ``generation``."""
    return WorkerRecord(
        key="entry:g1",
        partition=Partition(
            space=SPACE,
            labels=(Sensitivity.HEALTH,),
            engine=WORKER_ENGINE,
            model=WORKER_MODEL,
            tool_scope=("health.schedule_ecg",),
            trust_generation=generation,
        ),
        transcript=_transcript(),
        watermark=2,
        status=WorkerStatus.IDLE,
        created_at=NOW,
        last_input_at=NOW,
        missions=1,
    )


def _envelope(worker: WorkerRecord, tmp_path: Path, *, deadline: datetime) -> DispatchEnvelope:
    """One dispatch as the Core builds it for the Worker it runs on.

    The record makes the round trip the Core's own state does (``worker_delta`` writes it,
    ``parse_worker`` reads it back), and the transcript reaches the envelope the way
    ``DispatchRunner._transcript`` hands it over (``core/workers/replay.history``, one message per
    stored message), and the framing and answer shape are the Core's, carried on the envelope as
    every dispatch now does (ADR-0028 decision 4, #763).
    """
    record = parse_worker(worker_delta(worker).value)
    assert record.transcript == worker.transcript, "the stored transcript survives the round trip"
    engine, generation = preference(record.partition)
    return DispatchEnvelope(
        dispatch_id="d-worker-1",
        goal="Decide whether last night's heart rate needs an ECG",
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
        # what it reads, which is why both slots below are pinned for it (ADR-0033).
        sensitivity=frozenset({Sensitivity.HEALTH.value}),
        transcript=tuple(history(message) for message in record.transcript),
        preferred_engine=engine,
        preferred_trust_generation=generation,
        instructions=MISSION_FRAMING,
        answer_schema=MISSION_ANSWER_SCHEMA,
    )


def _on_the_dial(
    settings: Path,
    monkeypatch: pytest.MonkeyPatch,
    main: Agent,
    worker: Agent,
    local: Agent,
) -> EngineManager:
    """Save two API slots, the dial at 0, the shadow switch and both check-ins.

    ``main`` is the app's own agent chain; ``worker`` is the slot the Worker's last mission ran on.
    Both are checked in, so the roster has a real choice to make and the partition's preference is
    the only thing that can point it at ``worker``.
    """
    manager = EngineManager(path=settings, secrets=MemorySecrets())
    manager.update("main", EngineUpdate(kind="openai", base_url=API_URL, model="api-model"))
    manager.update(
        WORKER_SLOT, EngineUpdate(kind="openai", base_url=SECOND_URL, model=WORKER_MODEL)
    )
    for slot in ("main", WORKER_SLOT):
        # The owner's clearance for what this dispatch reads (ADR-0033): the dial is not one.
        manager.set_trust(slot, TrustUpdate(trust="cloud", cleared=["health"]))
    manager.set_routing(
        RoutingUpdate(enabled=True, strictness=0, shadow=ShadowUpdate(enabled=True))
    )
    for slot in ("main", WORKER_SLOT):
        manager.set_dispatch(slot, DispatchCheckIn(checked_in=True))
    by_url = {API_URL: main, SECOND_URL: worker}
    monkeypatch.setattr(
        EngineManager,
        "_build",
        lambda self, value, secret: by_url.get(value.get("base_url")),
    )
    monkeypatch.setattr(EngineManager, "_build_local", lambda self: local)
    return manager


def _composed(settings: Path, tmp_path: Path) -> Any:
    """The app, as the owner runs it, with Workers at their default (on)."""
    return build(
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


def test_a_worker_mission_keeps_the_engine_its_transcript_ran_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """I04: the resume runs on the Worker's engine, once, and the dial never sees it."""
    monkeypatch.delenv("PPMA_WORKERS", raising=False)  # the default: on
    settings, runtime, attached = _installed(tmp_path, monkeypatch)
    assert attached["local"]["model"] == "qwen3:8b", "the bound local model is a verified one"

    api, worker_leg = (
        _ApiLeg("api", "the api wrote the report"),
        _ApiLeg("worker", "the worker's engine wrote the report"),
    )
    local = _LocalLeg()
    manager = _on_the_dial(settings, monkeypatch, api, worker_leg, local)

    # The generation the roster reports for the Worker's slot is the one the partition records, so
    # the "keep it" test below is about the pin the owner really saved and not about a number this
    # file chose. Read before the app is built, from the same candidate list a dispatch reads.
    generation = {
        item.id: item.trust.generation for item in asyncio.run(manager.dispatch_candidates())
    }
    worker = _worker(generation[WORKER_SLOT])

    app = _composed(settings, tmp_path)
    router = _router_of(app.state.core._events._asks._agent)
    view = router._state()
    # The preference under test is live: the feature is on, the dial is at local-first, and there
    # is a bound local engine the dial could have chosen.
    assert (view.settings.enabled, view.settings.strictness) == (True, 0)
    assert view.local.deployment_mode == "external"
    assert view.local.base_url == runtime.base_url, "the dial would have had a real engine to pick"
    # And Workers are on, which is the switch the row's own wording names: the composed app reads
    # it (the same block ``/_local/status`` serves), so this is the product's setting, not a stub.
    workers = asyncio.run(app.state.local.workers.snapshot(SPACE, None))
    assert workers["enabled"] is True, "the app under test has Workers on"

    deadline = datetime.now(UTC) + timedelta(seconds=MISSION_SECONDS)
    envelope = _envelope(worker, tmp_path, deadline=deadline)
    assert envelope.preferred_engine == WORKER_ENGINE, "the partition names the Worker's engine"
    result = asyncio.run(app.state.runtime._harness.run(envelope))

    # Stage 1: the Worker's own engine answered, and the result names the pair its partition keeps.
    assert result.outcome is DispatchOutcome.COMPLETED
    assert result.report == "the worker's engine wrote the report"
    assert result.engine == WORKER_ENGINE, (
        "ADR-0041 point 7 keeps the engine the Worker's last mission ran on, and the dial at 0 may "
        "not re-pin this mission onto the local model or onto the other configured slot"
    )
    assert (result.model, result.trust_generation) == (WORKER_MODEL, generation[WORKER_SLOT]), (
        "the Core compares exactly this pair: same engine and same generation is not a reset"
    )

    # Stage 2: nothing else was asked. One dispatch, one ask, on one engine.
    assert len(worker_leg.seen) == 1, "one dispatch, one ask: the mission is not replayed"
    assert api.seen == [], "the main slot is the app's own chain; it did not answer this mission"
    assert local.seen == [], "the local model has no tools, so it is never a mission executor"

    # Stage 3: the transcript reached that engine, verbatim and in order, under its own bounds.
    mission = worker_leg.seen[0]
    assert mission.task == "mission.run"
    assert mission.instructions.startswith(MISSION_FRAMING), (
        "the resume reads the Core's framing too: a Worker's transcript is prefixed by the same "
        "framing as a fresh mission, not by one an adapter invented (ADR-0028 decision 4)"
    )
    assert mission.history == envelope.transcript, (
        "each stored message is replayed as its own message, unchanged: one changed byte ends the "
        "prefix cache hit at that message (ADR-0041 point 9)"
    )
    assert [message.text for message in mission.history] == [
        message.text for message in worker.transcript
    ]
    assert mission.history[0].sensitivity == frozenset({Sensitivity.HEALTH.value}), (
        "a message keeps its own labels, so clearance covers the whole transcript per ask"
    )
    assert mission.deadline == envelope.deadline, "the mission keeps the deadline it was given"
    assert mission.budget.max_seconds is not None
    # The call policy trims the per-attempt cap by the seconds that really passed while the ask
    # travelled, so this is a bound rather than an equality: what matters is that the mission kept
    # its own ten-minute budget instead of being cut to the fifteen-second interactive slice.
    assert mission.budget.max_seconds > MISSION_SECONDS - 5.0, "and the budget it was given"

    # Stage 4: the dial never saw it, which is a different shape of "left alone" than the Mission
    # half records. A checked-in slot is asked through its own agent, so the router — which sits on
    # the fallback leg — is not in this chain at all: there is no pair and not even a skip to count,
    # and no routed ask can inflate either engine's share of the statistics.
    store = router._shadow
    assert isinstance(store, ShadowPairs), "the built chain carries the store it was told to"
    counts = store.counts()
    assert (counts.stored, counts.answered, dict(counts.skips)) == (0, 0, {}), (
        "the roster path never offers a pair, so nothing is drawn, skipped or measured"
    )
    stats = router._stats.snapshot() if router._stats is not None else None
    assert stats is not None
    assert (stats.asks, stats.switched, stats.failed) == (0, 0, 0)

    # Stage 5: one answer, one proposal, no effect run twice, and the words the Worker keeps next.
    assert result.artifacts == (), "the ask harness has no workspace tools to run"
    proposed: dict[str, Any] = result.proposed_delta
    assert [command["type"] for command in proposed["commands"]] == ["health.schedule_ecg"]
    assert result.evidence == ("one reading the engine read",), (
        "the one reading the mission made travelled once: nothing was replayed to build it a "
        "second answer, so no tool effect and no reading is duplicated"
    )
    assert result.report_for_worker == ("Read the night window; two spikes, one worth an ECG."), (
        "the next mission's checkpoint is a proposal for the Core, not a committed message"
    )
    assert result.handoff_applied is True, "the Worker's own transcript applied to this task"


def test_a_failing_worker_mission_is_not_finished_on_the_local_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """I04: an engine that fails is not replaced, so the local model is never asked to finish it."""
    monkeypatch.delenv("PPMA_WORKERS", raising=False)  # the default: on
    settings, _runtime, _attached = _installed(tmp_path, monkeypatch)

    api = _ApiLeg("api", "the api wrote the report")
    failing = _ApiLeg("worker", "never arrives", fails=True)
    local = _LocalLeg()
    manager = _on_the_dial(settings, monkeypatch, api, failing, local)
    generation = {
        item.id: item.trust.generation for item in asyncio.run(manager.dispatch_candidates())
    }
    app = _composed(settings, tmp_path)
    router = _router_of(app.state.core._events._asks._agent)

    deadline = datetime.now(UTC) + timedelta(seconds=MISSION_SECONDS)
    envelope = _envelope(_worker(generation[WORKER_SLOT]), tmp_path, deadline=deadline)
    # The runtime's own run: a harness answer that failed becomes a staged failure the Core
    # reviews, never a second attempt anywhere (``missions/worker.run_dispatch``).
    staged = asyncio.run(run_dispatch(app.state.runtime._harness, envelope))

    # Stage 1: the mission ends failed, and the record still names where it failed.
    assert staged.outcome is DispatchOutcome.FAILED
    assert "PermanentInferenceError" in staged.log, "the failure the engine reported is kept"
    assert staged.proposed_delta is None, "a failed mission proposes nothing to commit"
    assert staged.evidence == ()
    assert staged.engine == WORKER_ENGINE, (
        "the staged failure names the engine that failed, so the Core counts the switch instead of "
        "leaving the Worker thinking its last engine is still the one answering (#1054)"
    )

    # Stage 2: exactly one attempt, on the Worker's engine, and no other engine finishes the work.
    assert len(failing.seen) == 1, "one ask, and no retry on that engine: the failure is permanent"
    assert api.seen == [], "nor handed to the main slot, which is the roster's fallback"
    assert local.seen == [], (
        "the dial at 0 has a bound, verified local model and still may not take this mission over: "
        "a mission that ran on an engine is not replayed on another one (§17.5)"
    )

    # Stage 3: nothing about it was measured either.
    store = router._shadow
    assert isinstance(store, ShadowPairs)
    counts = store.counts()
    assert (counts.stored, counts.answered, dict(counts.skips)) == (0, 0, {}), (
        "a failed mission is not a pair, a sample or a skip: the dial never saw this task"
    )
