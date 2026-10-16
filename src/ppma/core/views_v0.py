"""Read-only renderers for ``--core v0`` (spec §16): ``about_me`` is the external surface.

``ViewsV0`` keeps the API's snapshot reads on the contract shapes: ``about_me`` is rendered from
the space's active entries at or above the surface threshold (statement id = entry id, text =
the claim text, ``user``/``app`` origins as stated, everything else ``inferred``, nothing
editable: v0 has no pins), its version is the space version; ``explain`` reads the skeleton for
the readable summary and steps. Dispatches and manifests read as today.
"""

from collections.abc import Mapping

from ppma.core import records
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.skeleton.explain import explain
from ppma.core.surface.entry import Entry, Origin
from ppma.core.surface.render import split
from ppma.core.views import Views
from ppma.storage.ports.read import StateReader
from ppma_contracts.explain import Explanation
from ppma_contracts.memory import (
    ABOUT_ME,
    MemoryView,
    MemoryViewList,
    MemoryViewSummary,
    Statement,
    StatementOrigin,
)

ENTRIES_PREFIX = "surface/entries/"

_ORIGINS: Mapping[Origin, StatementOrigin] = {
    Origin.USER: StatementOrigin.USER,
    Origin.APP: StatementOrigin.APP,
}


class ViewsV0(Views):
    """Snapshot reads for v0: ``about_me`` from the surface, ``explain`` from the skeleton."""

    def __init__(self, state: StateReader, registry: PluginRegistry) -> None:
        super().__init__(state)
        self._registry = registry

    async def external_surface(self, space: str) -> list[Entry]:
        """The space's active entries on the external surface."""
        entries = [
            Entry.model_validate(record.value)
            for record in await self._state.list(space, prefix=ENTRIES_PREFIX)
        ]
        external, _ = split(entries, await self._registry.thresholds())
        return external

    async def memory_views(self, space: str) -> MemoryViewList:
        """``about_me`` whenever the space holds any entry (there is no other v0 view)."""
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
        statements = [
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
        updated_at = max((entry.times.last_changed for entry in entries), default=None)
        return MemoryView(
            view=ABOUT_ME,
            version=await self._state.version(space),
            statements=tuple(statements),
            updated_at=updated_at,
        )

    async def explanation(self, space: str, decision_id: str) -> Explanation | None:
        """The decision's rationale and basis plus the skeleton's readable summary and steps."""
        if await self._state.get(space, records.decision_key(decision_id)) is None:
            return None
        return await explain(self._state, space, decision_id)
