"""Integration tests for ``ppma.runtime.service`` — the full Runtime object graph.

These wire the real Core over the (scripted) fake agent and in-memory stores and drive the
doorbell, delivery and converse paths end to end through the production Runtime → Core → commit
path: a correction lands in ``about_me``, a request is acknowledged, a dispatch runs its whole
lifecycle, a converse turn streams, an issued command's expiry fires, and ``stop`` is prompt.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import anyio
import pytest

from ppma.common.profiling import ProfilingWiring, UsageSource
from ppma.core.core import Handled, ResumedDispatch
from ppma.core.expiry import ExpiryPolicy
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.hyper_agent.ports.harness import DispatchEnvelope, DispatchResult
from ppma.missions.sandbox import Sandbox
from ppma.runtime.service import Runtime
from ppma_contracts.converse import ConverseDelta, ConverseDone, ConverseRequest
from ppma_contracts.ingest import MessageBatch
from ppma_contracts.manifest import AppManifest
from ppma_contracts.standard import PPMA_DISPATCH_UPDATED, PPMA_MEMORY_UPDATED, UI_NOTIFY
from tests.api import system_helpers as v0
from tests.missions.test_profiling import RecordingProfiler
from tests.runtime import helpers
from tests.runtime.manual_clock import ManualClock

_SPACE = "space1"


class _SlowHarness:
    """A harness whose ``run`` never finishes, to hold a dispatch in flight during ``stop``."""

    def __init__(self) -> None:
        self.started = asyncio.Event()

    @property
    def name(self) -> str:
        return "slow"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        self.started.set()
        await asyncio.sleep(3600)
        raise AssertionError("the slow harness must be cancelled by stop()")


def _manifest() -> AppManifest:
    return AppManifest(app="notes", version="1.0.0", display_name="Notes")


def _dispatch_then_brief(deadline: str | None = None) -> list[Any]:
    """A ``command.decide`` script: first a dispatch, then a brief once its report is in."""

    def dispatch(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            dispatch={
                "goal": "Explore quantum dots",
                "context": "",
                "tools": [],
                "about": v0.external_ids(request)[:1],
                "deadline": deadline,
            },
            review="A mission explores it.",
        )

    def brief(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            [
                {
                    "target": "notes",
                    "type": "ui.deliver_brief",
                    "args": {"title": "Explore: quantum dots", "body_markdown": "Found: ..."},
                    "about": v0.external_ids(request)[:1],
                    "confidence": 0.9,
                    "reason": "deliver the mission's report",
                    "expires_at": None,
                }
            ],
            review="The mission reported; deliver its brief.",
        )

    return [dispatch, brief, v0.SILENT_DECIDE]


@pytest.mark.anyio
async def test_user_correction_commits_a_statement_and_delivers_memory_updated(
    tmp_path: Path,
) -> None:
    built = helpers.build_runtime(tmp_path)
    await built.runtime.start()
    try:
        stream = built.runtime.delivery.stream(_SPACE, "notes")
        await built.runtime.doorbell.ingest(
            _SPACE,
            MessageBatch(
                messages=[
                    helpers.event(_SPACE, "user.correction", payload={"text": "prefers mornings"})
                ]
            ),
        )
        entries = await helpers.collect_until(
            stream, lambda entry: entry.message.type == PPMA_MEMORY_UPDATED
        )
        assert [entry.message.type for entry in entries] == [PPMA_MEMORY_UPDATED]
        view = await built.views.memory_view(_SPACE, "about_me")
        assert view is not None
        assert [statement.text for statement in view.statements] == ["prefers mornings"]
        assert all(statement.origin.value == "user" for statement in view.statements)
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_request_with_manifest_delivers_a_notify_command(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    built = helpers.build_runtime(tmp_path)
    await built.core.register_manifest(_manifest())
    await built.runtime.start()
    try:
        stream = built.runtime.delivery.stream(_SPACE, "notes")
        user_event = helpers.event(_SPACE, "user.request", payload={"text": "remind me"})
        with caplog.at_level(logging.INFO, logger="ppma.core.asking"):
            await built.runtime.doorbell.ingest(_SPACE, MessageBatch(messages=[user_event]))
            entries = await helpers.collect_until(
                stream, lambda entry: entry.message.type == UI_NOTIFY
            )
        command = entries[-1].message
        assert command.type == UI_NOTIFY
        assert command.target == "notes"  # the core acknowledgement answers the requesting app
        assert command.confidence == 0.5  # calibrated by the default calibrator, never raw
        assert command.decision_id is not None
        assert command.rationale is not None
        assert "core rule 2" in command.rationale  # the Core's acknowledgement, not the agent's
        trace = sha256(str(user_event.id).encode("utf-8")).hexdigest()[:16]
        ask_logs = [r.getMessage() for r in caplog.records if r.name == "ppma.core.asking"]
        assert any("task=ingest.intake" in line and f"token={trace}" in line for line in ask_logs)
        assert any("task=command.decide" in line and "token=none" in line for line in ask_logs)
        assert not any(str(user_event.id) in line for line in ask_logs)
        explanation = await built.views.explanation(_SPACE, command.decision_id)
        assert explanation is not None
        assert explanation.rationale
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_request_without_manifest_drops_the_command_but_stays_explainable(
    tmp_path: Path,
) -> None:
    built = helpers.build_runtime(tmp_path)
    await built.runtime.start()
    try:
        message = helpers.event(_SPACE, "user.request", payload={"text": "remind me"})
        await built.runtime.doorbell.ingest(_SPACE, MessageBatch(messages=[message]))
        await helpers.await_decisions(built.state, _SPACE)

        async def unmet_wake() -> Any:
            for record in await built.state.list(_SPACE, prefix="decisions/"):
                if not str(record.value.get("trigger", "")).startswith("surface:"):
                    continue
                explanation = await built.views.explanation(
                    _SPACE, record.key.removeprefix("decisions/")
                )
                if explanation is not None and any(
                    item.kind == "unmet" for item in explanation.basis
                ):
                    return explanation
            return None

        with anyio.fail_after(5.0):
            while (explanation := await unmet_wake()) is None:
                await anyio.sleep(0.01)
        # the acknowledgement could not issue: no app `notes` is registered (an unmet capability)
        unmet = next(item for item in explanation.basis if item.kind == "unmet")
        assert "no app 'notes' is registered" in f"{unmet.ref} {unmet.note}"
        ledger_entries = list(await built.ledger.read(_SPACE, after=0, limit=100))
        assert not any(entry.message.type == UI_NOTIFY for entry in ledger_entries)
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_explore_request_runs_the_dispatch_lifecycle_and_delivers_a_brief(
    tmp_path: Path,
) -> None:
    built = helpers.build_runtime(
        tmp_path, agent=helpers.fake_agent({"command.decide": _dispatch_then_brief()})
    )
    await built.core.register_manifest(_manifest())
    await built.runtime.start()
    try:
        stream = built.runtime.delivery.stream(_SPACE, "notes")
        await built.runtime.doorbell.ingest(
            _SPACE,
            MessageBatch(
                messages=[
                    helpers.event(_SPACE, "user.request", payload={"text": "explore: quantum dots"})
                ]
            ),
        )
        entries = await helpers.collect_until(
            stream, lambda entry: entry.message.type == "ui.deliver_brief"
        )
        statuses = [
            entry.message.payload["status"]
            for entry in entries
            if entry.message.type == PPMA_DISPATCH_UPDATED
        ]
        assert statuses == ["queued", "running", "reviewing", "completed"]
        briefs = [entry for entry in entries if entry.message.type == "ui.deliver_brief"]
        assert len(briefs) == 1
        assert briefs[0].message.target == "notes"
        assert briefs[0].message.confidence == 0.5
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_dispatch_opens_its_own_root_even_from_inside_a_live_lane_trace(
    tmp_path: Path,
) -> None:
    """A dispatch is its own finite root, and the run inside it is profiled (#1530 §6.4, §9).

    The lane opens a ``runtime.accept`` trace for the item that started the dispatch, and the
    dispatch task is created while that trace is still live. The dispatch must still be a root:
    a joined trace emits no ``trace_start``, so every span of a long run would be dropped. The
    run itself must reach the worker, which is the only place the Missions spans are emitted.
    """
    profiler = RecordingProfiler()
    built = helpers.build_runtime(
        tmp_path,
        agent=helpers.fake_agent({"command.decide": _dispatch_then_brief()}),
        profiling=ProfilingWiring(profiler=profiler),
    )
    await built.core.register_manifest(_manifest())
    await built.runtime.start()
    try:
        stream = built.runtime.delivery.stream(_SPACE, "notes")
        await built.runtime.doorbell.ingest(
            _SPACE,
            MessageBatch(
                messages=[
                    helpers.event(_SPACE, "user.request", payload={"text": "explore: quantum dots"})
                ]
            ),
        )
        await helpers.collect_until(stream, lambda entry: entry.message.type == "ui.deliver_brief")
    finally:
        await built.runtime.stop()

    dispatch = profiler.root("dispatch.run")
    assert dispatch.root is True, "a dispatch must not join the trace of the item that caused it"
    assert dispatch.recovered is False, "a live trigger asked for this run"
    assert dispatch.linked is not None, "the cause is linked, not inherited"
    assert dispatch.closed is True
    inside = {span.name for span in profiler.spans if span.trace_id == dispatch.trace_id}
    assert {"missions.harness", "missions.artifact_check"} <= inside
    aggregates = [atom for atom in profiler.usage if atom.source is UsageSource.EXTERNAL_AGGREGATE]
    assert len(aggregates) == 1, "one opaque run reports one aggregate atom, never a total twice"
    assert aggregates[0].calls == 1


@pytest.mark.anyio
async def test_a_dispatch_root_is_not_joined_to_the_live_trace_that_caused_it(
    tmp_path: Path,
) -> None:
    """The dispatch root opens even while the accept trace that caused it is still live.

    The lane opens a ``runtime.accept`` trace and the dispatch task is created inside it, so the
    inherited context names a live collected trace. ``Profiler.trace`` folds that into a nested
    scope and emits no ``trace_start``; a run of hours would record nothing at all (#1530 §6.4).
    """
    profiler = RecordingProfiler()
    built = helpers.build_runtime(tmp_path, profiling=ProfilingWiring(profiler=profiler))
    seen: list[Any] = []

    class _Runner:
        async def start_dispatch(self, space: str, decision: Any, dispatch_id: str) -> None:
            seen.append(profiler.capture())

    built.runtime._dispatches = _Runner()  # type: ignore[assignment]  # the run itself is tested below
    queued = cast(
        Handled,
        SimpleNamespace(dispatch_id="01JBQ8Z0K3M4N5P6Q7R8S9T0VW", decision=None),
    )
    with profiler.trace("runtime.accept", trigger_token="cause"):
        cause = profiler.capture()
        await built.runtime._start_dispatch(_SPACE, queued, cause)

    dispatch = profiler.root("dispatch.run")
    assert dispatch.root is True, "a dispatch must not join the trace of the item that caused it"
    assert dispatch.recovered is False, "a live trigger asked for this run"
    assert dispatch.linked is not None
    assert cause is not None
    assert dispatch.linked.trace_id == cause.trace_id
    assert len(seen) == 1
    assert seen[0] is not None
    assert seen[0].trace_id == dispatch.trace_id, "the run must happen inside the dispatch root"


@pytest.mark.anyio
async def test_a_resumed_dispatch_runs_in_a_root_of_its_own(tmp_path: Path) -> None:
    """A restart left no trace to join, so the rerun opens a root linked to nothing (§6.4, #171)."""
    profiler = RecordingProfiler()
    built = helpers.build_runtime(tmp_path, profiling=ProfilingWiring(profiler=profiler))
    seen: list[Any] = []

    class _Runner:
        async def resume_dispatch(self, resumed: Any) -> None:
            seen.append(profiler.capture())

    built.runtime._dispatches = _Runner()  # type: ignore[assignment]  # the run itself is tested below
    resumed = cast(ResumedDispatch, SimpleNamespace(space=_SPACE, dispatch_id="01J"))
    await built.runtime._resume_dispatch(resumed)

    dispatch = profiler.root("dispatch.run")
    assert dispatch.root is True
    assert dispatch.linked is None, "nothing in the old process survives to link to"
    assert dispatch.recovered is True, "the ledger, not a request, asked for this run (F20)"
    assert len(seen) == 1
    assert seen[0] is not None
    assert seen[0].trace_id == dispatch.trace_id


@pytest.mark.anyio
async def test_an_accepted_trigger_records_what_started_it(tmp_path: Path) -> None:
    """#1838/#1839: an accept root names its trigger's kind, and a wake counts what it coalesced.

    A reader of ``profile.jsonl`` could not tell why a trace existed: the wakes recorded no token,
    and no trace said which kind of trigger opened it. The kind is now recorded for every trigger,
    and a wake also records how many changes it stands for — a count, never the cause ids, which
    name the owner's events.
    """
    profiler = RecordingProfiler()
    built = helpers.build_runtime(tmp_path, profiling=ProfilingWiring(profiler=profiler))
    await built.runtime.start()
    try:
        await built.runtime.doorbell.ingest(
            _SPACE,
            MessageBatch(
                messages=[helpers.event(_SPACE, "user.request", payload={"text": "hello"})]
            ),
        )
        assert await built.runtime.settle(10.0)
    finally:
        await built.runtime.stop()

    accepts = [trace for trace in profiler.traces if trace.kind == "runtime.accept"]
    by_kind = {trace.trigger_kind: trace for trace in accepts}
    assert "event" in by_kind, "the ingest names the app event that started it"
    wake = by_kind.get("surface_change")
    assert wake is not None, "the committed surface change opened its own wake"
    assert wake.cause_count is not None, "a wake always says how many changes it coalesced"
    assert wake.cause_count >= 1
    assert by_kind["event"].cause_count is None, "only a wake coalesces changes"


@pytest.mark.anyio
async def test_converse_streams_deltas_that_join_to_the_reply(tmp_path: Path) -> None:
    built = helpers.build_runtime(
        tmp_path, agent=helpers.fake_agent({"converse.reply": "fake: hello world"})
    )
    await built.runtime.start()
    try:
        request = ConverseRequest(app="notes", text="hello world")
        frames = []
        async for frame in built.runtime.converse(_SPACE, request):
            frames.append(frame)
        deltas = [frame for frame in frames if isinstance(frame, ConverseDelta)]
        assert "".join(delta.text for delta in deltas) == "fake: hello world"
        done = frames[-1]
        assert isinstance(done, ConverseDone)
        assert done.correlation_id is not None
        explanation = await built.views.explanation(_SPACE, done.decision_id)
        assert explanation is not None
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_the_converse_reply_carries_no_deadline_of_the_runtimes_making(
    tmp_path: Path,
) -> None:
    """§8.3.3: the runtime stamps no reply deadline; the engines' own bounds decide.

    The runtime used to stamp one absolute instant here (120 s from arrival) and every leg was
    measured against it, which is how the API ended up with a fixed slice. The ask carries no
    deadline now — that is "no caller deadline", not "no bound": the router's local wait bounds the
    local leg and each engine's own budget bounds its call. Nothing else in the ask changes.
    """
    arrived = datetime(2026, 10, 23, 9, 0, tzinfo=UTC)

    def frozen() -> datetime:
        """A clock that does not move, so anything derived from arrival would be exact."""
        return arrived

    built = helpers.build_runtime(
        tmp_path, agent=helpers.fake_agent({"converse.reply": "hi"}, clock=frozen), clock=frozen
    )
    await built.runtime.start()
    try:
        request = ConverseRequest(app="notes", text="hello")
        async for _ in built.runtime.converse(_SPACE, request):
            pass
        (ask,) = [r for r in built.agent.requests if r.task == "converse.reply"]
        assert ask.deadline is None, "the runtime adds no fixed reply bound (§8.3.3)"
        assert ask.budget.max_seconds is None, "and no budget of its own either"
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_converse_reply_names_the_space_it_was_asked_in(tmp_path: Path) -> None:
    """#773 §20 A06 (§18.3): the turn's space rides on the ask, so its pair is that space's sample.

    Nothing renders the field — it is routing metadata, not prompt material — but it is the only
    way the shadow store and its profile can keep one space's private samples out of another's,
    which §18.3 requires. A turn in a second space names the second space, not the first, and a
    turn in the same space keeps naming it.
    """
    built = helpers.build_runtime(tmp_path)
    await built.runtime.start()
    try:
        for space in (_SPACE, "space2", _SPACE):
            request = ConverseRequest(app="notes", text="hello")
            async for _ in built.runtime.converse(space, request):
                pass
        spaces = [r.space for r in built.agent.requests if r.task == "converse.reply"]
        assert spaces == [_SPACE, "space2", _SPACE]
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_converse_without_correlation_id_threads_one_through_the_turn(
    tmp_path: Path,
) -> None:
    built = helpers.build_runtime(tmp_path)
    await built.runtime.start()
    try:
        request = ConverseRequest(app="notes", text="thread me")
        frames: list[object] = []
        async for frame in built.runtime.converse(_SPACE, request):
            frames.append(frame)
        done = frames[-1]
        assert isinstance(done, ConverseDone)
        correlation_id = done.correlation_id
        assert correlation_id is not None
        entries = list(await built.ledger.read(_SPACE, after=0, limit=100))
        turns = [entry for entry in entries if entry.message.type == "converse.turn"]
        assert [turn.message.payload["role"] for turn in turns] == ["user", "assistant"]
        assert all(turn.message.correlation_id == correlation_id for turn in turns)
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_converse_answers_in_the_language_of_the_turn(tmp_path: Path) -> None:
    """#931: a converse turn's framing carries the reply's language — here a Traditional
    Chinese turn — whatever language the surface and the guide are written in."""
    agent = helpers.fake_agent({"converse.reply": "好的。"})
    built = helpers.build_runtime(tmp_path, agent=agent)
    await built.runtime.start()
    try:
        request = ConverseRequest(app="notes", text="幫我看看今天有什麼安排")
        async for _ in built.runtime.converse(_SPACE, request):
            pass
        (ask,) = [r for r in agent.requests if r.task == "converse.reply"]
        assert "Traditional Chinese" in ask.instructions
        assert "whatever language the rest of this request" in ask.instructions
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_stop_returns_promptly_while_a_dispatch_is_inflight(tmp_path: Path) -> None:
    slow = _SlowHarness()
    built = helpers.build_runtime(
        tmp_path,
        agent=helpers.fake_agent({"command.decide": _dispatch_then_brief()}),
        harness=slow,
    )
    await built.core.register_manifest(_manifest())
    await built.runtime.start()
    try:
        await built.runtime.doorbell.ingest(
            _SPACE,
            MessageBatch(
                messages=[helpers.event(_SPACE, "user.request", payload={"text": "explore: topic"})]
            ),
        )
        with anyio.fail_after(5.0):
            await slow.started.wait()
    finally:
        with anyio.fail_after(2.0):
            await built.runtime.stop()


@pytest.mark.anyio
async def test_dispatch_budget_expires_when_virtual_time_advances(tmp_path: Path) -> None:
    clock = ManualClock()
    slow = _SlowHarness()
    built = helpers.build_runtime(
        tmp_path,
        agent=helpers.fake_agent(
            clock=clock.now, script={"command.decide": _dispatch_then_brief()}
        ),
        harness=slow,
        clock=clock.now,
    )
    runtime = Runtime(
        built.core,
        built.router,
        built.ledger,
        slow,
        Sandbox(tmp_path),
        clock=clock.now,
        sleep=clock.sleep,
        state=built.state,
    )
    await built.core.register_manifest(_manifest())
    await runtime.start()
    try:
        stream = runtime.delivery.stream(_SPACE, "notes")
        await runtime.doorbell.ingest(
            _SPACE,
            MessageBatch(
                messages=[helpers.event(_SPACE, "user.request", payload={"text": "explore: topic"})]
            ),
        )
        await slow.started.wait()
        # Let the timeout coroutine register its virtual waiter without advancing wall time.
        await asyncio.sleep(0)
        await clock.advance_seconds(601)  # past the Commander's default mission budget (600 s)
        with anyio.fail_after(1):
            entries = await helpers.collect_until(
                stream,
                lambda entry: (
                    entry.message.type == PPMA_DISPATCH_UPDATED
                    and entry.message.payload.get("status") == "failed"
                ),
            )
        assert entries[-1].message.payload["status"] == "failed"
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_issued_command_schedules_an_expiry_timer_that_fires(tmp_path: Path) -> None:
    built = helpers.build_runtime(
        tmp_path,
        expiry=ExpiryPolicy(
            per_type={}, default=timedelta(milliseconds=50), grace=timedelta(milliseconds=10)
        ),
    )
    await built.core.register_manifest(_manifest())
    await built.runtime.start()
    try:
        stream = built.runtime.delivery.stream(_SPACE, "notes")
        await built.runtime.doorbell.ingest(
            _SPACE,
            MessageBatch(
                messages=[helpers.event(_SPACE, "user.request", payload={"text": "remind me"})]
            ),
        )
        entries = await helpers.collect_until(stream, lambda entry: entry.message.type == UI_NOTIFY)
        command_id = entries[-1].message.id

        async def expiry_fired() -> bool:
            for record in await built.state.list(_SPACE, prefix="decisions/"):
                if record.value.get("trigger") == f"timer:expiry:{command_id}":
                    return True
            return False

        with anyio.fail_after(5.0):
            while not await expiry_fired():
                await anyio.sleep(0.01)
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_an_app_event_is_recorded_and_decided(tmp_path: Path) -> None:
    # There is no System-1 triage in front of the Core: every app event reaches the Ingestor,
    # whose gate decides what it is worth (here the fake agent's default: digest it).
    built = helpers.build_runtime(tmp_path)
    await built.runtime.start()
    try:
        message = helpers.event(_SPACE, "notes.unknown_event")
        await built.runtime.doorbell.ingest(_SPACE, MessageBatch(messages=[message]))
        assert (await built.ledger.get(_SPACE, message.id)) is not None
        decisions = await helpers.await_decisions(built.state, _SPACE)
        assert any(record.value.get("trigger") == message.id for record in decisions)
        assert any(request.task == "ingest.gate" for request in built.agent.requests)
    finally:
        await built.runtime.stop()
