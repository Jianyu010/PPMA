"""Resolve Missions dependencies from committed Core evidence in the same space."""

from ppma.core.ingestor.progress import parse, progress_key
from ppma.core.ingestor.surfaces import entry_key
from ppma.core.mission_control import dependencies, keys
from ppma.core.mission_control.models import CommitRefKind, DecisionStatus, MissionDecisionRequest
from ppma.storage.ports.read import EventLedgerReader, StateReader


class MissionEvidence:
    """A recorded event is not necessarily ingested; read the actual ingestion checkpoint."""

    def __init__(self, state: StateReader, ledger: EventLedgerReader) -> None:
        self.state, self.ledger = state, ledger

    async def evidence(self, space: str, ref: dependencies.CommitRef) -> dependencies.RefEvidence:
        """Never resolve a dependency from an uncommitted operation or a foreign space."""
        if ref.kind is CommitRefKind.LEDGER:
            page = await self.ledger.read(space, after=int(ref.value) - 1, limit=1)
            if not page or page[0].seq != int(ref.value):
                return dependencies.RefEvidence(found=False)
            record = await self.state.get(space, progress_key(page[0].message.id))
            progress = parse(dict(record.value)) if record else None
            ingested = (
                progress is not None
                and progress.ingestion is not None
                and (progress.ingestion.status == "committed")
            )
            return dependencies.RefEvidence(
                found=ingested,
                ingested=ingested,
                failed=progress is not None
                and progress.ingestion is not None
                and progress.ingestion.status == "failed",
            )
        if ref.kind is CommitRefKind.ENTRY:
            found = await self.state.get(space, entry_key(ref.value))
            return dependencies.RefEvidence(
                found=found is not None,
                ingested=found is not None,
                review_visible=found is not None,
            )
        record = await self.state.get(space, keys.decision_request_key(ref.value))
        if record:
            request = MissionDecisionRequest.model_validate(record.value)
            return dependencies.RefEvidence(
                found=True, resolved=request.status is DecisionStatus.RESOLVED
            )
        record = await self.state.get(space, "decisions/" + ref.value)
        return dependencies.RefEvidence(found=record is not None, resolved=record is not None)
