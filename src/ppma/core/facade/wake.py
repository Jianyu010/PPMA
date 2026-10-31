"""One Commander wake, committed once (plan §9.1 rules 4 and 5).

``Wake.run`` reads the space's wake records, asks the Commander once, and commits the decision:
calibrated commands with their open-work records and durable expiry timers, the dispatch, the
plan deltas, the plan check's markers and its one ``plan_check`` wake (#909, spec §14 rule 16),
the skeleton nodes, the deletion of the wake records it consumed, the closing of
the finished work it saw (``work.closed``, #377), and the retiring of the rule 2 episode of each
``user.request`` it answered (rule 14, #691). Before the
commit it re-reads the keys the Commander relied on, and (A22) looks for an entry its search would
now find but did not when the ask read the space; either reruns the ask (at most three times), any
other newer version only rebuilds the deltas. A failed ask is recorded and the wake records are
consumed, so a dead wake never loops.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from pydantic import ValidationError

from ppma.common.mission_protocol import TaskLifecycle
from ppma.core import effects, proactivity
from ppma.core.calibration import FAST, NORMAL
from ppma.core.commander import allowlist, mission_ops, receipts
from ppma.core.commander import held as held_missions
from ppma.core.commander.commander import Commander
from ppma.core.commander.filter_ops import FILTER_NOTICE_RATIONALE, FilterOp, FilterResult
from ppma.core.commander.filter_ops import apply as apply_filters
from ppma.core.commander.plan_check import (
    PLAN_CHECK_PREFIX,
    Gap,
    addressed,
    due,
    find_gaps,
    is_overrun,
    marker_key,
)
from ppma.core.commander.plan_ops import PlanResult, apply_ops, load_plans
from ppma.core.commander.plans import Plan, PlanOp
from ppma.core.commander.proposal import CommandProposal
from ppma.core.commander.tools import MANIFESTS_PREFIX, load_manifests
from ppma.core.commander.wakes import (
    PLAN_CHECK,
    WAKE_PREFIX,
    WokeBy,
    dispatch_proposers,
    wake_key,
    woke_by_from,
)
from ppma.core.commander.work import WORK_PREFIX, WorkRecord, closed, parse_all
from ppma.core.commit import (
    ASK_REFUSALS_PREFIX,
    CONVERSE_TURN,
    command_id,
    refusal_delta,
    refusal_prune_deltas,
)
from ppma.core.core import Handled
from ppma.core.decisions import (
    ActivationDecision,
    BasisRef,
    CommandDraft,
    DecisionKind,
    Delta,
    DispatchRequest,
)
from ppma.core.facade.commits import Commit, decision, decision_kind
from ppma.core.facade.dispatch_feedback import queued_commands
from ppma.core.facade.turns import recent_turns
from ppma.core.flow import state as flow_state
from ppma.core.flow.load import load_labeller
from ppma.core.ingestor.applying import core_actor
from ppma.core.ingestor.closeness import content_words, entry_tokens
from ppma.core.ingestor.progress import FAST_WAKE, progress_key
from ppma.core.ingestor.progress import parse as parse_progress
from ppma.core.ingestor.proposal import USER_REQUEST_WAKE, until_timer_key
from ppma.core.ingestor.surfaces import ENTRIES_PREFIX, entry_key
from ppma.core.ingestor.user_words import answered_requests
from ppma.core.mission_control import keys as mission_keys
from ppma.core.mission_control.models import DecisionStatus, MissionDecisionRequest, MissionTask
from ppma.core.mission_control.operations import MissionOperations
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.records import (
    COULD_NOT_ANSWER,
    INBOX_APP,
    NOTHING_TO_ADD,
    OWNER_SPACE,
    SYSTEM_SPACE,
)
from ppma.core.reply_language import ENGLISH, copy_instruction, select
from ppma.core.skeleton.nodes import Node, entry_node
from ppma.core.surface import holding
from ppma.core.surface.entry import Entry, EventSource, Hold
from ppma.core.surface.primitives import set_holder
from ppma.core.triggers import EventTrigger
from ppma.core.workers.route import Routed, route
from ppma.storage.ports.read import EventLedgerReader, StateRecord
from ppma_contracts.manifest import AppManifest
from ppma_contracts.standard import UI_ASK, USER_REQUEST

logger = logging.getLogger(__name__)

RERUNS = 3
"""How often a wake reruns its ask because a relied-on key changed meanwhile (spec §15).

Past it the wake neither asks again nor decides on what it read: it records that the surface
kept changing and consumes its records (``Wake._kept_changing``), so a writer active throughout
every ask costs one recorded outcome instead of an unbounded run of asks."""

COMMAND_EXPIRY = "command_expiry"

ANSWER_SCAN = 2000
"""How many ledger entries after a request ``Wake._feed_answers`` reads for its converse reply:
the reply is recorded seconds after the request, so it lies well inside this window."""


def _slots(commands: Sequence[CommandDraft], kept: Sequence[CommandDraft]) -> tuple[int, ...]:
    """Where each of ``kept`` sits in ``commands``, which it is an order-preserving subsequence of.

    A filter keeps a draft's place, so the slot a withheld draft vacated is never filled by the one
    after it. ``list.index`` cannot say this: it answers with the first *equal* draft, and the
    default path still issues an exact duplicate twice, so both ids would land on the first slot and
    the second command would lose its node link (review #405 F5).
    """
    found: list[int] = []
    slot = 0
    for draft in kept:
        while commands[slot] != draft:
            slot += 1
        found.append(slot)
        slot += 1
    return tuple(found)


def _events_of(wakes: Sequence[StateRecord]) -> tuple[str, ...]:
    """The event ids the wake records name, once, in order: what the receipts link to (#405 §3).

    A record written before ``WakeNote.events`` has none, and the wake then consults no receipt —
    the old behaviour, not a wrong one.
    """
    found: list[str] = []
    for record in wakes:
        named = record.value.get("events")
        if not isinstance(named, list):
            continue
        for event_id in named:
            if isinstance(event_id, str) and event_id not in found:
                found.append(event_id)
    return tuple(found)


def still_holds(seen: WorkRecord, now: WorkRecord | None) -> bool:
    """Whether a decision taken on ``seen`` still holds for the record as it is ``now`` (#834):
    the Commander read it as it is (it changed only before that read), or it was a notice or
    brief since reported shown (:func:`shown_meanwhile`)."""
    return now == seen or shown_meanwhile(seen, now)


def shown_meanwhile(seen: WorkRecord, now: WorkRecord | None) -> bool:
    """Whether the only change from ``seen`` to ``now`` is a notice or brief, open when the
    Commander read it, answered by a plain "shown" outcome (``WorkRecord.shown``, #834).

    Such a command asks nothing: that answer says it was shown, which a decision taken while it
    was open already assumed. It creates no separate ``answer`` wake (#721); the next substantive
    wake sees the answered record. A ``failed`` or ``expired`` answer, or one with a result or
    detail, can change what to do, so it
    still makes the Commander ask again, as does any other change to the record.
    """
    if now is None or not now.shown or seen.finished:
        return False
    update = {
        "status": now.status,
        "answer": now.answer,
        "answered_at": now.answered_at,
        "shown": now.shown,
    }
    return seen.model_copy(update=update) == now


class ReliedOnChanged(Exception):
    """The surface moved under the decision between its read and the commit.

    Either a key the Commander relied on changed, or an entry it never saw appeared: a negative
    conclusion ("nothing conflicts") is only as good as the set it searched (A22).
    """


@dataclass(frozen=True, slots=True)
class WakeInput:
    """What the facade adds to the wake records: kinds, refs and text of its own trigger."""

    kinds: tuple[str, ...] = ()
    refs: tuple[str, ...] = ()
    text: str = ""
    deltas: tuple[Delta, ...] = ()
    """Deltas the facade wants in the same commit (a fired timer's completion)."""


NO_INPUT = WakeInput()
"""A wake with nothing added by the facade (a plain surface change)."""


@dataclass(frozen=True, slots=True)
class _MissionWakes:
    """Only current Mission questions may inform an ask; stale ones retire with its commit."""

    shown: tuple[StateRecord, ...]
    stale: frozenset[str]
    deltas: tuple[Delta, ...]
    versions: Mapping[str, int | None]


@dataclass(frozen=True, slots=True)
class _GapCheck:
    """The plan check of one wake (#909): the due gaps, the markers and the plans as read before
    the ask (the post-decision check needs the plans as they will be after the commit)."""

    gaps: tuple[Gap, ...] = ()
    markers: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    plans: Mapping[str, Plan] = field(default_factory=dict)


NO_GAPS = _GapCheck()
"""A wake whose plan check found nothing (the common case: no gaps, no extra records)."""


@dataclass(slots=True)
class _Rewake:
    """The gaps one decision rewakes (#909): their lines and refs, joined in one wake record."""

    lines: list[str] = field(default_factory=list)
    refs: list[str] = field(default_factory=list)

    def add(self, gap: Gap) -> None:
        self.lines.append(gap.line)
        self.refs.append(gap.entry_id)
        if gap.plan_id is not None:
            self.refs.append(gap.plan_id)


def _stamp_marker(markers: Mapping[str, Mapping[str, Any]], gap: Gap) -> Mapping[str, Any] | None:
    """The gap's marker when it was written for the same stamp, else ``None`` (#909)."""
    marker = markers.get(marker_key(gap))
    if marker is not None and marker.get("stamp") == gap.stamp:
        return marker
    return None


def _marker_delta(
    gap: Gap,
    now: datetime,
    *,
    resolved: bool = False,
    rewoken: bool = False,
    gave_up: bool = False,
) -> Delta:
    """The gap's marker record (#909): the versions checked, and how far the matter got."""
    value: dict[str, Any] = {"stamp": gap.stamp, "at": now.isoformat()}
    if resolved:
        value["resolved"] = True
    if rewoken:
        value["rewoken"] = True
    if gave_up:
        value["gave_up"] = True
    return Delta(key=marker_key(gap), value=value)


def dedupe_markers(deltas: Sequence[Delta]) -> tuple[Delta, ...]:
    """One delta per key, the later one winning: a decision that answers a stale gap and makes it
    again as an overrun commits the overrun's marker alone (#971 review F3)."""
    return tuple({delta.key: delta for delta in deltas}.values())


class Wake:
    """Runs and commits Commander wakes for the facade."""

    def __init__(
        self,
        commit: Commit,
        commander: Commander,
        *,
        ids: Callable[[], str],
        ledger: EventLedgerReader | None = None,
        missions: MissionOperations | None = None,
    ) -> None:
        self._commit = commit
        self._commander = commander
        self._ids = ids
        self._ledger = ledger
        self._missions = missions

    async def due(self, space: str) -> list[StateRecord]:
        """The wake records of ``space``."""
        return list(await self._commit.state.list(space, prefix=WAKE_PREFIX))

    async def _mission_wakes(self, space: str, wakes: Sequence[StateRecord]) -> _MissionWakes:
        """Snapshot authority before asking, excluding stale requests from the model's context.

        The same decision consumes their wakes and blocks outstanding requests. Their versions
        join the normal optimistic check, so neither a newly resolved request nor changed owner
        authority can be overwritten while the Commander thinks (#1477 B6).
        """
        shown: list[StateRecord] = []
        stale: set[str] = set()
        deltas: list[Delta] = []
        versions: dict[str, int | None] = {}
        for wake in wakes:
            request_id = wake.value.get("mission_request_id")
            if not isinstance(request_id, str):
                shown.append(wake)
                continue
            request_key = mission_keys.decision_request_key(request_id)
            record = await self._commit.state.get(space, request_key)
            versions[request_key] = record.version if record is not None else None
            request = MissionDecisionRequest.model_validate(record.value) if record else None
            task = None
            if request is not None:
                task_key = mission_keys.task_key(request.task_id)
                found = await self._commit.state.get(space, task_key)
                versions[task_key] = found.version if found is not None else None
                task = MissionTask.model_validate(found.value) if found else None
            if (
                request is not None
                and request.status is DecisionStatus.READY
                and task is not None
                and task.lifecycle
                not in (TaskLifecycle.REVOKED, TaskLifecycle.COMPLETED, TaskLifecycle.FAILED)
                and (request.owner_epoch, request.task_revision)
                == (task.owner_epoch, task.task_revision)
            ):
                shown.append(wake)
                continue
            stale.add(wake.key)
            if request is not None and request.status not in (
                DecisionStatus.RESOLVED,
                DecisionStatus.BLOCKED,
            ):
                deltas.append(
                    Delta(
                        request_key,
                        request.model_copy(
                            update={
                                "status": DecisionStatus.BLOCKED,
                                "blocked_reason": "task authority changed or request is not ready",
                                "updated_at": self._commit.clock(),
                            }
                        ).model_dump(mode="json"),
                    )
                )
        return _MissionWakes(tuple(shown), frozenset(stale), tuple(deltas), versions)

    async def run(self, space: str, *, trigger: str, extra: WakeInput = NO_INPUT) -> Handled | None:
        """One wake; ``None`` when nothing woke the Commander (no records, nothing extra).

        The wake's phase comes from its own records (#405): a record whose kinds name a
        ``fast_event`` is an early wake, decided on a gate verdict before the event's content was
        read. It is offered a restricted tool set, its commands pass the Core's allowlist, its
        effects get a durable receipt, and its work records carry the phase.
        """
        # The last attempt's records and answer, for the terminal record: a wake whose relied-on
        # keys change on every attempt ends by recording that, never by raising (``RERUNS``).
        last_wakes: Sequence[StateRecord] = ()
        last_proposal: CommandProposal | None = None
        for _ in range(RERUNS):
            wakes = await self.due(space)
            last_wakes = wakes
            if not wakes and not extra.kinds:
                return None
            fast_wakes = [wake for wake in wakes if FAST_WAKE in wake.value.get("kinds", [])]
            if fast_wakes:
                # Consume only early wakes: unrelated normal work must retain its full review.
                wakes = fast_wakes[:8]
            missions = await self._mission_wakes(space, wakes)
            current_extra = replace(extra, deltas=(*extra.deltas, *missions.deltas))
            woke_by = woke_by_from(
                missions.shown, kinds=extra.kinds, refs=extra.refs, text=extra.text
            )
            # The owner's dial (#820): kinds the level does not decide on never reach the model;
            # a wake left with none is recorded as held, its records consumed.
            level = await proactivity.load(self._commit.state, space)
            kept = proactivity.allowed(level, woke_by.kinds)
            if woke_by.kinds and not kept:
                try:
                    return await self._held(
                        space,
                        wakes,
                        woke_by,
                        level,
                        trigger=trigger,
                        extra=current_extra,
                        mission_versions=missions.versions,
                    )
                except ReliedOnChanged:
                    continue
            if kept != woke_by.kinds:
                woke_by = woke_by.model_copy(update={"kinds": kept})
            phase = FAST if FAST_WAKE in woke_by.kinds else NORMAL
            waking_events = _events_of(missions.shown)
            events = waking_events
            woke_by = await self._with_feed_answers(space, woke_by, events, wakes)
            # What woke *this* wake. The work records it is about carry the events that first
            # raised them (``event_ids``), which for a long-running command is a request the
            # conversation has long moved past; the language is read off these alone (#1024
            # review F1).
            work = await self._commit.work(space)
            events = tuple(
                dict.fromkeys(
                    (
                        *waking_events,
                        *(
                            event_id
                            for ref in woke_by.plain_refs
                            if ref in work
                            for event_id in work[ref].event_ids
                        ),
                    )
                )
            )
            # An answer to an early query must not unlock mutations while the original
            # event still awaits jurisdiction. Carry the restriction through its intent.
            for event_id in events:
                progress_record = await self._commit.state.get(space, progress_key(event_id))
                progress = (
                    parse_progress(progress_record.value) if progress_record is not None else None
                )
                if progress is not None and progress.early is not None and progress.owed():
                    phase = FAST
                    break
            # Rule 16 (#909): what the Core found out of step between plans and what they are
            # about, among what woke us, joins the ask as lines the decision must answer.
            # An early wake (#405), or one forced FAST just above, installs no plan, so it is not
            # shown them.
            plan_check = NO_GAPS if phase == FAST else await self._plan_gaps(space, woke_by, work)
            if plan_check.gaps:
                woke_by = woke_by.model_copy(
                    update={"must_answer": tuple(gap.line for gap in plan_check.gaps)}
                )
            # The versions the Commander reads are taken *before* the ask: an entry intake rewrites
            # while the model is thinking must rerun the ask, not pass the pre-commit check.
            before = await self._surface_versions(space)
            entries_before = frozenset(key for key in before if key.startswith(ENTRIES_PREFIX))
            # A22: the words this wake's search reads (handoff §5.1), so an entry that appears
            # while the model is thinking can be held to whether it would have been found.
            entry_words = content_words([woke_by.text])
            manifests = await self._manifest_versions()
            tools = await load_manifests(self._commit.state) if phase == FAST else {}
            already = await self._receipts(space, events) if events else {}
            flows = await flow_state.versions(self._commit.state, space)
            original_events = []
            # Intake can extract a preference while missing the action in the same request.
            # Show the original request on this wake, with the usual event sensitivity stamp.
            if self._ledger is not None:
                for event_id in events:
                    entry = await self._ledger.get(space, event_id)
                    if entry is not None and (
                        phase == FAST
                        or (event_id in waking_events and entry.message.type == "user.request")
                    ):
                        original_events.append(entry.message)
            receipt_text = "\n".join(receipt.model_dump_json() for receipt in already.values())
            language = await self._write_language(space, waking_events)
            proposal = (
                await self._commander.wake(
                    space,
                    woke_by,
                    refresh=partial(self._late_answers, space, woke_by, _events_of(wakes), wakes),
                    fast=phase == FAST,
                    events=original_events,
                    # The waking request's own id is the one thing the model can cite for an
                    # action intake kept no entry for (#1695): it resolves as a premise.
                    waking_requests=tuple(
                        message.id
                        for message in original_events
                        if message.id in waking_events and message.type == USER_REQUEST
                    ),
                    receipt_text=receipt_text,
                    language=language,
                    # The 30-second budget is wake-relative, so it needs a wake record to measure
                    # from. A phase forced to FAST by a pending ingestion whose wake records have
                    # all been consumed (the work-record refs alone carry it) has none: the ask runs
                    # on the default budget rather than raising on an empty ``min`` (#405 F1).
                    deadline=(
                        min(datetime.fromisoformat(str(wake.value["at"])) for wake in wakes)
                        + timedelta(seconds=30)
                    )
                    if phase == FAST and wakes
                    else None,
                )
                if missions.shown or extra.kinds
                else CommandProposal(
                    review="Retired a stale Mission decision request without asking the Commander"
                )
            )
            last_proposal = proposal
            snapshot: dict[str, int | None] = dict(missions.versions)
            for key in proposal.relied_on:
                if key in snapshot:
                    continue  # Mission authority was captured before the ask, never after it.
                if key in before:
                    snapshot[key] = before[key]
                elif key.startswith("surface/"):
                    # Appeared during the ask: the commit-time check sees it and reruns.
                    snapshot[key] = None
                else:
                    snapshot[key] = (await self._versions(space, (key,)))[key]
            try:
                return await self._commit_proposal(
                    space,
                    proposal,
                    wakes,
                    snapshot,
                    entries_before=entries_before,
                    entry_words=entry_words,
                    manifests=manifests,
                    tools=tools,
                    already=already,
                    events=events,
                    waking_events=waking_events,
                    phase=phase,
                    flows=flows,
                    trigger=trigger,
                    extra=current_extra,
                    plan_check=plan_check,
                    stale_missions=missions.stale,
                )
            except ReliedOnChanged:
                logger.info(
                    "v0 wake on %s: the surface moved under the decision; asking again", trigger
                )
        return await self._kept_changing(
            space, last_wakes, last_proposal, trigger=trigger, extra=extra
        )

    async def _late_answers(
        self,
        space: str,
        woke_by: WokeBy,
        events: Sequence[str],
        wakes: Sequence[StateRecord],
    ) -> WokeBy:
        """The feed's answer may be recorded while the Commander decides: read it again before
        the repeat guard, never waiting for it (#815 review F5)."""
        if woke_by.answered_only:
            return woke_by
        return await self._with_feed_answers(space, woke_by, events, wakes)

    async def _with_feed_answers(
        self,
        space: str,
        woke_by: WokeBy,
        events: Sequence[str],
        wakes: Sequence[StateRecord],
    ) -> WokeBy:
        """``woke_by`` with the feed's answers to the waking inbox requests (ADR-0040, #810).

        ``answered_only`` (the repeat guard) holds only when every waking event is such an
        answered request: a folded wake may carry another event whose notice is not a repeat,
        and a record written before ``WakeNote.events`` names none, so it cannot be ruled out
        (#815 review F3).
        """
        if USER_REQUEST_WAKE not in woke_by.kinds or space != OWNER_SPACE:
            return woke_by
        answered = await self._feed_answers(space, (*events, *woke_by.plain_refs))
        if not answered:
            return woke_by
        every_record_named = all(
            isinstance(wake.value.get("events"), list) and wake.value["events"] for wake in wakes
        )
        only = bool(events) and every_record_named and set(events) <= set(answered)
        return woke_by.model_copy(
            update={"answered": tuple(answered.values()), "answered_only": only}
        )

    async def _feed_answers(self, space: str, refs: Sequence[str]) -> dict[str, str]:
        """The replies the PPMA inbox already gave the requests among ``refs``, by request id
        (ADR-0040, #810).

        A request from the request box is answered from memory by a converse turn beside its
        intake; the reply shares the request's id as correlation and is recorded after it. A
        reply that says the engine could not answer is no answer. A reply not yet recorded is
        not waited for: acting never waits on the answer.
        """
        if self._ledger is None:
            return {}
        found: dict[str, str] = {}
        for ref in dict.fromkeys(refs):
            request = await self._ledger.get(space, ref)
            if request is None:
                continue
            message = request.message
            if message.type != USER_REQUEST or message.source.app != INBOX_APP:
                continue
            reply = await self._reply_to(space, message.id, after=request.seq)
            # Neither "could not answer" nor an empty reply answered the user (#815 F7).
            if (
                reply is not None
                and not reply.startswith(COULD_NOT_ANSWER)
                and reply != NOTHING_TO_ADD
            ):
                found[message.id] = reply
        return found

    async def _write_language(self, space: str, events: Sequence[str]) -> str:
        """The framing bullet that makes the wake's ``ui.*`` texts follow the conversation's
        language (#1024), or empty when they already do.

        An English conversation carries no bullet — the framing is written in English, so the
        ask is unchanged and keeps its prompt-cache prefix — unless the user *asked* for
        English, which is worth saying when the conversation itself is in Chinese. The waking
        request's own turn decides when the wake has one; an app event follows the conversation's
        last clear turn (``facade.turns``: the same read the converse reply already makes),
        so a notice in an ongoing Chinese conversation is not suddenly English. A read that
        fails leaves the wake English rather than failing it.

        ``events`` are the wake records' own (``_events_of(missions.shown)``), never the
        provenance of the work the wake is about: a command issued on a Chinese request keeps
        that request among its ``event_ids`` for as long as it is open, and reading the language
        off it would answer a conversation that has since moved to English in Chinese (#1024
        review F1).
        """
        if self._ledger is None:
            return ""
        turns = await recent_turns(self._ledger, space)
        if not turns:
            return ""
        waking = set(events)
        chosen = next(
            (index for index in range(len(turns) - 1, -1, -1) if turns[index][0] in waking),
            len(turns) - 1,
        )
        selection = select(turns[chosen][1], recent=[text for _, text in turns[:chosen]])
        if selection.language == ENGLISH and selection.reason != "explicit":
            return ""
        return f"- {copy_instruction(selection)}\n"

    async def _reply_to(self, space: str, request_id: str, *, after: int) -> str | None:
        """The converse reply correlated with ``request_id``, recorded after seq ``after``."""
        assert self._ledger is not None
        end = after + ANSWER_SCAN
        # The reply is usually among the first entries after the request: read a small page
        # first and grow only while pages come back full (#815 review F6).
        size = 20
        while after < end:
            page = await self._ledger.read(space, after=after, limit=min(size, end - after))
            if not page:
                return None
            for entry in page:
                message = entry.message
                if (
                    message.type == CONVERSE_TURN
                    and message.correlation_id == request_id
                    and message.payload.get("role") == "assistant"
                ):
                    text = message.payload.get("text")
                    return text.strip() or None if isinstance(text, str) else None
            after = page[-1].seq
            size = min(size * 2, 500)
        return None

    async def _plan_gaps(
        self, space: str, woke_by: WokeBy, work: Mapping[str, WorkRecord]
    ) -> _GapCheck:
        """Rule 16 (#909): the gaps between the plans and the entries they are about, among what
        woke us, that no decision has answered or been rewoken for.

        The scope is the entry ids among the wake's plain refs plus the ``about`` entries of
        active plans that name any of them or that a ref names (a ``plan_check`` wake names its
        plans, so a gap whose entry is missing is still found on it, #971 review F4). When
        nothing that woke us names an entry or a plan (a timer, a lone work record) there are no
        gaps, and no markers are read.
        """
        refs = set(woke_by.plain_refs)
        if not refs:
            return NO_GAPS
        entries = await self._commit.entries(space)
        plans = await load_plans(self._commit.state, space)
        woke_entries = refs.intersection(entries)
        named_plans = refs.intersection(plans)
        if not woke_entries and not named_plans:
            return NO_GAPS
        scope = set(woke_entries)
        for plan in plans.values():
            if plan.active and (
                plan.plan_id in named_plans or woke_entries.intersection(plan.about)
            ):
                scope.update(plan.about)
        markers = {
            record.key: record.value
            for record in await self._commit.state.list(space, prefix=PLAN_CHECK_PREFIX)
        }
        found = find_gaps(entries, plans, work, scope=scope, now=self._commit.clock())
        gaps = due(found, markers)
        return _GapCheck(gaps, markers, plans)

    async def _receipts(self, space: str, events: Sequence[str]) -> dict[str, receipts.Receipt]:
        """The effects the waking events have already caused, by effect digest (#405 §3)."""
        found: dict[str, receipts.Receipt] = {}
        for event_id in events:
            prefix = f"{receipts.RECEIPTS_PREFIX}{event_id}/"
            for record in await self._commit.state.list(space, prefix=prefix):
                receipt = receipts.parse(record.value)
                if receipt is not None:
                    found.setdefault(receipt.digest, receipt)
        return found

    async def _versions(self, space: str, keys: Sequence[str]) -> dict[str, int | None]:
        found: dict[str, int | None] = {}
        for key in keys:
            record = await self._commit.state.get(space, key)
            found[key] = None if record is None else record.version
        return found

    async def _relied_on_changed(
        self, space: str, snapshot: Mapping[str, int | None], seen: Sequence[WorkRecord]
    ) -> bool:
        """Whether a key the Commander relied on changed since its read. ``snapshot`` holds the
        versions taken before the ask, so a work record is judged by the copy the Commander read
        (:func:`still_holds`, #834)."""
        current = await self._versions(space, tuple(snapshot))
        changed = [key for key in snapshot if current[key] != snapshot[key]]
        if not changed:
            return False
        by_key = {record.key: record for record in seen}
        if any(key not in by_key for key in changed):
            return True
        now = await self._commit.work(space)
        return not all(still_holds(by_key[key], now.get(by_key[key].id)) for key in changed)

    async def _entry_appeared(
        self, space: str, before: frozenset[str], words: frozenset[str]
    ) -> bool:
        """Whether an entry this wake's search would now find appeared while it was thinking (A22).

        A negative conclusion — "nothing conflicts", "the week is free" — is a statement about the
        set that was searched, so an addition to that set can falsify it while leaving every id the
        decision cited untouched: ``relied_on`` cannot name an entry that did not exist yet. The
        scope is the search's own, not the whole surface: for an entry that just appeared, the only
        way into that scope is §5.1's fourth step, lexical closeness, because the first three all
        match on an ID, a handle or a link the entry could not have had before it existed. So a new
        entry enters the read set exactly when it shares a content word with the wake:
        :func:`~ppma.core.ingestor.closeness.entry_tokens` against the wake's own words, the rule
        :func:`~ppma.core.retrieval.search.search_entries` applies.

        Checking the whole surface instead would be conservative in the wrong place: an intake that
        commits entries unrelated to this wake — another event arriving, or one still being
        ingested — would rerun every ask and, past ``RERUNS``, drop a decision nobody got wrong.
        Removals are not checked: an entry that left the surface can only take a constraint away.
        ``entry_tokens`` reads the whole claim and its data, so a hit cannot hide behind a preview.
        """
        if not words:
            return False
        for record in await self._commit.state.list(space, prefix=ENTRIES_PREFIX):
            if record.key in before:
                continue
            try:
                entry = Entry.model_validate(record.value)
            except ValidationError:  # pragma: no cover - a broken record is skipped, not fatal
                continue
            if entry_tokens(entry) & words:
                return True
        return False

    async def _manifest_versions(self) -> dict[str, int]:
        """Every app manifest's version: the tools a proposal was validated against."""
        found = await self._commit.state.list(SYSTEM_SPACE, prefix=MANIFESTS_PREFIX)
        return {record.key: record.version for record in found}

    async def _surface_versions(self, space: str) -> dict[str, int | None]:
        """Every ``surface/`` record's version (entries, work, plans), one read."""
        records = await self._commit.state.list(space, prefix="surface/")
        return {record.key: record.version for record in records}

    async def _commit_proposal(
        self,
        space: str,
        proposal: CommandProposal,
        wakes: Sequence[StateRecord],
        snapshot: dict[str, int | None],
        *,
        entries_before: frozenset[str],
        entry_words: frozenset[str],
        manifests: dict[str, int],
        tools: Mapping[str, AppManifest],
        already: Mapping[str, receipts.Receipt],
        events: Sequence[str],
        waking_events: Sequence[str],
        phase: str,
        flows: dict[str, int],
        trigger: str,
        extra: WakeInput,
        plan_check: _GapCheck = NO_GAPS,
        stale_missions: frozenset[str] = frozenset(),
    ) -> Handled:
        consumed = tuple(Delta(key=record.key, value=None) for record in wakes)
        # The missions whose reports this decision answered: read off the wake records and the
        # work records they name, never off what the model wrote, so an effect names its proposer
        # by construction (#774). The work is read fresh rather than off the ask's snapshot: a
        # dispatch another commit settled while the ask was in flight still proposed the effect
        # (#1813 F1), and only a dispatch is a mission (#1813 F2).
        work = parse_all(await self._commit.state.list(space, prefix=WORK_PREFIX))
        proposed_by = dispatch_proposers(wakes, work)
        # A failed ask decided nothing, so the finished work it read stays open: the next decision
        # that sees it settles it (#377), instead of the silence or answer vanishing unseen.
        if proposal.skipped is not None:
            return await self._record_failure(
                space, proposal, consumed, trigger=trigger, extra=extra
            )
        # The decision that woke us (the Ingestor's) is the readable cause of this one; a timer
        # or a surface version has no node to read.
        decision_id = self._ids()
        drafts: Sequence[CommandDraft] = proposal.commands
        plans: Sequence[PlanOp] = proposal.plans
        dispatch = proposal.dispatch
        event_sources = []
        # The Commander read the original request even if intake only kept part of it. Its
        # source must also travel with any resulting command for the flow policy to check.
        if self._ledger is not None:
            for event_id in events:
                entry = await self._ledger.get(space, event_id)
                if entry is not None and (
                    phase == FAST
                    or already
                    or (event_id in waking_events and entry.message.type == "user.request")
                ):
                    event_sources.append(
                        EventSource(app=entry.message.source.app, type=entry.message.type)
                    )
        blocked: tuple[str, ...] = ()
        if phase == FAST:
            # §4: an early wake tells the user or asks them, and nothing else. A plan or a
            # mission is decided on content nobody has read yet, so both wait for the wake the
            # finished ingestion brings; the reasons are named, never silently dropped.
            drafts, blocked = allowlist.withheld(drafts, tools)
            if plans:
                blocked = (*blocked, "a plan cannot be installed before the event is read")
                plans = ()
            if dispatch is not None:
                blocked = (*blocked, "a mission cannot be dispatched before the event is read")
                dispatch = None
        filter_ops: Sequence[FilterOp] = proposal.filters
        if phase == FAST and filter_ops:
            blocked = (*blocked, "an intake filter cannot change before the event is read")
            filter_ops = ()
            # Its notice would tell the user of a filter that is not set.
            drafts = [draft for draft in drafts if draft.rationale != FILTER_NOTICE_RATIONALE]
        # §3: an effect this event already caused is not issued again, however settled its work
        # record is by now (the early wake's answer is long in by the time ingestion finishes).
        drafts, duplicates = receipts.withheld(drafts, already, fast=phase == FAST)
        issued = self._commit.issue(drafts, phase=phase)
        now = self._commit.clock()
        command_ids = [command_id(decision_id, index) for index in range(len(issued.commands))]
        # ``nodes`` aligns ids with the drafts the decision kept: a withheld draft keeps its place.
        slots = _slots(proposal.commands, drafts)
        aligned = [""] * len(proposal.commands)
        for issued_id, position in zip(command_ids, issued.kept, strict=True):
            aligned[slots[position]] = issued_id
        dispatch_id = self._ids() if dispatch is not None else None
        plan_result = await apply_ops(
            self._commit.state,
            space,
            plans,
            decision_id=decision_id,
            now=now,
            proposed_by=proposed_by,
        )
        # Read again in every build (ADR-0042): a hold committed meanwhile makes this commit
        # stale, and the rebuilt lift must release the event that hold just added.
        filter_result = FilterResult()
        # Rule 16 (#909): the markers for the due gaps the decision was shown, and one
        # ``plan_check`` wake for those it did not answer (plus any gap of the ``next_at >
        # until`` kind it created itself, case (c)). A failed ask never reaches here, so the
        # gaps stay due on the next wake. An early wake may install no plan (§4 above), so it
        # writes no marker either: the gaps stay due for the wake the finished ingestion brings.
        gap_deltas: tuple[Delta, ...] = ()
        gap_unmet: tuple[BasisRef, ...] = ()
        if phase != FAST:
            gap_deltas, gap_unmet = await self._plan_check_deltas(
                space, plan_check, plan_result, issued.commands, now=now
            )
        rationale = proposal.rationale
        if blocked:
            rationale = f"{rationale} — not issued on an early wake: {'; '.join(blocked)}"
        if duplicates:
            rationale = f"{rationale} — already issued for this event: {'; '.join(duplicates)}"
        if issued.withheld:
            rationale = f"{rationale} — not issued: {'; '.join(issued.withheld)}"
        if plan_result.notes:
            rationale = f"{rationale} — plans: {'; '.join(plan_result.notes)}"
        basis = (*proposal.basis, *plan_result.unmet, *gap_unmet)
        if phase == FAST:
            # Provenance (§4): how this decision was reached is part of the decision, and the
            # wake that follows the ingestion reads it rather than guessing.
            basis = (*basis, BasisRef("phase", FAST))

        mission_sends = False
        prepared_commands = issued.commands

        async def build(version: int) -> ActivationDecision:
            nonlocal filter_result, mission_sends, issued
            # A CAS retry re-routes against fresh state; do not reuse an earlier attempt's
            # queue notice if that Worker became idle before this build.
            issued = replace(issued, commands=prepared_commands)
            if await self._relied_on_changed(space, snapshot, proposal.work):
                raise ReliedOnChanged
            if await self._entry_appeared(space, entries_before, entry_words):
                raise ReliedOnChanged
            if (issued.commands or plans) and await self._manifest_versions() != manifests:
                # An app re-registered while the model was thinking: its tools may have changed.
                raise ReliedOnChanged
            if (
                issued.commands or plans or dispatch or proposal.flow_pending
            ) and await flow_state.versions(self._commit.state, space) != flows:
                # The owner changed a clearance or a label: rule 13 must see the new answer.
                raise ReliedOnChanged
            if filter_ops:
                filter_result = await apply_filters(
                    self._commit.state, space, filter_ops, decision_id=decision_id, now=now
                )
            filtered = (
                f" — filters: {'; '.join(filter_result.notes)}" if filter_result.notes else ""
            )
            mission_deltas: tuple[Delta, ...] = ()
            mission_notes = proposal.mission_notes
            mission_sends = False
            if proposal.missions and phase != FAST and self._missions is not None:
                mission_deltas, notes, mission_sends = await mission_ops.plan(
                    self._missions, space, proposal.missions
                )
                mission_notes = (*mission_notes, *notes)
            elif proposal.missions:
                mission_notes = (*mission_notes, "Mission controls unavailable in this decision")
            if mission_notes:
                issued = replace(
                    issued,
                    commands=tuple(
                        replace(
                            draft, args={**draft.args, "body": mission_ops.feedback(mission_notes)}
                        )
                        if draft.core_notice
                        else draft
                        for draft in issued.commands
                    ),
                )
            deltas: list[Delta] = [
                *mission_deltas,
                *extra.deltas,
                *consumed,
                *plan_result.deltas,
                *filter_result.deltas,
                *gap_deltas,
            ]
            for wake in wakes:
                request_id = wake.value.get("mission_request_id")
                if not isinstance(request_id, str) or wake.key in stale_missions:
                    continue
                request_record = await self._commit.state.get(
                    space, mission_keys.decision_request_key(request_id)
                )
                if request_record is None:
                    raise ReliedOnChanged
                request = MissionDecisionRequest.model_validate(request_record.value)
                task_record = await self._commit.state.get(
                    space, mission_keys.task_key(request.task_id)
                )
                task = MissionTask.model_validate(task_record.value) if task_record else None
                if task is None or (request.owner_epoch, request.task_revision) != (
                    task.owner_epoch,
                    task.task_revision,
                ):
                    raise ReliedOnChanged
                deltas.append(
                    Delta(
                        request_record.key,
                        request.model_copy(
                            update={
                                "status": DecisionStatus.RESOLVED,
                                "resolution_ref": "decision:" + decision_id,
                                "updated_at": now,
                            }
                        ).model_dump(mode="json"),
                    )
                )
            # ADR-0041 point 5: a dispatch runs on its Worker, or waits on it while it is busy.
            run = dispatch
            waiting = ""
            if dispatch is not None and dispatch_id is not None and self._commit.committer.workers:
                routed = await self._route(
                    space,
                    dispatch,
                    version=version,
                    events=events,
                    decision_id=decision_id,
                    dispatch_id=dispatch_id,
                    at=now,
                )
                deltas.extend(routed.deltas)
                run = routed.request if routed.run else None
                if not routed.run:
                    waiting = f" — the mission waits for the one running on {routed.key}"
                    issued = replace(
                        issued,
                        commands=queued_commands(issued.commands, dispatch, routed.waiting_for),
                    )
            if (phase == FAST or already) and issued.commands:
                deltas.extend(
                    receipts.deltas(
                        issued.commands,
                        command_ids,
                        events,
                        decision_id=decision_id,
                        at=now,
                    )
                )
            if proposal.flow_pending:
                current = await flow_state.load(self._commit.state, space)
                deltas.extend(flow_state.pending_deltas(proposal.flow_pending, current, at=now))
            seen = {record.id: record for record in proposal.work}
            settled = closed(seen.values(), seen, at=now)
            deltas.extend(self._commit.work_delta(record) for record in settled)
            # A held mission lives only while the work that held it is open (#839): it is
            # deleted in the wake that leaves nothing of that work waiting. A settled record is
            # not enough on its own — a decision may hold a mission on several commands, and one
            # of them settling must not drop the hold the others still justify (#839 F1) — so the
            # held record's own ``waiting_on`` is what decides. The same record goes in the wake
            # that dispatches the mission on one of those answers while a sibling is still open:
            # the answer it waited on now serves a live dispatch, so the hold is over and the row
            # must not sit beside it (#839 review F3).
            dispatched_on = (
                set(woke_by_from(wakes, kinds=extra.kinds, refs=extra.refs).plain_refs)
                if dispatch is not None
                else set()
            )
            if settled or dispatched_on:
                waiting_open = (
                    {
                        work_id
                        for work_id, record in seen.items()
                        if record.status == "open" and work_id not in {done.id for done in settled}
                    }
                    if settled
                    else set()
                )
                stored = await held_missions.load(self._commit.state, space)
                deltas.extend(
                    Delta(held_missions.key(held_id), None)
                    for held_id, mission in stored.items()
                    if held_id != decision_id
                    and (
                        (settled and not waiting_open.intersection(mission.waiting_on))
                        or dispatched_on.intersection(mission.waiting_on)
                    )
                )
            if proposal.held_dispatch is not None and phase != FAST:
                waiting_on = tuple(
                    aligned[position]
                    for position in proposal.held_dispatch.waiting
                    if 0 <= position < len(aligned) and aligned[position]
                )
                if waiting_on:
                    deltas.append(
                        held_missions.delta(
                            decision_id,
                            goal=proposal.held_dispatch.goal,
                            title=proposal.held_dispatch.title,
                            about=proposal.held_dispatch.about,
                            waiting_on=waiting_on,
                            at=now,
                        )
                    )
            for issued_id, draft in zip(command_ids, issued.commands, strict=True):
                deltas.append(
                    self._commit.work_delta(
                        WorkRecord(
                            kind="command",
                            id=issued_id,
                            about=draft.about,
                            target=draft.target,
                            type=draft.type,
                            title=f"{draft.type} to {draft.target}",
                            issued_at=now,
                            decision_id=decision_id,
                            expires_at=draft.expires_at,
                            asks_in_row=draft.asks_in_row,
                            answers_to=draft.answers_to,
                            proposed_by=proposed_by,
                            event_ids=tuple(events),
                            # This record's own events (``event_ids`` above), and no one else's:
                            # ``events`` already carries those of the work the wake is about, while
                            # copying every other open record's sources would lend the next wake
                            # flows that never informed this decision, and rule 13 would withhold
                            # commands that are fine (review #405 F6).
                            event_sources=tuple(dict.fromkeys(event_sources)),
                            phase=phase,
                            question=ask_question(draft),
                            options=ask_options(draft),
                        )
                    )
                )
                if draft.expires_at is not None:
                    deltas.append(self._commit.expiry_timer(issued_id, draft.expires_at))
                if proposed_by:
                    # What the app must say became of this effect, and until when (#774, #1809).
                    deltas.append(
                        effects.record(
                            effects.issued(issued_id, draft, proposed_by=proposed_by, now=now)
                        )
                    )
            if run is not None and dispatch_id is not None:
                deltas.append(
                    self._commit.work_delta(
                        WorkRecord(
                            kind="dispatch",
                            id=dispatch_id,
                            about=run.sources,
                            goal=run.goal,
                            title=run.title,
                            issued_at=now,
                            decision_id=decision_id,
                            expires_at=run.deadline,
                            answers_to=run.answers_to,
                            proposed_by=proposed_by,
                            phase=phase,
                        )
                    )
                )
            kind = decision_kind(deltas, issued.commands, run)
            nodes = replace(proposal, plans=tuple(plans), dispatch=run).nodes(
                decision_id,
                kind.value,
                caused_by=wakes[0].key.removeprefix(WAKE_PREFIX) if wakes else trigger,
                at=now,
                command_ids=aligned,
                dispatch_id=dispatch_id,
                plans=plan_result.plans,
            )
            held = (
                _Answered()
                if phase == FAST
                else await self._holds(
                    space, proposal, aligned, decision_id=decision_id, trigger=trigger
                )
            )
            deltas.extend(held.deltas)
            nodes = (*nodes, *held.nodes)
            answered = (
                _Answered()
                if phase == FAST
                else await self._answered(
                    space, wakes, proposal, decision_id=decision_id, trigger=trigger
                )
            )
            deltas.extend(answered.deltas)
            nodes = (*nodes, *answered.nodes)
            deltas.extend(await self._commit.nodes_deltas(space, nodes))
            return decision(
                decision_id,
                rationale=f"{rationale}{filtered}{waiting}{answered.note}"
                + (" — " + "; ".join(mission_notes) if mission_notes else ""),
                basis=basis,
                deltas=deltas,
                commands=issued.commands,
                dispatch=run,
                expected_version=version,
            )

        handled = await self._commit.apply(
            space,
            build,
            trigger=trigger,
            confidences=issued.confidences,
            dispatch_id=dispatch_id,
            requested_by="ppma" if dispatch_id is not None else None,
        )
        handled = replace(handled, mission_work=mission_sends)
        if not filter_result.released or self._ledger is None:
            return handled
        # ADR-0042: a lift reads its newest held events again, as ordinary events; the Runtime
        # queues them once this commit (the lift) is in.
        released: list[EventTrigger] = []
        for event_id in filter_result.released:
            entry = await self._ledger.get(space, event_id)
            if entry is not None:
                released.append(EventTrigger(space=space, seq=entry.seq, message=entry.message))
        return replace(handled, released=tuple(sorted(released, key=lambda item: item.seq)))

    async def _plan_check_deltas(
        self,
        space: str,
        check: _GapCheck,
        plan_result: PlanResult,
        commands: Sequence[CommandDraft],
        *,
        now: datetime,
    ) -> tuple[tuple[Delta, ...], tuple[BasisRef, ...]]:
        """Rule 16's commit side (#909): a marker per due gap — ``resolved`` when the decision
        answered it, ``rewoken`` with one ``plan_check`` wake when it did not, ``gave_up`` (and
        an unmet basis ref) when it was already rewoken and stayed unanswered — plus, for every
        plan the decision touched, the marker and wake of a new stale gap of the
        ``next_at > until`` kind it created itself (case (c))."""
        marker_deltas: list[Delta] = []
        unmet: list[BasisRef] = []
        rewake = _Rewake()
        for gap in check.gaps:
            seen = _stamp_marker(check.markers, gap)
            if addressed(gap, plan_result.plans, commands):
                marker_deltas.append(_marker_delta(gap, now, resolved=True))
            elif seen is None or not seen.get("rewoken"):
                marker_deltas.append(_marker_delta(gap, now, rewoken=True))
                rewake.add(gap)
            else:
                marker_deltas.append(_marker_delta(gap, now, resolved=True, gave_up=True))
                unmet.append(
                    BasisRef("unmet", f"plan_check.{gap.key}", "still no plan after a second wake")
                )
        for gap in await self._new_overruns(space, check, plan_result, now=now):
            marker_deltas.append(_marker_delta(gap, now, rewoken=True))
            rewake.add(gap)
        if rewake.lines:
            marker_deltas.append(
                Delta(
                    key=wake_key(self._ids()),
                    value={
                        "kinds": [PLAN_CHECK],
                        "refs": list(rewake.refs),
                        "at": now.isoformat(),
                        "text": "\n".join(rewake.lines),
                    },
                )
            )
        return dedupe_markers(marker_deltas), tuple(unmet)

    async def _new_overruns(
        self, space: str, check: _GapCheck, plan_result: PlanResult, *, now: datetime
    ) -> tuple[Gap, ...]:
        """The stale gaps of the ``next_at > until`` kind this decision created (#909, case (c)):
        for every plan it touched, checked against the plans as they will be after this commit
        and the entries as they stand, one per plan and entry no marker has shown yet."""
        scope = {entry_id for plan in plan_result.plans for entry_id in plan.about}
        if not scope:
            return ()
        plans_after = {**check.plans, **{plan.plan_id: plan for plan in plan_result.plans}}
        entries = await self._commit.entries(space)
        work = await self._commit.work(space)
        found: list[Gap] = []
        for gap in find_gaps(entries, plans_after, work, scope=scope, now=now):
            if not is_overrun(gap, entries, plans_after, now=now):
                continue
            seen = _stamp_marker(check.markers, gap)
            if seen is not None and (seen.get("rewoken") or seen.get("resolved")):
                continue
            found.append(gap)
        return tuple(found)

    async def _route(
        self,
        space: str,
        dispatch: DispatchRequest,
        *,
        version: int,
        events: Sequence[str],
        decision_id: str,
        dispatch_id: str,
        at: datetime,
    ) -> Routed:
        """The Worker a dispatch runs on, read at the decision's version (ADR-0041 point 5)."""
        state = self._commit.state
        return await route(
            state,
            space,
            dispatch,
            version=version,
            entries=await self._commit.entries(space),
            thresholds=await PluginRegistry(state).thresholds(),
            labeller=await load_labeller(state, space),
            woke=(),
            events=events,
            decision_id=decision_id,
            dispatch_id=dispatch_id,
            at=at,
            compact_factor=self._commit.committer.worker_settings.compact_factor,
            compact_floor=self._commit.committer.worker_settings.compact_floor,
            cap=self._commit.committer.worker_settings.cap,
        )

    async def _holds(
        self,
        space: str,
        proposal: CommandProposal,
        aligned: Sequence[str],
        *,
        decision_id: str,
        trigger: str,
    ) -> "_Answered":
        """Rule 15's holder changes (ADR-0039), with the ids of the commands that made them; a
        change whose command was withheld at issue is dropped."""
        if not proposal.holds:
            return _Answered()
        entries = await self._commit.entries(space)
        now = self._commit.clock()
        actor = core_actor(trigger, at=now)
        changed: dict[str, None] = {}
        for change in proposal.holds:
            command = aligned[change.command] if change.command is not None else None
            if change.command is not None and not command:
                continue
            entry = entries.get(change.entry_id)
            if entry is None or not entry.active or entry.hold is None:
                continue
            hold = held_after(entry.hold, change.kind, command, decision_id=decision_id, now=now)
            if hold != entry.hold:
                set_holder(entries, actor, entry.entry_id, hold)
                changed[entry.entry_id] = None
        if not changed:
            return _Answered()
        return _Answered(
            deltas=tuple(
                Delta(key=entry_key(entry_id), value=entries[entry_id].model_dump(mode="json"))
                for entry_id in changed
            ),
            nodes=tuple(entry_node(entries[entry_id]) for entry_id in changed),
        )

    async def _answered(
        self,
        space: str,
        wakes: Sequence[StateRecord],
        proposal: CommandProposal,
        *,
        decision_id: str,
        trigger: str,
    ) -> "_Answered":
        """Rule 14 (#691): the request episodes this decision answered, retired by the Core.

        The episodes are among the refs of the consumed ``user_request`` wake records (the entries
        the request's intake changed); one a plan of this decision is bound to stays.
        """
        named = [
            str(ref)
            for record in wakes
            if USER_REQUEST_WAKE in record.value.get("kinds", ())
            for ref in record.value.get("refs", ())
        ]
        if not named:
            return _Answered()
        entries = await self._commit.entries(space)
        keep = {entry_id for op in proposal.plans for entry_id in op.about}
        actor = core_actor(trigger, at=self._commit.clock())
        retired = answered_requests(entries, named, actor, decision_id=decision_id, keep=keep)
        if not retired:
            return _Answered()
        deltas: list[Delta] = []
        for entry in retired:
            deltas.append(Delta(key=entry_key(entry.entry_id), value=entry.model_dump(mode="json")))
            timer = await self._commit.state.get(space, until_timer_key(entry.entry_id))
            if timer is not None and timer.value.get("status") == "pending":
                deltas.append(Delta(key=timer.key, value={**timer.value, "status": "discarded"}))
        ids = ", ".join(entry.entry_id for entry in retired)
        return _Answered(
            deltas=tuple(deltas),
            nodes=tuple(entry_node(entry) for entry in retired),
            note=f" — rule 14: answered, retired {ids}",
        )

    async def _held(
        self,
        space: str,
        wakes: Sequence[StateRecord],
        woke_by: WokeBy,
        level: proactivity.Level,
        *,
        trigger: str,
        extra: WakeInput,
        mission_versions: Mapping[str, int | None] | None = None,
    ) -> Handled:
        """The dial held this wake (#820): its records consumed, no model call, and a held
        record the owner's counts read (older ones pruned)."""
        decision_id = self._ids()
        now = self._commit.clock()
        rationale = f"proactivity is {level.name}: not deciding on {', '.join(woke_by.kinds)}"
        held = [
            (row.key, row.value)
            for row in await self._commit.state.list(space, prefix=proactivity.HELD_PREFIX)
        ]
        deltas = (
            *extra.deltas,
            *(Delta(key=record.key, value=None) for record in wakes),
            proactivity.held_delta(decision_id, woke_by.kinds, at=now),
            *proactivity.expired_held(held, now),
        )

        async def build(version: int) -> ActivationDecision:
            if mission_versions and await self._relied_on_changed(space, mission_versions, ()):
                raise ReliedOnChanged
            return decision(
                decision_id,
                rationale=rationale,
                basis=(BasisRef("owner", f"proactivity:{level.name}"),),
                deltas=deltas,
                expected_version=version,
            )

        logger.info("v0 wake on %s held: %s", trigger, rationale)
        return await self._commit.apply(space, build, trigger=trigger)

    async def _kept_changing(
        self,
        space: str,
        wakes: Sequence[StateRecord],
        proposal: CommandProposal | None,
        *,
        trigger: str,
        extra: WakeInput,
    ) -> Handled:
        """Record a wake whose relied-on keys changed on every attempt, and stop asking.

        ``RERUNS`` bounds how often one wake reruns its ask (spec §15): a change to an entry or a
        work record the decision relied on discards that decision and the wake asks again on the
        newer surface. An owner - or an app catching up - writing throughout every ask would
        otherwise rerun without end, and the wake had no outcome to report when the bound ran out:
        it raised, and the lane recorded that as a failure with nothing the owner could read. The
        last attempt is recorded instead. Its wake records are consumed so the same ones cannot
        drive the asks again, no command is issued, and no failure event is written: nothing
        failed, the surface was never still. A change still pending wakes the Commander again on
        its own trigger; this record never re-asks by itself.
        """
        decision_id = self._ids()
        reason = f"the surface kept changing while PPMA was reading it ({RERUNS} attempts)"
        rationale = f"could not decide on {trigger} because {reason}; nothing was published"
        basis: tuple[BasisRef, ...] = (
            *(proposal.basis if proposal is not None else ()),
            BasisRef("surface", trigger, reason),
        )
        deltas = (
            *extra.deltas,
            *(Delta(key=record.key, value=None) for record in wakes),
        )

        async def build(version: int) -> ActivationDecision:
            return decision(
                decision_id,
                rationale=rationale,
                basis=basis,
                deltas=deltas,
                expected_version=version,
            )

        logger.warning("v0 wake on %s: %s; recording it instead of asking again", trigger, reason)
        return await self._commit.apply(space, build, trigger=trigger)

    async def _record_failure(
        self,
        space: str,
        proposal: CommandProposal,
        consumed: tuple[Delta, ...],
        *,
        trigger: str,
        extra: WakeInput,
    ) -> Handled:
        """Rule 9: the failed ask is recorded and its wake records consumed, nothing issued."""
        reason = proposal.skipped or "the Commander's ask failed"
        decision_id = self._ids()
        rationale = f"could not decide on {trigger} because {reason}"
        basis: list[BasisRef] = [*proposal.basis, BasisRef("failure", trigger, reason)]
        deltas: list[Delta] = [*extra.deltas, *consumed]
        if proposal.refusal is not None:
            basis.append(BasisRef("refusal", proposal.refusal.engine, proposal.refusal.note()))
            deltas.append(
                refusal_delta(
                    decision_id,
                    at=self._commit.clock(),
                    trigger=trigger,
                    refusal=proposal.refusal,
                )
            )

        async def build(version: int) -> ActivationDecision:
            # The prune set is read per attempt, so a retried commit never deletes a stale key.
            prune: list[Delta] = []
            if proposal.refusal is not None:
                existing = await self._commit.state.list(space, prefix=ASK_REFUSALS_PREFIX)
                prune = refusal_prune_deltas([record.key for record in existing])
            return decision(
                decision_id,
                rationale=rationale,
                basis=basis,
                deltas=[*deltas, *prune],
                expected_version=version,
            )

        handled = await self._commit.apply(space, build, trigger=trigger)
        await self._commit.committer.failure_event(
            space, trigger=trigger, reason=reason, decision_id=decision_id
        )
        return handled


def held_after(
    hold: Hold, kind: str, command: str | None, *, decision_id: str, now: datetime
) -> Hold:
    """The holder record after one of rule 15's changes."""
    if kind == "claim" and command is not None:
        return holding.claimed(hold, command, now=now)
    if kind == "ask" and command is not None:
        return holding.ask_issued(hold, command)
    if kind == "internal":
        return holding.claimed_internally(hold, decision_id, now=now)
    if kind == "release":
        return holding.released(hold, trigger=command or f"decision:{decision_id}", now=now)
    return hold


def ask_question(draft: CommandDraft) -> str:
    """A ``ui.ask``'s question, kept on its work record (#690); ``""`` for other commands."""
    if draft.type != UI_ASK:
        return ""
    return str(draft.args.get("question", ""))


def ask_options(draft: CommandDraft) -> tuple[str, ...]:
    """The options a ``ui.ask`` offered, kept on its work record (#1119 F15); ``()`` otherwise."""
    options = draft.args.get("options") if draft.type == UI_ASK else None
    if not isinstance(options, list):
        return ()
    return tuple(str(option) for option in options)


@dataclass(frozen=True, slots=True)
class _Answered:
    """What retiring the answered request episodes adds to a decision's commit."""

    deltas: tuple[Delta, ...] = ()
    nodes: tuple[Node, ...] = ()
    note: str = ""


def noop(decision_id: str, rationale: str, *, basis: Sequence[BasisRef] = ()) -> ActivationDecision:
    """A NOOP decision (nothing committed) for a trigger that needs no work."""
    return ActivationDecision(
        decision_id=decision_id,
        kind=DecisionKind.NOOP,
        rationale=rationale,
        basis=tuple(basis) or (BasisRef("trigger", decision_id),),
    )
