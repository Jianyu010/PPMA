"""Read-only renderers for the API's snapshot reads (ARCHITECTURE.md §2, 02).

The API serves memory views, dispatch status, decision explanations and app manifests through these
renderers. They depend on ``StateReader`` only — never a write port — and map the opaque state
values written by ``epistemic.commit`` back onto the ``ppma_contracts`` models.
"""

from datetime import datetime

from ppma.core import records
from ppma.storage.ports.read import StateReader, StateRecord
from ppma_contracts.dispatches import DispatchList, DispatchStatus, DispatchView
from ppma_contracts.explain import Explanation
from ppma_contracts.manifest import AppManifest
from ppma_contracts.memory import (
    MemoryView,
    MemoryViewList,
    MemoryViewSummary,
    Statement,
    StatementOrigin,
)

_MEMORY_PREFIX = "memory/"
_DISPATCHES_PREFIX = "dispatches/"


class Views:
    """Snapshot reads against the current state store (docs/contract.md §8)."""

    def __init__(self, state: StateReader) -> None:
        self._state = state

    async def memory_views(self, space: str) -> MemoryViewList:
        """One summary per view that has a meta record, keyed by view name."""
        summaries: list[MemoryViewSummary] = []
        for record in await self._state.list(space, prefix=_MEMORY_PREFIX):
            rest = record.key.removeprefix(_MEMORY_PREFIX)
            view, _, suffix = rest.partition("/")
            if suffix != "meta":
                continue
            summaries.append(
                MemoryViewSummary(
                    view=view,
                    version=record.version,
                    title=record.value.get("title"),
                )
            )
        return MemoryViewList(views=summaries)

    async def memory_view(self, space: str, view: str) -> MemoryView | None:
        """One view's snapshot, or ``None`` if the view has no meta record."""
        meta = await self._state.get(space, records.view_meta_key(view))
        if meta is None:
            return None
        statements: list[Statement] = []
        prefix = records.memory_prefix(view) + "statements/"
        for record in await self._state.list(space, prefix=prefix):
            value = record.value
            statements.append(
                Statement(
                    id=record.key.removeprefix(prefix),
                    text=value["text"],
                    confidence=value["confidence"],
                    # Internal app authority is visible in the demo ledger, but the published
                    # v0.2.0 StatementOrigin enum permits only user/inferred.
                    origin=(
                        StatementOrigin.INFERRED
                        if value["origin"] == "app"
                        else StatementOrigin(value["origin"])
                    ),
                    editable=value["editable"],
                    updated_at=record.updated_at,
                )
            )
        return MemoryView(
            view=view,
            version=meta.version,
            statements=statements,
            updated_at=meta.updated_at,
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
        """The decision's rationale and basis, or ``None`` if unknown."""
        record = await self._state.get(space, records.decision_key(decision_id))
        if record is None:
            return None
        return Explanation(
            decision_id=decision_id,
            rationale=record.value["rationale"],
            basis=records.basis_items(record.value),
        )

    async def manifest(self, app: str) -> AppManifest | None:
        """An app's manifest from the reserved ``SYSTEM_SPACE``, or ``None`` if unregistered."""
        record = await self._state.get(records.SYSTEM_SPACE, records.manifest_key(app))
        if record is None:
            return None
        return AppManifest.model_validate(dict(record.value))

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
