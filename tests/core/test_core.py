"""Tests for ``ppma.core.core`` — the Epistemic Core facade.

Wires the real Deliberation, Gate, FixedCalibrator and Committer over the in-memory stores, so
these tests exercise ``ingest``, ``register_manifest`` and the gate-and-calibrate-then-commit path
of ``handle`` without any model call (fake adapters only).
"""

import itertools
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from ppma.core import records
from ppma.core.calibration import FixedCalibrator
from ppma.core.commit import Committer
from ppma.core.core import EpistemicCore, Handled, Ingested
from ppma.core.decisions import ActivationDecision, CommandDraft, DecisionKind
from ppma.core.deliberation import Deliberation
from ppma.core.gate import Gate
from ppma.core.triggers import BACKGROUND, EventTrigger, Profile, Trigger, UserMessageTrigger
from ppma.core.views import Views
from ppma.hyper_agent.adapters.models.fake import FakeGenerator
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma_contracts.converse import ConverseRequest
from ppma_contracts.dispatches import DispatchStatus
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import AppManifest, ManifestReceipt
from ppma_contracts.standard import UI_NOTIFY

_SPACE = "space1"
_NOW = datetime(2026, 10, 9, 12, 0, 0, tzinfo=UTC)


def _ids() -> Callable[[], str]:
    counter = itertools.count()

    def generate() -> str:
        return f"01J{next(counter):023d}"

    return generate


def _core() -> tuple[EpistemicCore, InMemoryEventLedger, InMemoryStateStore, Views]:
    ledger = InMemoryEventLedger(clock=lambda: _NOW)
    state = InMemoryStateStore(clock=lambda: _NOW)
    committer = Committer(ledger, state, clock=lambda: _NOW, ids=_ids())
    gate = Gate(state)
    deliberation = Deliberation(FakeGenerator(), state, gate, ids=_ids())
    core = EpistemicCore(deliberation, gate, FixedCalibrator(), committer, clock=lambda: _NOW)
    return core, ledger, state, Views(state)


def _event(type_: str, *, app: str = "notes", payload: dict[str, object] | None = None) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=type_,
        space=_SPACE,
        source=Source(app=app, app_version="0.1.0"),
        occurred_at=_NOW,
        payload=dict(payload or {}),
    )


def _manifest() -> AppManifest:
    return AppManifest(app="notes", version="1.0.0", display_name="Notes")


@pytest.mark.anyio
async def test_ingest_records_an_inbound_event() -> None:
    core, ledger, _, _ = _core()
    message = _event("notes.page_saved")

    result = await core.ingest(message)

    assert isinstance(result, Ingested)
    assert result.duplicate is False
    assert result.entry.seq == 1
    assert result.entry.message.id == message.id
    assert (await ledger.get(_SPACE, message.id)) is not None


@pytest.mark.anyio
async def test_ingest_reports_a_duplicate_on_repost() -> None:
    core, _, _, _ = _core()
    message = _event("notes.page_saved")

    first = await core.ingest(message)
    second = await core.ingest(message)

    assert isinstance(first, Ingested)
    assert isinstance(second, Ingested)
    assert first.duplicate is False
    assert second.duplicate is True
    assert second.entry.seq == first.entry.seq


@pytest.mark.anyio
async def test_register_manifest_returns_a_receipt() -> None:
    core, _, _, views = _core()

    receipt = await core.register_manifest(_manifest())

    assert isinstance(receipt, ManifestReceipt)
    assert receipt.app == "notes"
    assert receipt.version == "1.0.0"
    assert receipt.registered_at == _NOW
    assert await views.manifest("notes") is not None


@pytest.mark.anyio
async def test_handle_ack_request_for_registered_manifest_emits_calibrated_command() -> None:
    core, _, _, views = _core()
    await core.register_manifest(_manifest())

    handled = await core.handle(
        EventTrigger(
            space=_SPACE,
            seq=1,
            message=_event("user.request", payload={"text": "remind me"}),
        ),
        BACKGROUND,
    )

    decision = handled.decision
    assert decision.kind is DecisionKind.ISSUE_COMMAND
    assert len(handled.applied.commands) == 1
    command = handled.applied.commands[0].message
    assert command.type == UI_NOTIFY
    assert command.target == "notes"
    assert command.confidence == 0.5
    assert command.rationale == decision.commands[0].rationale
    assert command.decision_id == decision.decision_id
    assert (await views.explanation(_SPACE, decision.decision_id)) is not None


@pytest.mark.anyio
async def test_handle_without_manifest_drops_the_command_but_stays_explainable() -> None:
    core, _, _, views = _core()

    handled = await core.handle(
        EventTrigger(
            space=_SPACE,
            seq=1,
            message=_event("user.request", payload={"text": "remind me"}),
        ),
        BACKGROUND,
    )

    decision = handled.decision
    assert decision.commands == ()
    assert decision.kind is DecisionKind.NOOP
    assert "not issued: no manifest for app 'notes'" in decision.rationale
    assert handled.applied.commands == ()
    explanation = await views.explanation(_SPACE, decision.decision_id)
    assert explanation is not None
    assert explanation.rationale == decision.rationale


@pytest.mark.anyio
async def test_handle_explore_request_starts_a_dispatch_and_tracks_provenance() -> None:
    core, _, state, views = _core()
    message = _event("user.request", payload={"text": "explore: quantum dots"})

    handled: Handled = await core.handle(
        EventTrigger(space=_SPACE, seq=1, message=message), BACKGROUND
    )

    assert handled.decision.kind is DecisionKind.DISPATCH
    assert handled.dispatch_id is not None
    dispatch = await views.dispatch(_SPACE, handled.dispatch_id)
    assert dispatch is not None
    assert dispatch.status is DispatchStatus.QUEUED
    assert dispatch.decision_id == handled.decision.decision_id
    record = await state.get(_SPACE, records.dispatch_key(handled.dispatch_id))
    assert record is not None
    assert record.value["requested_by"] == "notes"
    assert record.provenance.trigger == message.id


@pytest.mark.anyio
async def test_handle_converse_turn_maps_turn_id_as_causation() -> None:
    core, _, _, _ = _core()
    request = ConverseRequest(app="notes", text="hello", correlation_id="c-1")

    handled = await core.handle(
        UserMessageTrigger(space=_SPACE, turn_id="t-1", request=request), BACKGROUND
    )

    events = handled.applied.events
    turns = [entry for entry in events if entry.message.type == "converse.turn"]
    assert len(turns) == 1
    assert turns[0].message.causation_id == "t-1"
    assert turns[0].message.correlation_id == "c-1"


class _Proposes:
    """A pipeline stub that proposes fixed commands for any trigger."""

    def __init__(self, *commands: CommandDraft) -> None:
        self._commands = commands

    async def run(self, trigger: Trigger, profile: Profile) -> ActivationDecision | None:
        del trigger, profile
        return ActivationDecision(
            "01JD" + "0" * 22,
            DecisionKind.ISSUE_COMMAND,
            "Remind the user",
            commands=self._commands,
        )


def _draft(title: str, expires_at: datetime | None) -> CommandDraft:
    args = {"title": title, "body": title}
    return CommandDraft("notes", UI_NOTIFY, args, 0.9, True, title, expires_at)


def _proposing(
    *commands: CommandDraft, horizon: Callable[[], datetime] | None = None
) -> EpistemicCore:
    ledger = InMemoryEventLedger(clock=lambda: _NOW)
    state = InMemoryStateStore(clock=lambda: _NOW)
    committer = Committer(ledger, state, clock=lambda: _NOW, ids=_ids())
    gate = Gate(state)
    pipeline = _Proposes(*commands)
    deliberation = Deliberation(FakeGenerator(), state, gate, ids=_ids(), pipeline=pipeline)
    return EpistemicCore(
        deliberation, gate, FixedCalibrator(), committer, clock=lambda: _NOW, horizon=horizon
    )


@pytest.mark.anyio
async def test_a_command_already_past_its_deadline_is_withheld_not_issued() -> None:
    late = _draft("late", _NOW)
    fresh = _draft("fresh", _NOW + timedelta(minutes=5))
    core = _proposing(late, fresh)
    await core.register_manifest(_manifest())

    handled = await core.handle(
        EventTrigger(space=_SPACE, seq=1, message=_event("notes.page_saved")), BACKGROUND
    )

    assert [command.message.payload["title"] for command in handled.applied.commands] == ["fresh"]
    assert "not issued: ui.notify for notes expired at 2026-10-09T12:00:00+00:00" in (
        handled.decision.rationale
    )


@pytest.mark.anyio
async def test_commands_an_app_could_only_see_after_their_deadline_leave_a_noop() -> None:
    # A demo clock move: the app already lives at the move's destination, 2 h on.
    core = _proposing(_draft("soon", None), horizon=lambda: _NOW + timedelta(hours=2))
    await core.register_manifest(_manifest())

    handled = await core.handle(
        EventTrigger(space=_SPACE, seq=1, message=_event("notes.page_saved")), BACKGROUND
    )

    assert handled.decision.kind is DecisionKind.NOOP
    assert handled.applied.commands == ()
    assert "expired at 2026-10-09T13:00:00+00:00" in handled.decision.rationale


class _ProposesWithFallbacks:
    """A pipeline stub that proposes commands plus a scored request acknowledgement."""

    def __init__(
        self,
        commands: tuple[CommandDraft, ...],
        fallbacks: tuple[tuple[str, str, CommandDraft], ...],
    ) -> None:
        self._commands = commands
        self._fallbacks = fallbacks

    async def run(self, trigger: Trigger, profile: Profile) -> ActivationDecision | None:
        del trigger, profile
        return ActivationDecision(
            "01JD" + "0" * 22,
            DecisionKind.ISSUE_COMMAND if self._commands else DecisionKind.NOOP,
            "Remind the user",
            commands=self._commands,
            fallbacks=self._fallbacks,
        )


def _fallback_draft() -> CommandDraft:
    args = {"title": "Request received", "body": "remind me"}
    return CommandDraft(
        "notes", UI_NOTIFY, args, 0.9, True, "acknowledge", effect_key="request:r-1"
    )


def _proposing_fallbacks(
    *commands: CommandDraft,
    extra: tuple[tuple[str, str, CommandDraft], ...] = (),
) -> EpistemicCore:
    fallback = ("r-1", "notes", _fallback_draft())
    ledger = InMemoryEventLedger(clock=lambda: _NOW)
    state = InMemoryStateStore(clock=lambda: _NOW)
    committer = Committer(ledger, state, clock=lambda: _NOW, ids=_ids())
    gate = Gate(state)
    pipeline = _ProposesWithFallbacks(tuple(commands), (fallback, *extra))
    deliberation = Deliberation(FakeGenerator(), state, gate, ids=_ids(), pipeline=pipeline)
    return EpistemicCore(deliberation, gate, FixedCalibrator(), committer, clock=lambda: _NOW)


async def _handle_request(core: EpistemicCore) -> Handled:
    await core.register_manifest(_manifest())
    return await core.handle(
        EventTrigger(space=_SPACE, seq=1, message=_event("notes.page_saved")), BACKGROUND
    )


@pytest.mark.anyio
async def test_a_gate_rejected_ui_command_still_leaves_the_request_acknowledged() -> None:
    bad = CommandDraft("notes", UI_NOTIFY, {"body": "missing title"}, 0.9, True, "bad")
    handled = await _handle_request(_proposing_fallbacks(bad))

    assert handled.decision.kind is DecisionKind.ISSUE_COMMAND
    assert [command.message.payload["title"] for command in handled.applied.commands] == [
        "Request received"
    ]
    assert handled.decision.commands[0].effect_key == "request:r-1"


@pytest.mark.anyio
async def test_an_expired_ui_command_still_leaves_the_request_acknowledged() -> None:
    expired = CommandDraft(
        "notes", UI_NOTIFY, {"title": "late", "body": "late"}, 0.9, True, "late", expires_at=_NOW
    )
    handled = await _handle_request(_proposing_fallbacks(expired))

    assert handled.decision.kind is DecisionKind.ISSUE_COMMAND
    assert [command.message.payload["title"] for command in handled.applied.commands] == [
        "Request received"
    ]


@pytest.mark.anyio
async def test_a_surviving_ui_command_suppresses_the_core_fallback() -> None:
    surviving = _draft("already answered", _NOW + timedelta(minutes=5))
    handled = await _handle_request(_proposing_fallbacks(surviving))

    assert handled.decision.kind is DecisionKind.ISSUE_COMMAND
    assert [command.message.payload["title"] for command in handled.applied.commands] == [
        "already answered"
    ]
    assert handled.decision.fallbacks == ()


def _sourced(title: str, expires_at: datetime | None, *sources: str) -> CommandDraft:
    return replace(_draft(title, expires_at), sources=sources)


@pytest.mark.anyio
async def test_memory_basis_cites_only_the_commands_actually_issued() -> None:
    # Codex review on #132: a withheld command's sources must not stay in the decision's basis.
    late = _sourced("late", _NOW, "item-late")
    fresh = _sourced("fresh", _NOW + timedelta(minutes=5), "item-fresh", "item-shared")
    core = _proposing(late, fresh)
    await core.register_manifest(_manifest())

    handled = await core.handle(
        EventTrigger(space=_SPACE, seq=1, message=_event("notes.page_saved")), BACKGROUND
    )

    memory = [ref.ref for ref in handled.decision.basis if ref.kind == "memory"]
    assert memory == ["item-fresh", "item-shared"]


@pytest.mark.anyio
async def test_a_gate_rejected_command_leaves_no_memory_basis() -> None:
    # No manifest registered: the Gate rejects the command, so nothing it relied on is cited.
    core = _proposing(_sourced("orphan", _NOW + timedelta(minutes=5), "item-1"))

    handled = await core.handle(
        EventTrigger(space=_SPACE, seq=1, message=_event("notes.page_saved")), BACKGROUND
    )

    assert handled.applied.commands == ()
    assert not [ref for ref in handled.decision.basis if ref.kind == "memory"]


@pytest.mark.anyio
async def test_two_unanswered_requests_each_get_an_acknowledgement() -> None:
    # Review P2 on #141: an earlier fallback must not count as the answer to a later request
    # (e.g. two pending requests reviewed together after a restart).
    second = replace(
        _fallback_draft(),
        args={"title": "Request received", "body": "and this"},
        effect_key="request:r-2",
    )
    handled = await _handle_request(_proposing_fallbacks(extra=(("r-2", "notes", second),)))

    assert sorted(command.effect_key or "" for command in handled.decision.commands) == [
        "request:r-1",
        "request:r-2",
    ]


@pytest.mark.anyio
async def test_legacy_core_has_no_import_sessions_and_no_plugins() -> None:
    core, _, _, _ = _core()
    assert core.import_open(_SPACE) is False
    with pytest.raises(NotImplementedError, match="--core v0"):
        await core.register_plugin("verbs", "x", {"name": "x"}, registered_by="notes")
