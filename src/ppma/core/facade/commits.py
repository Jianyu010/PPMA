"""How a v0 handler turns a proposal into one committed decision (plan §9.1 rules 1 to 9).

The facade's handlers build an ``ActivationDecision`` from an Ingestor or Commander proposal,
commit it once through the ``Committer`` with ``expected_version`` (rule 4), and retry a
``StaleDecision`` the way their rule says. ``Commit`` is the small toolbox they share: the decision
assembly, the optimistic commit loop, the work records, the surface size after a commit and the
``ppma.memory_updated`` announcement. It never writes state itself.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from weakref import WeakValueDictionary

from ppma.core import records
from ppma.core.asking import Cost
from ppma.core.calibration import FAST, NORMAL, Calibrator
from ppma.core.commander.plan_timers import timer_record
from ppma.core.commander.work import WorkRecord, parse_work
from ppma.core.commit import Committer, command_id, emitted_id
from ppma.core.core import Handled
from ppma.core.decisions import (
    ActivationDecision,
    BasisRef,
    CommandDraft,
    DecisionKind,
    Delta,
    DispatchRequest,
    StaleDecision,
)
from ppma.core.expiry import ExpiryPolicy
from ppma.core.ingestor.surfaces import Thresholds, load_open_work
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.skeleton.links import node_key, skeleton_deltas
from ppma.core.skeleton.nodes import Node
from ppma.core.surface.entry import Entry
from ppma.core.surface.render import DEFAULT_THRESHOLD, render_surface, split
from ppma.core.surface.size import measure
from ppma.core.triggers import COMMAND_EXPIRY
from ppma.storage.ports.read import StateReader
from ppma_contracts.memory import ABOUT_ME
from ppma_contracts.standard import PPMA_MEMORY_UPDATED

logger = logging.getLogger(__name__)

ENTRIES_PREFIX = "surface/entries/"
WORK_PREFIX = "surface/work/"
ATTEMPTS = 8
"""Retries of a commit that found a newer version (plan §9.1 rule 4)."""


def decision_kind(
    deltas: Sequence[Delta], commands: Sequence[CommandDraft], dispatch: DispatchRequest | None
) -> DecisionKind:
    """The Activation Decision kind the content implies."""
    if commands:
        return DecisionKind.ISSUE_COMMAND
    if dispatch is not None:
        return DecisionKind.DISPATCH
    if deltas:
        return DecisionKind.UPDATE_STATE
    return DecisionKind.NOOP


def decision(
    decision_id: str,
    *,
    rationale: str,
    basis: Iterable[BasisRef],
    deltas: Sequence[Delta] = (),
    commands: Sequence[CommandDraft] = (),
    dispatch: DispatchRequest | None = None,
    expected_version: int | None = None,
    reply: str | None = None,
) -> ActivationDecision:
    """An ``ActivationDecision`` of the kind its content implies, deduplicating delta keys.

    Every decision records its cost, even when nothing was asked (invariant 9; the scenario
    runner's ``provenance_complete`` check makes it hard): a caller that spent nothing gets an
    explicit zero-cost ref, so no commit path can land a decision whose basis hides what the
    decision cost (#2310). The fallback cannot cover a real spend: a caller that asked a model
    must pass the accumulated ``Cost.refs()`` — the check fails a ``model`` ref beside
    ``calls=0`` — and the injection is logged so a forgotten real cost stays visible.
    """
    unique = tuple({delta.key: delta for delta in deltas}.values())
    kind = decision_kind(unique, commands, dispatch)
    recorded = tuple(basis) or (BasisRef("trigger", decision_id),)
    if not any(ref.kind == "cost" for ref in recorded):
        logger.debug("decision %s: no cost in basis; recording an explicit zero cost", decision_id)
        recorded = (*recorded, *Cost().refs())
    return ActivationDecision(
        decision_id=decision_id,
        kind=kind,
        rationale=rationale or "no rationale given",
        basis=recorded,
        deltas=unique,
        commands=tuple(commands),
        dispatch=dispatch,
        reply=reply,
        expected_version=expected_version,
    )


@dataclass(frozen=True, slots=True)
class Issued:
    """The commands a decision issues after the deadline filter, with their calibrated prior
    (``apply`` learns the emitted value from labels, #821) and the reasons the withheld ones were
    dropped."""

    commands: tuple[CommandDraft, ...]
    confidences: tuple[float, ...]
    withheld: tuple[str, ...]
    kept: tuple[int, ...] = ()
    """The positions of ``commands`` in the drafts given (a withheld draft has none)."""


class Commit:
    """The commit toolbox shared by the facade handlers (holds no state of its own)."""

    def __init__(
        self,
        committer: Committer,
        state: StateReader,
        registry: PluginRegistry,
        *,
        calibrator: Calibrator,
        expiry: ExpiryPolicy,
        clock: Callable[[], datetime],
        horizon: Callable[[], datetime],
        threshold: float = DEFAULT_THRESHOLD,
    ) -> None:
        self.committer = committer
        self.state = state
        self.registry = registry
        self._calibrator = calibrator
        self._expiry = expiry
        self.clock = clock
        self.horizon = horizon
        self.threshold = threshold
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    # ------------------------------------------------------------------ commands
    def issue(self, drafts: Sequence[CommandDraft], *, phase: str = NORMAL) -> Issued:
        """Fill missing deadlines and reasons, withhold commands already past their deadline,
        calibrate the rest.

        A command's ``rationale`` is non-empty on the wire; a model that gave no reason must not
        make the commit fail after the state is written (rule 1), so an empty one is filled here.
        ``phase`` is what the command was decided on (#405): the calibrator may hold a different
        prior for an early wake, which is the Core's business and never a source's.
        """
        now = self.clock()
        filled = [
            replace(
                draft,
                expires_at=(
                    self._expiry.deadline(draft, now)
                    if draft.expires_at is None
                    else draft.expires_at
                ),
                rationale=draft.rationale.strip() or f"{draft.type} to {draft.target}",
            )
            for draft in drafts
        ]
        reasons = expired(filled, self.horizon())
        positions = tuple(index for index, reason in enumerate(reasons) if reason is None)
        kept = [filled[index] for index in positions]
        withheld = tuple(reason for reason in reasons if reason is not None)
        return Issued(
            commands=tuple(kept),
            confidences=tuple(self._calibrator.calibrate(draft, phase=phase) for draft in kept),
            withheld=withheld,
            kept=positions,
        )

    def expiry_timer(self, command_id: str, expires_at: datetime) -> Delta:
        """The durable expiry timer of an issued command, due at ``expires_at`` plus the
        policy's grace (ADR-0011: silence is called only after the grace window)."""
        return timer_record(
            f"expiry:{command_id}",
            expires_at + self._expiry.grace,
            "pending",
            {"kind": COMMAND_EXPIRY, "command_id": command_id},
        )

    # ------------------------------------------------------------------ commit loop
    async def apply(
        self,
        space: str,
        build: Callable[[int], Awaitable[ActivationDecision]],
        *,
        trigger: str,
        confidences: Sequence[float] = (),
        dispatch_id: str | None = None,
        requested_by: str | None = None,
        causation_id: str | None = None,
        correlation_id: str | None = None,
        attempts: int = ATTEMPTS,
        initial: ActivationDecision | None = None,
    ) -> Handled:
        """Commit the decision ``build(version)`` returns, rebuilding it on a stale version.

        ``build`` reads state at ``version`` and returns a decision with
        ``expected_version=version``; a ``StaleDecision`` re-reads and rebuilds (rule 4). The
        space is marked first (rule 8). ``confidences`` are the commands' priors from ``issue``;
        each build's commands are learned from the space's labels before they are committed
        (#821), with their ``calibration/issued/`` records. ``initial`` is a build a caller made
        for the same version just before calling; it is reused when nothing changed since, and
        rebuilt otherwise.
        """
        await self.committer.mark_space(space)
        version = await self.state.version(space)
        priors = tuple(confidences)
        if initial is not None and initial.expected_version == version:
            built, confidences = await self._learned(space, initial, priors)
        else:
            built, confidences = await self._learned(space, await build(version), priors)
        # Keep the initial build optimistic. On contention, serialize the fresh
        # rebuild and commit so other facade writers cannot exhaust its retries.
        # Model proposal calls happen in the handlers, outside this section.
        # Holders and waiters retain the lock; idle spaces leave no cached lock.
        async with self._locks.setdefault(space, asyncio.Lock()):
            for attempt in range(attempts):
                fresh = await self.state.version(space)
                if fresh != version or attempt:
                    version = fresh
                    built, confidences = await self._learned(space, await build(version), priors)
                try:
                    applied = await self.committer.apply(
                        space,
                        built,
                        trigger=trigger,
                        confidences=confidences,
                        dispatch_id=dispatch_id,
                        requested_by=requested_by,
                        causation_id=causation_id,
                        correlation_id=correlation_id,
                    )
                except StaleDecision:
                    if attempt == attempts - 1:
                        raise
                    logger.info("v0 commit of %s found a newer version; rebuilding", trigger)
                    continue
                return Handled(decision=built, applied=applied, dispatch_id=dispatch_id)
            raise AssertionError("unreachable")

    async def _learned(
        self, space: str, built: ActivationDecision, priors: tuple[float, ...]
    ) -> tuple[ActivationDecision, tuple[float, ...]]:
        """``built`` with its commands' learned confidences and their calibration records (#821).

        ``priors`` are what ``issue`` gave the commands; the calibrator moves them by the space's
        outcome labels. The phase is the decision's own (``BasisRef("phase", FAST)`` on an early
        wake). A count mismatch is left to the Committer, which refuses it.
        """
        if (
            not priors
            and built.commands
            and all(draft.origin == "policy" for draft in built.commands)
        ):
            priors = tuple(self._calibrator.calibrate(draft) for draft in built.commands)
        if not built.commands or len(priors) != len(built.commands):
            return built, priors
        phase = (
            FAST if any(ref.kind == "phase" and ref.ref == FAST for ref in built.basis) else NORMAL
        )
        learned = await self._calibrator.learn(
            self.state,
            space,
            built.commands,
            priors,
            [command_id(built.decision_id, index) for index in range(len(built.commands))],
            phase=phase,
        )
        if learned.records:
            built = replace(built, deltas=(*built.deltas, *learned.records))
        return built, learned.confidences

    async def announce(self, space: str, version: int, *, trigger: str) -> None:
        """Tell the apps ``about_me`` changed (rule 7); idempotent per trigger and version."""
        await self.committer.emit(
            space,
            PPMA_MEMORY_UPDATED,
            {"view": ABOUT_ME, "version": version},
            message_id=emitted_id(trigger, PPMA_MEMORY_UPDATED, version),
        )

    # ------------------------------------------------------------------ surface reads
    async def entries(self, space: str) -> dict[str, Entry]:
        """Every stored entry of ``space`` by id (retired ones included)."""
        return {
            record.key.removeprefix(ENTRIES_PREFIX): Entry.model_validate(record.value)
            for record in await self.state.list(space, prefix=ENTRIES_PREFIX)
        }

    async def work(self, space: str) -> dict[str, WorkRecord]:
        """The open-work records of ``space`` by id."""
        return parse_work(await self.state.list(space, prefix=WORK_PREFIX))

    async def size(self, space: str) -> int:
        """The rendered size of both surfaces, in estimated tokens (plan §9.1 rule 6)."""
        entries = await self.entries(space)
        thresholds = await self.registry.thresholds()
        # The same bareness the trim's own ``Surfaces`` judges, open work included (#1112 F9).
        work = await load_open_work(self.state, space)
        external, internal = split(entries.values(), Thresholds(thresholds, self.threshold), work)
        return measure(render_surface(external, {}), render_surface(internal, {}))

    async def nodes_deltas(self, space: str, nodes: Sequence[Node]) -> tuple[Delta, ...]:
        """Skeleton deltas for ``nodes``, merged onto what the space already holds."""
        existing: dict[str, Node] = {}
        for node in nodes:
            record = await self.state.get(space, node_key(node.node_id))
            if record is not None:
                existing[node.node_id] = Node.model_validate(record.value)
        return skeleton_deltas(nodes, existing=existing)

    @staticmethod
    def work_delta(record: WorkRecord) -> Delta:
        """The state delta of one open-work record."""
        return Delta(key=record.key, value=record.model_dump(mode="json"))

    @staticmethod
    def timer_done(
        record_value: dict[str, object], *, status: str, at: datetime
    ) -> dict[str, object]:
        """A fired timer's record rewritten as ``completed`` or ``discarded`` (rule 3)."""
        return {**record_value, "status": status, "fired_at": at.isoformat()}


def label_delta(command_id: str, *, status: str, path: str, outcome_id: str) -> Delta:
    """The calibration label of an outcome (as the legacy pipeline records it)."""
    return records.label_delta(command_id, status=status, path=path, outcome_id=outcome_id)


def expired(commands: Sequence[CommandDraft], at: datetime) -> list[str | None]:
    """Per command, why it is already past its deadline at ``at`` (``None`` if it is not).

    A command whose deadline has passed when an app could first see it is never issued
    (ADR-0011: an expired command can only ever be answered ``expired``).
    """
    return [
        f"{command.type} for {command.target} expired at {command.expires_at.isoformat()}"
        f" (now {at.isoformat()})"
        if command.expires_at is not None and command.expires_at <= at
        else None
        for command in commands
    ]
