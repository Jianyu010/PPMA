"""Tests for ``ppma.epistemic.deliberation`` (the fake-profile rule set, phase-2 decision 5)."""

import asyncio
import itertools
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from ppma.adapters.models.fake import FakeGenerator
from ppma.epistemic import records
from ppma.epistemic.decisions import ActivationDecision, BasisRef, DecisionKind, Delta
from ppma.epistemic.deliberation import Deliberation
from ppma.epistemic.gate import Gate
from ppma.epistemic.triggers import (
    BACKGROUND,
    COMMAND_EXPIRY,
    INTERACTIVE,
    DispatchResultTrigger,
    EventTrigger,
    TimerTrigger,
    UserMessageTrigger,
    command_expiry_trigger,
)
from ppma.gateway import (
    Artifact,
    ChatMessage,
    DispatchOutcome,
    DispatchResult,
    GenerateRequest,
    Generation,
    Generator,
    ModelProvenance,
    Usage,
)
from ppma.persistence.read import CommitProvenance, StateRecord
from ppma.persistence.write import CommitResult, StateChange
from ppma_contracts.converse import ConverseRequest
from ppma_contracts.dispatches import DispatchStatus
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid

_NOW = datetime(2026, 10, 9, tzinfo=UTC)


def _provenance() -> CommitProvenance:
    return CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=_NOW)


def _ids() -> Callable[[], str]:
    counter = itertools.count()

    def generate() -> str:
        return f"id{next(counter)}"

    return generate


class State:
    """Minimal dict-backed store: StateReader plus a ``commit`` used to seed records."""

    def __init__(self) -> None:
        self._records: dict[tuple[str, str], StateRecord] = {}

    async def get(self, space: str, key: str) -> StateRecord | None:
        return self._records.get((space, key))

    async def list(self, space: str, *, prefix: str = "") -> Sequence[StateRecord]:
        return sorted(
            (
                record
                for (record_space, _), record in self._records.items()
                if record_space == space and record.key.startswith(prefix)
            ),
            key=lambda record: record.key,
        )

    async def version(self, space: str) -> int:
        return len({record_space for record_space, _ in self._records if record_space == space})

    async def commit(
        self,
        space: str,
        changes: Sequence[StateChange],
        provenance: CommitProvenance,
        *,
        expected_version: int | None = None,
    ) -> CommitResult:
        written: list[StateRecord] = []
        for change in changes:
            if change.value is None:
                self._records.pop((space, change.key), None)
            else:
                record = StateRecord(
                    space=space,
                    key=change.key,
                    value=change.value,
                    version=1,
                    updated_at=_NOW,
                    provenance=provenance,
                )
                self._records[(space, change.key)] = record
                written.append(record)
        return CommitResult(version=1, records=tuple(written))


class RecordingGenerator:
    """A Generator that records each request and returns a fixed reply."""

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.requests: list[GenerateRequest] = []

    async def generate(self, request: GenerateRequest) -> Generation:
        self.requests.append(request)
        return Generation(
            text=self.reply,
            usage=Usage(),
            provenance=ModelProvenance(adapter="fake", model=None, at=_NOW),
        )

    def stream(self, request: GenerateRequest) -> AsyncIterator[str]:
        async def chunks() -> AsyncIterator[str]:
            for index, word in enumerate(self.reply.split(" ")):
                if index:
                    yield " "
                yield word

        return chunks()


def _message(
    type_: str,
    *,
    payload: Mapping[str, object] | None = None,
    app: str = "notes",
    causation_id: str | None = None,
) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=type_,
        space="_space",
        source=Source(app=app, app_version="0.1.0"),
        occurred_at=_NOW,
        causation_id=causation_id,
        payload=dict(payload or {}),
    )


def _deliberation(
    generator: Generator, ids: Callable[[], str], *, state: State | None = None
) -> Deliberation:
    state = state if state is not None else State()
    return Deliberation(generator, state, Gate(state), ids=ids)


def _dispatch_result(
    *,
    dispatch_id: str = "j1",
    report: str = "report",
    outcome: DispatchOutcome = DispatchOutcome.COMPLETED,
    artifacts: Sequence[Artifact] = (),
) -> DispatchResult:
    return DispatchResult(
        dispatch_id=dispatch_id,
        outcome=outcome,
        report=report,
        evidence=(),
        artifacts=tuple(artifacts),
        log="",
        proposed_delta=None,
        usage=Usage(),
        provenance=ModelProvenance(adapter="fake", model=None, at=_NOW),
    )


async def _seed_delta(state: State, space: str, delta: Delta) -> None:
    await state.commit(space, [StateChange(key=delta.key, value=delta.value)], _provenance())


def _run_event(
    generator: Generator, ids: Callable[[], str], message: Message
) -> ActivationDecision:
    trigger = EventTrigger(space="_space", seq=1, message=message)
    deliberation = _deliberation(generator, ids)
    return asyncio.run(deliberation.run(trigger, BACKGROUND))


def test_user_correction_makes_a_statement_delta() -> None:
    message = _message(
        "user.correction", payload={"text": "prefers mornings", "statement_id": "s1"}
    )

    decision = _run_event(FakeGenerator(), _ids(), message)

    assert decision.kind is DecisionKind.UPDATE_STATE
    assert decision.rationale == "User correction accepted (user authority)"
    assert decision.basis == (BasisRef(kind="event", ref=message.id),)
    delta = decision.deltas[0]
    assert delta.key == "memory/about_me/statements/s1"
    assert delta.value == {
        "text": "prefers mornings",
        "origin": "user",
        "confidence": 1.0,
        "editable": True,
    }


def test_user_correction_without_statement_id_uses_a_generated_id() -> None:
    message = _message("user.correction", payload={"text": "likes chess"})

    decision = _run_event(FakeGenerator(), _ids(), message)

    delta = decision.deltas[0]
    assert delta.key == "memory/about_me/statements/id1"


def test_explore_request_starts_a_dispatch() -> None:
    message = _message("user.request", payload={"text": "Explore:   Gauss law  "})

    decision = _run_event(FakeGenerator(), _ids(), message)

    assert decision.kind is DecisionKind.DISPATCH
    assert decision.dispatch is not None
    assert decision.dispatch.title == "Explore: Gauss law"
    assert decision.dispatch.goal == "Gauss law"
    assert decision.dispatch.completion_criteria == ("A markdown brief summarizing what was found",)
    assert decision.dispatch.context == ()
    assert decision.dispatch.budget.max_wall_seconds == 300


def test_explore_prefix_is_case_insensitive() -> None:
    message = _message("user.request", payload={"text": "ExPlOrE:quantum"})

    decision = _run_event(FakeGenerator(), _ids(), message)

    assert decision.dispatch is not None
    assert decision.dispatch.goal == "quantum"


def test_other_user_request_acknowledges_with_ui_notify() -> None:
    message = _message("user.request", payload={"text": "remind me"}, app="calendar")
    recording = RecordingGenerator(reply="fake reply")

    decision = _run_event(recording, _ids(), message)

    assert decision.kind is DecisionKind.ISSUE_COMMAND
    command = decision.commands[0]
    assert command.target == "calendar"
    assert command.type == "ui.notify"
    assert command.args["title"] == "Request received"
    assert command.args["body"] == "fake reply"
    assert command.confidence == 0.95
    assert command.calibrated is False
    assert command.rationale == "Acknowledge the user's request"
    assert recording.requests[0].task == "ack.request"
    assert recording.requests[0].messages == (ChatMessage("user", "remind me"),)


def test_command_outcome_with_causation_records_a_label() -> None:
    command_id = new_ulid()
    message = _message(
        "command.outcome", payload={"status": "executed", "path": "auto"}, causation_id=command_id
    )

    decision = _run_event(FakeGenerator(), _ids(), message)

    assert decision.kind is DecisionKind.UPDATE_STATE
    assert decision.rationale == "Recorded command outcome as calibration label"
    delta = decision.deltas[0]
    assert delta.key == f"calibration/labels/{command_id}"
    assert delta.value == {"status": "executed", "path": "auto", "outcome_id": message.id}


def test_command_outcome_without_causation_is_a_noop() -> None:
    message = _message("command.outcome", payload={"status": "executed", "path": "auto"})

    decision = _run_event(FakeGenerator(), _ids(), message)

    assert decision.kind is DecisionKind.NOOP
    assert decision.rationale == "outcome without causation_id"


def test_policy_changed_mirrors_policy_with_user_origin() -> None:
    message = _message(
        "policy.changed",
        payload={
            "tool": "calendar.add_block",
            "threshold": 0.7,
            "always_ask": False,
            "pinned": True,
        },
        app="calendar",
    )

    decision = _run_event(FakeGenerator(), _ids(), message)

    assert decision.kind is DecisionKind.UPDATE_STATE
    delta = decision.deltas[0]
    assert delta.key == "policy/calendar/calendar.add_block"
    assert delta.value == {
        "tool": "calendar.add_block",
        "threshold": 0.7,
        "always_ask": False,
        "pinned": True,
        "origin": "user",
    }


def test_unknown_event_type_is_a_documented_noop() -> None:
    message = _message("notes.page_saved", payload={})

    decision = _run_event(FakeGenerator(), _ids(), message)

    assert decision.kind is DecisionKind.NOOP
    assert decision.rationale == "No rule for notes.page_saved in the fake profile"


def test_converse_without_stream_uses_generate() -> None:
    recording = RecordingGenerator(reply="direct reply")
    request = ConverseRequest(app="notes", text="tell me")
    trigger = UserMessageTrigger(space="_space", turn_id="t1", request=request)
    deliberation = _deliberation(recording, _ids())

    decision = asyncio.run(deliberation.run(trigger, BACKGROUND))

    assert decision.kind is DecisionKind.NOOP
    assert decision.rationale == "Answered in conversation"
    assert decision.basis == (BasisRef(kind="converse", ref="t1"),)
    assert decision.reply == "direct reply"
    assert recording.requests[0].task == "converse.reply"
    assert recording.requests[0].messages == (ChatMessage("user", "tell me"),)


def test_converse_streams_chunks_to_on_delta_and_joins_to_reply() -> None:
    async def scenario() -> tuple[str | None, list[str]]:
        received: list[str] = []

        async def on_delta(chunk: str) -> None:
            received.append(chunk)

        request = ConverseRequest(app="notes", text="hello world")
        trigger = UserMessageTrigger(space="_space", turn_id="t1", request=request)
        deliberation = _deliberation(FakeGenerator(), _ids())
        decision = await deliberation.run(trigger, INTERACTIVE, on_delta=on_delta)
        return decision.reply, received

    reply, received = asyncio.run(scenario())

    assert reply == "fake: hello world"
    assert received
    assert "".join(received) == reply


def test_timer_trigger_is_a_noop() -> None:
    trigger = TimerTrigger(space="_space", timer_id="t1", fired_at=_NOW)
    deliberation = _deliberation(FakeGenerator(), _ids())

    decision = asyncio.run(deliberation.run(trigger, BACKGROUND))

    assert decision.kind is DecisionKind.NOOP
    assert decision.rationale == "timer has no rule in v0"
    assert decision.basis == (BasisRef(kind="timer", ref="t1"),)


def test_dispatch_result_for_an_unknown_dispatch_is_a_noop() -> None:
    result = _dispatch_result()
    trigger = DispatchResultTrigger(
        space="_space", dispatch_id="j_missing", decision_id="d0", result=result
    )
    deliberation = _deliberation(FakeGenerator(), _ids())

    decision = asyncio.run(deliberation.run(trigger, BACKGROUND))

    assert decision.kind is DecisionKind.NOOP
    assert decision.rationale == "unknown dispatch"
    assert decision.basis == (BasisRef(kind="dispatch", ref="j_missing"),)


def test_accepted_dispatch_result_delivers_a_brief() -> None:
    async def scenario() -> ActivationDecision:
        state = State()
        await _seed_delta(
            state,
            "_space",
            records.dispatch_delta(
                "j1",
                title="Explore: Gauss law",
                status=DispatchStatus.QUEUED,
                decision_id="d0",
                requested_by="explorepal",
            ),
        )
        result = _dispatch_result(
            report="Brief summary\nmore detail",
            artifacts=[Artifact(Path("report.md"), "text/markdown", "report")],
        )
        trigger = DispatchResultTrigger(
            space="_space", dispatch_id="j1", decision_id="d0", result=result
        )
        deliberation = _deliberation(FakeGenerator(), _ids(), state=state)
        return await deliberation.run(trigger, BACKGROUND)

    decision = asyncio.run(scenario())

    assert decision.kind is DecisionKind.ISSUE_COMMAND
    command = decision.commands[0]
    assert command.target == "explorepal"
    assert command.type == "ui.deliver_brief"
    assert command.args["title"] == "Explore: Gauss law"
    assert command.args["body_markdown"] == "Brief summary\nmore detail"
    assert command.confidence == 0.9
    assert command.calibrated is False
    completed = decision.deltas[0]
    assert completed.key == "dispatches/j1"
    assert completed.value is not None
    assert completed.value["status"] == "completed"
    assert completed.value["summary"] == "Brief summary"
    assert decision.basis == (BasisRef(kind="dispatch", ref="j1"),)


def test_completed_dispatch_result_preserves_correlation_id() -> None:
    async def scenario() -> ActivationDecision:
        state = State()
        await _seed_delta(
            state,
            "_space",
            records.dispatch_delta(
                "j1",
                title="Explore: Gauss law",
                status=DispatchStatus.RUNNING,
                decision_id="d0",
                requested_by="explorepal",
                correlation_id="c-123",
                progress=0.5,
            ),
        )
        result = _dispatch_result(report="Brief summary\nmore detail")
        trigger = DispatchResultTrigger(
            space="_space", dispatch_id="j1", decision_id="d0", result=result
        )
        deliberation = _deliberation(FakeGenerator(), _ids(), state=state)
        return await deliberation.run(trigger, BACKGROUND)

    decision = asyncio.run(scenario())

    completed = decision.deltas[0]
    assert completed.value is not None
    assert completed.value["status"] == "completed"
    assert completed.value["correlation_id"] == "c-123"
    assert completed.value["progress"] == 1.0
    assert completed.value["summary"] == "Brief summary"


def test_rejected_dispatch_result_records_a_failure() -> None:
    async def scenario() -> ActivationDecision:
        state = State()
        await _seed_delta(
            state,
            "_space",
            records.dispatch_delta(
                "j1",
                title="Explore: Gauss law",
                status=DispatchStatus.RUNNING,
                decision_id="d0",
                requested_by="explorepal",
            ),
        )
        trigger = DispatchResultTrigger(
            space="_space",
            dispatch_id="j1",
            decision_id="d0",
            result=_dispatch_result(outcome=DispatchOutcome.BUDGET_EXCEEDED),
        )
        deliberation = _deliberation(FakeGenerator(), _ids(), state=state)
        return await deliberation.run(trigger, BACKGROUND)

    decision = asyncio.run(scenario())

    assert decision.kind is DecisionKind.UPDATE_STATE
    assert decision.commands == ()
    failed = decision.deltas[0]
    assert failed.value is not None
    assert failed.value["status"] == "failed"
    assert failed.value["summary"] == "dispatch outcome is budget_exceeded, expected completed"


def test_dispatch_result_with_mismatched_dispatch_id_is_a_noop() -> None:
    async def scenario() -> ActivationDecision:
        state = State()
        await _seed_delta(
            state,
            "_space",
            records.dispatch_delta(
                "j1",
                title="Explore: Gauss law",
                status=DispatchStatus.RUNNING,
                decision_id="d0",
                requested_by="explorepal",
            ),
        )
        trigger = DispatchResultTrigger(
            space="_space",
            dispatch_id="j1",
            decision_id="d0",
            result=_dispatch_result(dispatch_id="j2"),
        )
        deliberation = _deliberation(FakeGenerator(), _ids(), state=state)
        return await deliberation.run(trigger, BACKGROUND)

    decision = asyncio.run(scenario())

    assert decision.kind is DecisionKind.NOOP
    assert decision.rationale == "dispatch result does not match dispatch record"
    assert decision.basis == (BasisRef(kind="dispatch", ref="j1"),)


def test_dispatch_result_with_mismatched_decision_id_is_a_noop() -> None:
    async def scenario() -> ActivationDecision:
        state = State()
        await _seed_delta(
            state,
            "_space",
            records.dispatch_delta(
                "j1",
                title="Explore: Gauss law",
                status=DispatchStatus.RUNNING,
                decision_id="d0",
                requested_by="explorepal",
            ),
        )
        trigger = DispatchResultTrigger(
            space="_space",
            dispatch_id="j1",
            decision_id="d-other",
            result=_dispatch_result(dispatch_id="j1"),
        )
        deliberation = _deliberation(FakeGenerator(), _ids(), state=state)
        return await deliberation.run(trigger, BACKGROUND)

    decision = asyncio.run(scenario())

    assert decision.kind is DecisionKind.NOOP
    assert decision.rationale == "dispatch result does not match dispatch record"
    assert decision.basis == (BasisRef(kind="dispatch", ref="j1"),)


def test_command_expiry_trigger_builds_an_expiry_timer() -> None:
    timer = command_expiry_trigger("_space", "cmd1", _NOW)

    assert timer.space == "_space"
    assert timer.timer_id == "expiry:cmd1"
    assert timer.fired_at == _NOW
    assert timer.payload == {"kind": COMMAND_EXPIRY, "command_id": "cmd1"}


def test_command_expiry_without_outcome_records_no_outcome() -> None:
    async def scenario() -> ActivationDecision:
        trigger = command_expiry_trigger("_space", "cmd1", _NOW)
        deliberation = _deliberation(FakeGenerator(), _ids())
        return await deliberation.run(trigger, BACKGROUND)

    decision = asyncio.run(scenario())

    assert decision.kind is DecisionKind.UPDATE_STATE
    assert decision.rationale == "App silence: no outcome by the command's deadline"
    assert decision.basis == (BasisRef(kind="timer", ref="expiry:cmd1"),)
    delta = decision.deltas[0]
    assert delta.key == "calibration/labels/cmd1"
    assert delta.value == {"status": "no_outcome", "path": "none", "outcome_id": ""}


def test_command_expiry_with_existing_outcome_is_a_noop() -> None:
    async def scenario() -> ActivationDecision:
        state = State()
        await _seed_delta(
            state,
            "_space",
            records.label_delta("cmd1", status="executed", path="auto", outcome_id="o1"),
        )
        trigger = command_expiry_trigger("_space", "cmd1", _NOW)
        deliberation = _deliberation(FakeGenerator(), _ids(), state=state)
        return await deliberation.run(trigger, BACKGROUND)

    decision = asyncio.run(scenario())

    assert decision.kind is DecisionKind.NOOP
    assert decision.rationale == "outcome already recorded"


def test_timer_with_an_unknown_kind_is_a_noop() -> None:
    trigger = TimerTrigger(space="_space", timer_id="t1", fired_at=_NOW, payload={"kind": "other"})
    deliberation = _deliberation(FakeGenerator(), _ids())

    decision = asyncio.run(deliberation.run(trigger, BACKGROUND))

    assert decision.kind is DecisionKind.NOOP
    assert decision.rationale == "timer has no rule in v0"


def test_dismissed_outcome_is_labelled() -> None:
    command_id = new_ulid()
    message = _message(
        "command.outcome", payload={"status": "dismissed", "path": "asked"}, causation_id=command_id
    )

    decision = _run_event(FakeGenerator(), _ids(), message)

    assert decision.kind is DecisionKind.UPDATE_STATE
    delta = decision.deltas[0]
    assert delta.key == f"calibration/labels/{command_id}"
    assert delta.value == {"status": "dismissed", "path": "asked", "outcome_id": message.id}


def test_expired_outcome_is_labelled() -> None:
    command_id = new_ulid()
    message = _message(
        "command.outcome", payload={"status": "expired", "path": "asked"}, causation_id=command_id
    )

    decision = _run_event(FakeGenerator(), _ids(), message)

    assert decision.kind is DecisionKind.UPDATE_STATE
    delta = decision.deltas[0]
    assert delta.key == f"calibration/labels/{command_id}"
    assert delta.value == {"status": "expired", "path": "asked", "outcome_id": message.id}
