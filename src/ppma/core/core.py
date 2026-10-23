"""The Core's seam with the Runtime and the API: ``Core``, ``Ingested`` and ``Handled``.

The Runtime holds one ``Core`` (today ``ppma.core.facade.EpistemicCore``, wired by ``bootstrap``)
and calls it for every trigger; the API reaches it for manifests and plug-ins. Everything a Core
does commits through the ``Committer`` (invariant 3). The Core never imports or touches Runtime.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from ppma.common.mission_protocol import SnapshotRead, SubmitReceipt
from ppma.core.commit import Applied
from ppma.core.credentials import Issued, Revoked
from ppma.core.decisions import ActivationDecision, DispatchRequest, Refusal
from ppma.core.filters import HoldResult, IntakeFilter
from ppma.core.mission_control.registration import RegistrationResult
from ppma.core.mission_control.survey import MissionResumption
from ppma.core.triggers import ContinuationTrigger, EventTrigger, Profile, Trigger
from ppma.core.user_zone import UserZone
from ppma.storage.ports.read import FileRef, LedgerEntry, StateRecord
from ppma_contracts.dispatches import DispatchStatus
from ppma_contracts.envelope import Message
from ppma_contracts.flow import Clearance, ClearanceLevel, FlowPolicy, LabelSetting, Sensitivity
from ppma_contracts.holding import HoldingPolicy, TakeOpenSetting
from ppma_contracts.manifest import AppManifest, ManifestReceipt
from ppma_contracts.write_scope import WriteScope, WriteTarget, WriteTargetInfo


@dataclass(frozen=True, slots=True)
class Ingested:
    """The outcome of ``ingest``: the recorded ledger entry and whether it was a duplicate."""

    entry: LedgerEntry
    duplicate: bool


@dataclass(frozen=True, slots=True)
class Handled:
    """The outcome of one ``handle``: the decision, what commit appended, any dispatch started."""

    decision: ActivationDecision
    applied: Applied
    dispatch_id: str | None = None
    queued: tuple["Handled", ...] = ()
    """Earlier commits of the same ``handle`` that queued a dispatch (a surface change runs
    several wake rounds and returns the last): the Runtime starts their dispatches too."""
    owed: tuple[ContinuationTrigger, ...] = ()
    """Ingestion this commit left owed as a continuation (#405): its early Commander wake is
    already in the commit, so the Runtime queues it after that wake, never before."""
    released: tuple[EventTrigger, ...] = ()
    """Held events a lifted intake filter reads again (ADR-0042): the Runtime queues them as
    ordinary events once this commit is in."""

    def dispatches(self) -> tuple["Handled", ...]:
        """Every commit of this ``handle`` that queued a dispatch, in order."""
        own = (self,) if self.decision.dispatch is not None and self.dispatch_id else ()
        return (*self.queued, *own)

    def rereads(self) -> tuple[EventTrigger, ...]:
        """Every held event this ``handle``'s lifts read again, in order (ADR-0042)."""
        earlier = tuple(trigger for handled in self.queued for trigger in handled.rereads())
        return (*earlier, *self.released)

    def continuations(self) -> tuple[ContinuationTrigger, ...]:
        """Every continuation this ``handle`` owes, in order; the Runtime queues them next."""
        earlier = tuple(trigger for handled in self.queued for trigger in handled.continuations())
        return (*earlier, *self.owed)


@dataclass(frozen=True, slots=True)
class FilterLift:
    """The owner's lift of an intake filter (ADR-0042 Amendment 2, #1149): the decision that
    lifted it and the held events it reads again, which the Runtime queues once it is in."""

    decision_id: str
    released: tuple[EventTrigger, ...] = ()


@dataclass(frozen=True, slots=True)
class ResumedDispatch:
    """A dispatch a restart cut off, re-queued by ``start`` for the Runtime to run again (#171).

    ``request`` is the envelope its record kept; ``attempt`` is the new run attempt's number,
    written to the record when that run starts.
    """

    space: str
    dispatch_id: str
    decision_id: str
    request: DispatchRequest
    attempt: int


class Core(Protocol):
    """What the Runtime and the API need from the Epistemic Core (plan 2026-10-16 §9.2).

    ``start`` runs before anything is routed (every generation); ``handle`` is the single entry
    point for every trigger and commits exactly once per call (plan §9.1); ``record_failure`` is
    how a lane's exhausted retries become a visible NOOP decision plus ``ppma.trigger_failed``.
    """

    async def start(self) -> None: ...

    async def ingest(self, message: Message) -> Ingested: ...

    async def register_manifest(self, manifest: AppManifest) -> ManifestReceipt: ...

    async def issue_app_token(self, app: str, *, revoke_previous: bool) -> Issued: ...

    async def revoke_app_tokens(self, app: str) -> Revoked: ...

    async def app_for_token(self, token: str) -> str | None: ...

    async def flow_policy(self, space: str) -> FlowPolicy: ...

    async def set_clearance(
        self, space: str, label: Sensitivity, target: str, level: ClearanceLevel
    ) -> Clearance: ...

    async def set_flow_label(
        self, space: str, event_type: str, sensitivity: Sensitivity
    ) -> LabelSetting: ...

    async def label_import(
        self, space: str, messages: Sequence[Message], sensitivity: Sensitivity
    ) -> None: ...

    async def holding_policy(self, space: str) -> HoldingPolicy: ...

    async def set_take_open(self, space: str, app: str, take_open: bool) -> TakeOpenSetting: ...

    async def write_scope(self, space: str, *, only_app: str | None = None) -> WriteScope: ...

    async def report_write_targets(
        self, space: str, app: str, targets: list[WriteTargetInfo]
    ) -> WriteScope: ...

    async def set_write_target(
        self, space: str, app: str, target: str, allowed: bool
    ) -> WriteTarget: ...

    async def timezone(self, space: str) -> UserZone: ...

    async def detect_timezone(self, space: str, name: str) -> UserZone: ...

    async def pin_timezone(self, space: str, name: str | None) -> UserZone: ...

    async def proactivity(self, space: str) -> dict[str, Any]: ...

    async def set_proactivity(self, space: str, value: float) -> dict[str, Any]: ...

    async def register_plugin(
        self, kind: str, name: str, body: Mapping[str, Any], *, registered_by: str
    ) -> StateRecord: ...

    def import_open(self, space: str) -> bool: ...

    def open_import_id(self, space: str) -> str | None: ...

    async def handle(
        self,
        trigger: Trigger,
        profile: Profile,
        *,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
    ) -> Handled: ...

    async def record_failure(
        self, trigger: Trigger, reason: str, *, permanent: bool, refusal: Refusal | None = None
    ) -> Applied: ...

    async def recent_refusals(self, space: str, *, limit: int = 50) -> Sequence[Mapping[str, Any]]:
        """The newest durable engine-clearance refusals of ``space``, oldest first (#559)."""
        ...

    async def available_refusals(self, space: str) -> int: ...

    async def claim_refusals(self, space: str, *, limit: int | None = 25) -> Sequence[str]: ...

    async def release_refusals(self, space: str, event_ids: Sequence[str]) -> int: ...

    async def queued_refusals(self, space: str) -> Sequence[str]: ...

    async def intake_filters(self, space: str) -> Sequence[IntakeFilter]:
        """The intake filters holding events back in ``space`` now (ADR-0042)."""
        ...

    async def hold(self, space: str, seq: int, message: Message, filter_id: str) -> HoldResult:
        """Hold ``message`` back under ``filter_id``: ``held``, ``probe`` or ``gone``."""
        ...

    async def filter_report(self, space: str) -> Sequence[Mapping[str, Any]]:
        """Every intake filter of ``space`` with what it held (``GET /_local/filters``)."""
        ...

    async def lift_filter(
        self, space: str, filter_id: str, *, reread: int = 0
    ) -> FilterLift | None:
        """Lift ``filter_id`` on the owner's word, reading its newest ``reread`` held events
        again; ``None`` when no active filter has that id (ADR-0042 Amendment 2)."""
        ...

    async def unhandled(self, space: str) -> Sequence[LedgerEntry]: ...

    async def owed_continuations(self, space: str) -> Sequence[ContinuationTrigger]: ...

    async def store_file(
        self, space: str, data: bytes, *, mime_type: str, origin_uri: str | None = None
    ) -> FileRef: ...

    async def mark_recovered(self, space: str, owed: Sequence[LedgerEntry]) -> None: ...

    def resumed_dispatches(self) -> Sequence[ResumedDispatch]: ...

    async def dispatch_status(
        self,
        space: str,
        dispatch_id: str,
        status: DispatchStatus,
        *,
        progress: float | None = None,
        summary: str | None = None,
        attempt: int | None = None,
    ) -> Applied: ...

    async def get_mission_snapshot(
        self, space: str, task_id: str, *, min_revision: int | None = None
    ) -> SnapshotRead:
        """An authorized committed mission task view; reading never executes anything (§9)."""
        ...

    async def mission_receipt(
        self, space: str, message_id: str, *, sender_key: str, body_hash: str | None = None
    ) -> SubmitReceipt | None:
        """The durable receipt of ``message_id`` in the authenticated ``sender_key`` namespace.

        The Host bridge reads it back so a legal retry returns the original receipt instead of
        committing twice (§9.1); ``None`` when the message has no recorded outcome yet. Passing
        ``body_hash`` makes a retry that reuses the id for other content an ``idempotency_conflict``
        rather than a duplicate, answered without a commit.
        """
        ...

    async def resume_missions(self, space: str) -> MissionResumption:
        """Survey the committed missions of ``space`` and resume them in one ordered commit.

        Startup calls this before it routes anything in the space, and it asks no model, so a
        stop or a route is still confirmed with every engine offline (§17, §21.7 I10).
        """
        ...

    async def register_mission_inputs(self, space: str) -> RegistrationResult:
        """Register the committed events the delivering routes match as mission input.

        One call is one bounded pass over the committed ledger: the route cursors and the inputs
        they produce commit together, so a retry or a restart reads the cursor instead of
        registering the same event twice (§14.1, ADR-0044 §6.3). An event whose task has no live
        attempt is recorded pending and nothing is sent. It asks no model.
        """
        ...
