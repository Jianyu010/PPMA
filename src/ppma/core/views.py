"""Read-only renderers behind the API's snapshot reads (docs/contract.md §8; spec §16).

``about_me`` is the external surface: the space's active entries at or above the surface threshold
(statement id = entry id, text = the claim text, ``user``/``app`` origins as stated, everything
else ``inferred``; ``editable`` unless it is work its app holds, since the owner may correct any
other statement, #1032); its version is the space version. ``explain`` reads the skeleton for the
readable summary and steps. Dispatches and manifests read their state records.
"""

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from ppma.core import records
from ppma.core.artifacts import MissionArtifacts
from ppma.core.commander.held import HeldMission
from ppma.core.commander.held import load as load_held_missions
from ppma.core.commander.plan_ops import parse_plans
from ppma.core.commander.plans import PLANS_PREFIX, Plan, Step, first_occurrence
from ppma.core.commander.tools import load_manifests
from ppma.core.commander.work import WORK_PREFIX, WorkRecord, parse_all
from ppma.core.commit import CONVERSE_TURN
from ppma.core.feed import feed_items
from ppma.core.flow.import_labels import import_label
from ppma.core.ingestor.surfaces import load_open_work
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.skeleton.explain import explain
from ppma.core.surface.challenges import challenges
from ppma.core.surface.entry import Entry, Origin
from ppma.core.surface.render import split
from ppma.storage.ports.read import EventLedgerReader, FileReader, StateReader, StateRecord
from ppma_contracts.dispatches import DispatchList, DispatchStatus, DispatchView
from ppma_contracts.envelope import Message, ResourceRef
from ppma_contracts.explain import Explanation
from ppma_contracts.flow import Sensitivity
from ppma_contracts.held_missions import (
    HeldMissionsResponse,
    HeldMissionView,
    HeldMissionWaiting,
)
from ppma_contracts.manifest import AppManifest
from ppma_contracts.memory import (
    ABOUT_ME,
    MemoryView,
    MemoryViewList,
    MemoryViewSummary,
    Statement,
    StatementOrigin,
)
from ppma_contracts.plans import PlanNextStep, PlansResponse, PlanStatus, PlanView
from ppma_contracts.standard import IMPORT_ITEM, UI_ASK, USER_REQUEST, UiAskResult

ENTRIES_PREFIX = "surface/entries/"
WAKE_PREFIX = "surface/wake/"
NODES_PREFIX = "skeleton/nodes/"
RECENT_WINDOW = 1000
"""How many of the newest ledger entries ``recent_requests`` reads first; it doubles as needed."""
_DISPATCHES_PREFIX = "dispatches/"
_EPOCH = datetime.min.replace(tzinfo=UTC)
"""What an undated held mission sorts as (the oldest possible time)."""

_ORIGINS: Mapping[Origin, StatementOrigin] = {
    Origin.USER: StatementOrigin.USER,
    Origin.APP: StatementOrigin.APP,
}


def _waiting_text(item: WorkRecord, manifests: Mapping[str, AppManifest]) -> str:
    """What the owner reads for one waiting record (#839 F2): the question, or what is read.

    A query or read has no question the owner could answer, and every command's title is the raw
    ``type to target`` the Core records for it, so the app's own words for the tool are used —
    what PPMA is waiting on, not an id — and the app's display name when the tool has none.
    """
    if item.question:
        return item.question
    target = item.target or ""
    kind = item.type or ""
    manifest = manifests.get(target) if target else None
    tool = (
        next((tool for tool in manifest.tools if tool.name == kind), None)
        if manifest is not None
        else None
    )
    if tool is not None and tool.description.strip():
        return tool.description.strip()
    if not kind:
        return item.title
    app = (manifest.display_name if manifest is not None else "") or target
    return f"{kind.rsplit('.', 1)[-1].replace('_', ' ')} from {app}"


class Views:
    """Snapshot reads: ``about_me`` from the surface, ``explain`` from the skeleton."""

    def __init__(
        self,
        state: StateReader,
        registry: PluginRegistry | None = None,
        ledger: EventLedgerReader | None = None,
        files: FileReader | None = None,
    ) -> None:
        self.artifacts = MissionArtifacts(state, files)
        self._state = state
        self._registry = registry if registry is not None else PluginRegistry(state)
        self._ledger = ledger
        # ``(space, wake decision id) -> the event it came from``: never changes, so the feed's
        # polls read each pending wake's decision once (#725 review).
        self._wake_triggers: dict[tuple[str, str], str] = {}

    async def external_surface(self, space: str) -> list[Entry]:
        """The space's active entries on the external surface."""
        entries = [
            Entry.model_validate(record.value)
            for record in await self._state.list(space, prefix=ENTRIES_PREFIX)
        ]
        # Open work keeps an otherwise bare hold on the surface, as for the Commander (#1112 F9).
        work = await load_open_work(self._state, space)
        external, _ = split(entries, await self._registry.thresholds(), work)
        return external

    async def memory_views(self, space: str) -> MemoryViewList:
        """``about_me`` whenever the space holds any entry (there is no other view)."""
        if not await self._state.list(space, prefix=ENTRIES_PREFIX):
            return MemoryViewList(views=[])
        return MemoryViewList(
            views=[
                MemoryViewSummary(
                    view=ABOUT_ME, version=await self._state.version(space), title="About me"
                )
            ]
        )

    async def memory_view(self, space: str, view: str) -> MemoryView | None:
        """``about_me`` as statements of the external surface; any other view is unknown."""
        if view != ABOUT_ME:
            return None
        entries = await self.external_surface(space)
        if not entries and not await self._state.list(space, prefix=ENTRIES_PREFIX):
            return None
        return self.about_me(entries, await self._state.version(space))

    async def thresholds(self) -> dict[str, float]:
        """Per-category surface thresholds (plug-in overrides; the rest use the default)."""
        return await self._registry.thresholds()

    @staticmethod
    def statements(entries: Iterable[Entry]) -> list[Statement]:
        """Entries as the owner reads them, oldest change first (``about_me``'s statements)."""
        shown = list(entries)
        marks = challenges(shown)
        return [
            Statement(
                id=entry.entry_id,
                text=entry.claim.text,
                confidence=entry.confidence,
                origin=_ORIGINS.get(entry.origin, StatementOrigin.INFERRED),
                editable=entry.hold is None,
                updated_at=entry.times.last_changed,
                challenged_by=mark.by if (mark := marks.get(entry.entry_id)) else None,
            )
            for entry in sorted(shown, key=lambda entry: entry.times.last_changed)
        ]

    @classmethod
    def about_me(cls, external: Sequence[Entry], version: int) -> MemoryView:
        """``about_me`` for the external surface ``external`` at space ``version``."""
        return MemoryView(
            view=ABOUT_ME,
            version=version,
            statements=tuple(cls.statements(external)),
            updated_at=max((entry.times.last_changed for entry in external), default=None),
        )

    async def dispatches(self, space: str) -> DispatchList:
        """All dispatch records in ``space``."""
        records_list = await self._state.list(space, prefix=_DISPATCHES_PREFIX)
        return DispatchList(dispatches=[self._dispatch_view(record) for record in records_list])

    async def dispatch(self, space: str, dispatch_id: str) -> DispatchView | None:
        """One dispatch, or ``None`` if unknown."""
        record = await self._state.get(space, records.dispatch_key(dispatch_id))
        if record is None:
            return None
        return self._dispatch_view(record)

    async def plans(self, space: str) -> PlansResponse:
        """``space``'s plans as the owner reads them: a human title, next step and due time."""
        plans = parse_plans(await self._state.list(space, prefix=PLANS_PREFIX))
        entries = {
            record.key.removeprefix(ENTRIES_PREFIX): Entry.model_validate(record.value)
            for record in await self._state.list(space, prefix=ENTRIES_PREFIX)
        }
        now = datetime.now(UTC)
        items = [self._plan_view(plan, entries, now) for plan in plans.values()]
        items.sort(key=lambda item: item.updated_at or now, reverse=True)
        return PlansResponse(space=space, items=items)

    @staticmethod
    def _plan_view(plan: Plan, entries: Mapping[str, Entry], now: datetime) -> PlanView:
        texts = [entries[ref].claim.text for ref in plan.about if ref in entries]
        # Only an active plan has a next step, and never one after the plan ends.
        upcoming = [
            (at, step)
            for step in (plan.steps if plan.active else ())
            if (at := first_occurrence(step, now=now)) is not None
            and (plan.ends is None or at <= plan.ends)
        ]
        next_step: PlanNextStep | None = None
        if upcoming:
            at, step = min(upcoming, key=lambda pair: pair[0])
            next_step = PlanNextStep(at=at, what=_step_label(step))
        return PlanView(
            id=plan.plan_id,
            version=plan.version,
            status=PlanStatus(plan.status),
            title=_plan_title(texts, next_step),
            about=texts,
            ends=plan.ends,
            next_step=next_step,
            steps=len(plan.steps),
            updated_at=plan.updated_at,
        )

    async def held_missions(self, space: str) -> HeldMissionsResponse:
        """Missions the Core decided but holds for the owner's answers (#839).

        A record whose waiting work has settled no longer holds anything: it is left out here
        even before the wake that deletes it, so a mission whose answers never released it is
        never shown as work in line.
        """
        missions = await load_held_missions(self._state, space)
        if not missions:
            return HeldMissionsResponse(space=space, items=[])
        work = parse_all(await self._state.list(space, prefix=WORK_PREFIX))
        entries = {
            record.key.removeprefix(ENTRIES_PREFIX): Entry.model_validate(record.value)
            for record in await self._state.list(space, prefix=ENTRIES_PREFIX)
        }
        manifests = await load_manifests(self._state)
        items = [
            view
            for mission in missions.values()
            if (view := self._held_view(mission, work, entries, manifests)) is not None
        ]
        items.sort(key=lambda item: item.created_at or _EPOCH, reverse=True)
        return HeldMissionsResponse(space=space, items=items)

    @staticmethod
    def _held_view(
        mission: HeldMission,
        work: Mapping[str, WorkRecord],
        entries: Mapping[str, Entry],
        manifests: Mapping[str, AppManifest],
    ) -> HeldMissionView | None:
        """One held mission as the owner reads it, or ``None`` once nothing waits on it."""
        waiting = [
            work[work_id]
            for work_id in mission.waiting_on
            if work_id in work and work[work_id].status == "open"
        ]
        if not waiting:
            return None
        return HeldMissionView(
            decision_id=mission.decision_id,
            title=mission.title or mission.goal[:60],
            about=[entries[ref].claim.text for ref in mission.about if ref in entries],
            waiting_on=[
                HeldMissionWaiting(
                    id=item.id,
                    what=_waiting_text(item, manifests),
                    answerable=bool(item.question),
                )
                for item in waiting
            ],
            created_at=mission.created_at,
        )

    async def explanation(self, space: str, decision_id: str) -> Explanation | None:
        """The decision's rationale and basis plus the skeleton's readable summary and steps."""
        if await self._state.get(space, records.decision_key(decision_id)) is None:
            return None
        return await explain(self._state, space, decision_id)

    async def import_sessions(self, space: str) -> list[tuple[str, dict[str, Any]]]:
        """Every import session of ``space``: ``(import_id, its record)``, read only."""
        return [
            (record.key.removeprefix("imports/"), dict(record.value))
            for record in await self._state.list(space, prefix="imports/")
        ]

    async def import_label(self, space: str, import_id: str) -> Sensitivity | None:
        return await import_label(self._state, space, import_id)

    async def import_items(self, space: str, import_id: str) -> list[ResourceRef] | None:
        """The files of an import session, in reading order (``import.item`` resources, #530).

        ``None`` when the session is unknown or not split into chunks yet; read only. Needs the
        ledger: the chunks name the session's message ids.
        """
        record = await self._state.get(space, f"imports/{import_id}")
        if record is None or record.value is None or self._ledger is None:
            return None
        chunks = record.value.get("chunks") or []
        if not chunks:
            return None
        found: list[ResourceRef] = []
        for message_id in (str(i) for part in chunks for i in part):
            entry = await self._ledger.get(space, message_id)
            if entry is not None and entry.message.type == IMPORT_ITEM:
                found.extend(entry.message.resources)
        return found

    async def feed_items(
        self, space: str, *, now: datetime | None = None, full: bool = False
    ) -> list[dict[str, Any]]:
        """The PPMA app's home feed (``core.feed``): every notice PPMA issued for the user and
        the inbox's questions (#738). Only PPMA's own command records are read, never an app's
        feed contents. An answered question's answer is read from its ``command.outcome`` on
        the ledger.
        """
        commands = await self._state.list(space, prefix="commands/")
        labels = {
            row.key.removeprefix("calibration/labels/"): row.value
            for row in await self._state.list(space, prefix="calibration/labels/")
        }
        answers: dict[str, Mapping[str, Any]] = {}
        for record in commands:
            value = record.value
            label = labels.get(str(value.get("command_id")), {})
            if value.get("type") != UI_ASK or label.get("status") not in ("executed", "modified"):
                continue
            answer = await self._ask_answer(space, str(label.get("outcome_id") or ""))
            if answer is not None:
                answers[str(value.get("command_id"))] = answer
        return feed_items(
            [(record.value, record.updated_at) for record in commands],
            labels,
            answers,
            now if now is not None else datetime.now(UTC),
            **({"limit": None} if full else {}),
        )

    async def decided_on(self, space: str, event_ids: Iterable[str]) -> set[str]:
        """Which of ``event_ids`` PPMA has finished deciding on (the feed's ``request`` items).

        An event is done once its intake committed (its skeleton node) and the Commander consumed
        the wake record that intake left. The node is read *before* the wake records: both land
        in one commit (the intake's), so a poll that saw a node and then no wake for it saw the
        Commander consume that wake — reading them the other way round, a poll whose reads
        straddled the intake commit saw the node with no wake yet and called the request done
        before the Commander was even asked (#1040). The feed is polled, so this reads one node
        per event and the few pending wakes, never every decision (#720 review). A wake names every
        event its commit recorded (``events``), so each event of a batch intake waits for it, not
        only the batch's first, which a decision's ``trigger`` names.
        """
        wanted = [event_id for event_id in event_ids]
        if not wanted:
            return set()
        committed = set()
        for event_id in wanted:
            if await self._state.get(space, f"{NODES_PREFIX}{event_id}") is not None:
                committed.add(event_id)
        waking: set[str] = set()
        pending: set[tuple[str, str]] = set()
        for record in await self._state.list(space, prefix=WAKE_PREFIX):
            key = (space, record.key.removeprefix(WAKE_PREFIX))
            pending.add(key)
            events = record.value.get("events")
            if isinstance(events, (list, tuple)) and events:
                waking.update(str(event_id) for event_id in events)  # every event of a batch
                continue
            if key not in self._wake_triggers:  # a record written before ``events``: its trigger
                made = await self._state.get(space, f"decisions/{key[1]}")
                self._wake_triggers[key] = str(made.value.get("trigger")) if made else ""
            waking.add(self._wake_triggers[key])
        for key in [k for k in self._wake_triggers if k[0] == space and k not in pending]:
            del self._wake_triggers[key]  # consumed: keep only the pending ones
        return {event_id for event_id in committed if event_id not in waking}

    async def recent_requests(
        self, space: str, app: str, *, limit: int
    ) -> list[tuple[Message, tuple[str, str | None, datetime] | None]]:
        """The newest ``limit`` ``user.request`` events ``app`` posted, oldest first, each with its
        converse answer if one was recorded: ``(reply text, converse decision id, recorded at)``.

        Read from the ledger (the request, the user turn and the reply that share its id as
        correlation, ADR-0040) and, for the decision ids, the decisions once: for a start, never
        for a poll. The ledger only grows, so it is read back from its head in a window that
        doubles until it holds ``limit`` requests or reaches the start (#725 review); a request's
        turns come after it, so they are inside the same window.
        """
        if self._ledger is None or limit <= 0:
            return []
        head = await self._ledger.head(space)
        window = RECENT_WINDOW
        while True:
            start = max(0, head - window)
            requests, turns, replies = await self._requests_since(space, app, start, head)
            if len(requests) >= limit or start == 0:
                break
            window *= 2
        return await self._with_decisions(space, requests, turns, replies, limit)

    async def _requests_since(
        self, space: str, app: str, start: int, head: int
    ) -> tuple[dict[str, Message], dict[str, str], dict[str, tuple[str, datetime]]]:
        """The requests, user turns and replies recorded after ``start`` up to ``head``."""
        assert self._ledger is not None
        requests: dict[str, Message] = {}
        turns: dict[str, str] = {}  # the user turn's id -> the request's id
        replies: dict[str, tuple[str, datetime]] = {}  # the request's id -> (reply, recorded at)
        after = start
        while after < head:
            page = await self._ledger.read(space, after=after, limit=500)
            if not page:
                break
            for entry in page:
                message = entry.message
                if message.type == USER_REQUEST and message.source.app == app:
                    requests[message.id] = message
                elif message.type == CONVERSE_TURN and message.correlation_id is not None:
                    if message.payload.get("role") == "user" and message.source.app == app:
                        turns[message.id] = message.correlation_id
                    elif message.payload.get("role") == "assistant":
                        text = message.payload.get("text")
                        if isinstance(text, str):
                            replies[message.correlation_id] = (text, entry.recorded_at)
            after = page[-1].seq
        return requests, turns, replies

    async def _with_decisions(
        self,
        space: str,
        requests: dict[str, Message],
        turns: dict[str, str],
        replies: dict[str, tuple[str, datetime]],
        limit: int,
    ) -> list[tuple[Message, tuple[str, str | None, datetime] | None]]:
        """The newest ``limit`` requests with their answers and the answers' decision ids."""
        kept = list(requests.values())[-limit:]
        wanted = {m.id for m in kept}
        decided: dict[str, str] = {}  # the request's id -> its converse decision
        if any(turns[turn] in wanted for turn in turns):
            for record in await self._state.list(space, prefix="decisions/"):
                request_id = turns.get(str(record.value.get("trigger")))
                if request_id in wanted:
                    decided[request_id] = record.key.removeprefix("decisions/")
        return [
            (
                m,
                (replies[m.id][0], decided.get(m.id), replies[m.id][1])
                if m.id in replies
                else None,
            )
            for m in kept
        ]

    async def failed_intakes(self, space: str, event_ids: Iterable[str]) -> set[str]:
        """Which of ``event_ids`` a lane gave up on: a decision names the event and no intake
        committed it. Lists every decision, so the feed asks only now and then."""
        wanted = set(event_ids)
        if not wanted:
            return set()
        named = {
            str(record.value.get("trigger"))
            for record in await self._state.list(space, prefix="decisions/")
            if record.value.get("trigger") in wanted
        }
        return {
            event_id
            for event_id in named
            if await self._state.get(space, f"{NODES_PREFIX}{event_id}") is None
        }

    async def has_outcome(self, space: str, command_id: str) -> bool:
        """Whether the Core recorded an outcome (or app silence) for the command."""
        return await self._state.get(space, records.label_key(command_id)) is not None

    async def _ask_answer(self, space: str, outcome_id: str) -> dict[str, Any] | None:
        """The ``UiAskResult`` a ``command.outcome`` carries, or ``None``."""
        if self._ledger is None or not outcome_id:
            return None
        entry = await self._ledger.get(space, outcome_id)
        if entry is None:
            return None
        try:
            result = UiAskResult.model_validate(entry.message.payload.get("result"))
        except ValidationError:
            return None
        return result.model_dump(mode="json")

    async def manifest(self, app: str) -> AppManifest | None:
        """An app's manifest from the reserved ``SYSTEM_SPACE``, or ``None`` if unregistered."""
        record = await self._state.get(records.SYSTEM_SPACE, records.manifest_key(app))
        if record is None:
            return None
        return AppManifest.model_validate(dict(record.value))

    async def event_types(self) -> list[dict[str, Any]]:
        """Every event type the registered manifests declare, with its declared label (ADR-0033).

        One row per ``(app, type)``, sorted: ``app``, ``app_name``, ``type``, ``description`` and
        ``declared`` (the manifest's ``sensitivity``, ``None`` when unlabelled). The owner's
        per-space label lives in the flow policy, not here.
        """
        rows: list[dict[str, Any]] = []
        for app, manifest in sorted((await load_manifests(self._state)).items()):
            for declared in manifest.emits:
                rows.append(
                    {
                        "app": app,
                        "app_name": manifest.display_name,
                        "type": declared.type,
                        "description": declared.description,
                        "declared": declared.sensitivity.value if declared.sensitivity else None,
                    }
                )
        return sorted(rows, key=lambda row: (row["app"], row["type"]))

    @staticmethod
    def _dispatch_view(record: StateRecord) -> DispatchView:
        value = record.value
        created_at = record.updated_at
        created_raw = value.get("created_at")
        if isinstance(created_raw, str):
            created_at = datetime.fromisoformat(created_raw)
        return DispatchView(
            dispatch_id=record.key.removeprefix(_DISPATCHES_PREFIX),
            status=DispatchStatus(value["status"]),
            title=value["title"],
            created_at=created_at,
            updated_at=record.updated_at,
            progress=value.get("progress"),
            summary=value.get("summary"),
            decision_id=value.get("decision_id"),
            correlation_id=value.get("correlation_id"),
        )


def _step_label(step: Step) -> str:
    """A step as the user reads it: the review question, or the effect's human label."""
    if step.kind == "review" and step.question:
        return step.question.strip()
    if step.command is not None:
        for key in ("title", "summary", "text", "name"):
            value = step.command.args.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return f"{step.command.target}: {step.command.type}"
    return "A step"


def _plan_title(texts: Sequence[str], next_step: PlanNextStep | None) -> str:
    """A human title: the about entries' texts, else the next step, never a raw id."""
    if texts:
        return "; ".join(texts[:3])
    if next_step is not None:
        return next_step.what
    return "A plan"
