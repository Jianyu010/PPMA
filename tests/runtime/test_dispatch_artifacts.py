"""Legacy dispatch results remain publishable after workspace cleanup (#2128)."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from ppma.core.artifacts import MissionArtifacts
from ppma.core.commit import Committer
from ppma.core.triggers import DispatchResultTrigger
from ppma.hyper_agent.ports.harness import (
    Artifact,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
)
from ppma.missions.sandbox import Sandbox
from ppma.runtime.dispatches import DispatchRunner
from ppma.runtime.lanes import LaneItem, Lanes
from ppma.runtime.outbound import OutboundDelivery
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryFileStore, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance, FileRef
from ppma.storage.ports.write import StateChange
from ppma_contracts.dispatches import DispatchStatus
from tests.runtime.test_dispatches import CapturingHarness, _request
from tests.runtime.test_outbound import _Target

DISPATCH = "01M658WP3PEY0HCS7D8A3Z7GP5"
PATCH = b"diff --git a/note.txt b/note.txt\n+done\n"


class ArtifactHarness(CapturingHarness):
    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        (envelope.workspace / "mission.patch").write_bytes(PATCH)
        (envelope.workspace / "mission-base.txt").write_text("a" * 40 + "\n")
        result = await super().run(envelope)
        return replace(
            result,
            artifacts=(
                Artifact(path=Path("mission.patch"), mime_type="text/x-diff", description="patch"),
                Artifact(path=Path("mission-base.txt"), mime_type="text/plain", description="base"),
            ),
        )


class Core:
    def __init__(self, commit: Committer, *, unavailable: bool = False) -> None:
        self.commit = commit
        self.unavailable = unavailable

    async def dispatch_status(
        self, space: str, dispatch_id: str, status: DispatchStatus, **kwargs: Any
    ) -> Any:
        return await self.commit.update_dispatch(space, dispatch_id, status=status, **kwargs)

    async def store_file(self, space: str, data: bytes, **kwargs: Any) -> FileRef:
        if self.unavailable:
            raise OSError("file store unavailable")
        return await self.commit.store_file(space, data, **kwargs)


class ReviewLane:
    def __init__(self, core: Core) -> None:
        self.core = core
        self.result: DispatchResult | None = None

    def submit(self, item: LaneItem) -> asyncio.Future[Any]:
        assert isinstance(item.trigger, DispatchResultTrigger)
        self.result = item.trigger.result
        status = (
            DispatchStatus.COMPLETED
            if self.result.outcome is DispatchOutcome.COMPLETED
            else DispatchStatus.FAILED
        )
        return asyncio.create_task(self.core.dispatch_status("me", DISPATCH, status))


@pytest.mark.anyio
@pytest.mark.parametrize("unavailable", [False, True])
async def test_legacy_result_is_persisted_before_review_and_cleanup(
    tmp_path: Path, unavailable: bool
) -> None:
    state, files = InMemoryStateStore(), InMemoryFileStore()
    commit = Committer(InMemoryEventLedger(), state, files=files)
    await state.commit(
        "me",
        [
            StateChange(
                "dispatches/" + DISPATCH,
                {
                    "title": "note",
                    "status": "queued",
                    "decision_id": "decision",
                    "requested_by": "ppma",
                    "work": "code://github/owner/repo/issues/1",
                },
            )
        ],
        CommitProvenance(
            actor="test", trigger="test", decision_id=None, basis=(), at=datetime.now(UTC)
        ),
    )
    core = Core(commit, unavailable=unavailable)
    lane = ReviewLane(core)
    root = tmp_path / "sandbox"
    root.mkdir()
    sandbox = Sandbox(root)
    workspace = sandbox.create(DISPATCH)
    runner = DispatchRunner(
        cast(Any, core),
        ArtifactHarness(),
        sandbox=sandbox,
        lanes=cast(Lanes, {"dispatches": lane}),
        state=state,
    )
    await runner._run("me", DISPATCH, "decision", _request(None), workspace=workspace)
    record = await state.get("me", "dispatches/" + DISPATCH)
    assert record is not None
    if unavailable:
        assert record.value["status"] == "failed", "storage failure cannot look completed"
        assert lane.result is not None
        assert "artifact" in lane.result.report.lower()
        return
    assert not workspace.exists(), "the completed workspace was reclaimed"
    reader = MissionArtifacts(state, files)
    rows = await reader.for_dispatch("me", DISPATCH)
    patch = next(row for row in rows if row["name"] == "mission.patch")
    assert await reader.read("me", DISPATCH, patch["file_id"]) == ("mission.patch", PATCH)
    target = _Target()
    outbound = OutboundDelivery(state, files, commit, {"github": target})
    candidates = await outbound.candidates("me")
    assert [item["dispatch_id"] for item in candidates] == [DISPATCH]
    delivery = await outbound.request("me", DISPATCH, "github://owner/repo", title="note")
    assert delivery.url == "https://github.com/owner/repo/pull/7"
    assert target.requests[0].patch == PATCH
