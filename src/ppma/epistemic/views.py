"""Read-only renderers for the API's snapshot reads (docs/architecture.md §2, 02).

The API serves memory views, job status, decision explanations and app manifests through these
renderers. They depend on ``StateReader`` only — never a write port — and map the opaque state
values written by ``epistemic.commit`` back onto the ``ppma_contracts`` models.
"""

from datetime import datetime

from ppma.epistemic import records
from ppma.persistence.read import StateReader, StateRecord
from ppma_contracts.explain import Explanation
from ppma_contracts.jobs import JobList, JobStatus, JobView
from ppma_contracts.manifest import AppManifest
from ppma_contracts.memory import (
    MemoryView,
    MemoryViewList,
    MemoryViewSummary,
    Statement,
    StatementOrigin,
)

_MEMORY_PREFIX = "memory/"
_JOBS_PREFIX = "jobs/"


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
                    origin=StatementOrigin(value["origin"]),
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

    async def jobs(self, space: str) -> JobList:
        """All job records in ``space``."""
        records_list = await self._state.list(space, prefix=_JOBS_PREFIX)
        return JobList(jobs=[self._job_view(record) for record in records_list])

    async def job(self, space: str, job_id: str) -> JobView | None:
        """One job, or ``None`` if unknown."""
        record = await self._state.get(space, records.job_key(job_id))
        if record is None:
            return None
        return self._job_view(record)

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
    def _job_view(record: StateRecord) -> JobView:
        value = record.value
        created_at = record.updated_at
        created_raw = value.get("created_at")
        if isinstance(created_raw, str):
            created_at = datetime.fromisoformat(created_raw)
        return JobView(
            job_id=record.key.removeprefix(_JOBS_PREFIX),
            status=JobStatus(value["status"]),
            title=value["title"],
            created_at=created_at,
            updated_at=record.updated_at,
            progress=value.get("progress"),
            summary=value.get("summary"),
            decision_id=value.get("decision_id"),
            correlation_id=value.get("correlation_id"),
        )
