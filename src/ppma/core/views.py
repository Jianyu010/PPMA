"""Read-only renderers behind the API's snapshot reads (docs/contract.md §8; spec §16).

``about_me`` is the external surface: the space's active entries at or above the surface
threshold (statement id = entry id, text = the claim text, ``user``/``app`` origins as stated,
everything else ``inferred``, nothing editable: v0 has no pins); its version is the space
version. ``explain`` reads the skeleton for the readable summary and steps. Dispatches and
manifests read their state records.
"""

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from ppma.core import records
from ppma.core.commander.tools import load_manifests
from ppma.core.feed import feed_items
from ppma.core.flow.import_labels import import_label
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.skeleton.explain import explain
from ppma.core.surface.entry import Entry, Origin
from ppma.core.surface.render import split
from ppma.storage.ports.read import EventLedgerReader, StateReader, StateRecord
from ppma_contracts.dispatches import DispatchList, DispatchStatus, DispatchView
from ppma_contracts.envelope import ResourceRef
from ppma_contracts.explain import Explanation
from ppma_contracts.flow import Sensitivity
from ppma_contracts.manifest import AppManifest
from ppma_contracts.memory import (
    ABOUT_ME,
    MemoryView,
    MemoryViewList,
    MemoryViewSummary,
    Statement,
    StatementOrigin,
)
from ppma_contracts.standard import IMPORT_ITEM, UI_ASK, UiAskResult

ENTRIES_PREFIX = "surface/entries/"
WAKE_PREFIX = "surface/wake/"
_DISPATCHES_PREFIX = "dispatches/"

_ORIGINS: Mapping[Origin, StatementOrigin] = {
    Origin.USER: StatementOrigin.USER,
    Origin.APP: StatementOrigin.APP,
}


class Views:
    """Snapshot reads: ``about_me`` from the surface, ``explain`` from the skeleton."""

    def __init__(
        self,
        state: StateReader,
        registry: PluginRegistry | None = None,
        ledger: EventLedgerReader | None = None,
    ) -> None:
        self._state = state
        self._registry = registry if registry is not None else PluginRegistry(state)
        self._ledger = ledger

    async def external_surface(self, space: str) -> list[Entry]:
        """The space's active entries on the external surface."""
        entries = [
            Entry.model_validate(record.value)
            for record in await self._state.list(space, prefix=ENTRIES_PREFIX)
        ]
        external, _ = split(entries, await self._registry.thresholds())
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
        return [
            Statement(
                id=entry.entry_id,
                text=entry.claim.text,
                confidence=entry.confidence,
                origin=_ORIGINS.get(entry.origin, StatementOrigin.INFERRED),
                editable=False,
                updated_at=entry.times.last_changed,
            )
            for entry in sorted(entries, key=lambda entry: entry.times.last_changed)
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

    async def feed_items(self, space: str, *, now: datetime | None = None) -> list[dict[str, Any]]:
        """The PPMA app's home feed (``core.feed``): delivered notices and the inbox's questions.

        Issued is not delivered. A matching executed outcome proves that the destination
        accepted the command, without trusting unauthenticated remote App feed contents or
        manufacturing user-visible messages. An answered question's answer is read from its
        ``command.outcome`` on the ledger.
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
        )

    async def decided_on(self, space: str, event_ids: Iterable[str]) -> set[str]:
        """Which of ``event_ids`` PPMA has finished deciding on (the feed's ``request`` items).

        An event is done once a decision names it as its trigger (its intake, or the recorded
        failure of one) and the Commander consumed that decision's wake record, if it left one.
        """
        wanted = set(event_ids)
        if not wanted:
            return set()
        intake = {
            str(record.value.get("trigger")): record.key.removeprefix("decisions/")
            for record in await self._state.list(space, prefix="decisions/")
            if record.value.get("trigger") in wanted
        }
        done = set()
        for event_id, decision_id in intake.items():
            if await self._state.get(space, f"{WAKE_PREFIX}{decision_id}") is None:
                done.add(event_id)
        return done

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
