"""Committed artifacts remain discoverable without a live mission workspace (#1388)."""

from datetime import UTC, datetime, timedelta

import pytest

from ppma.core.artifacts import MissionArtifacts
from ppma.storage.adapters.memory import InMemoryFileStore, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange


@pytest.mark.anyio
async def test_artifacts_require_completed_records_and_space_file_membership() -> None:
    state, files = InMemoryStateStore(), InMemoryFileStore()
    ref = await files.put("me", b"brief", mime_type="text/markdown")
    provenance = CommitProvenance(
        actor="test", trigger="test", decision_id=None, basis=(), at=datetime.now(UTC)
    )
    for space in ("me", "other"):
        await state.commit(
            space,
            [
                StateChange(
                    "dispatches/done",
                    {
                        "status": "completed",
                        "artifacts": [{"name": "brief.md", "file_id": ref.file_id}],
                    },
                ),
                StateChange(
                    "dispatches/pending",
                    {
                        "status": "running",
                        "artifacts": [{"name": "pending.md", "file_id": ref.file_id}],
                    },
                ),
                StateChange(
                    "dispatches/failed",
                    {
                        "status": "failed",
                        "artifacts": [{"name": "failed.md", "file_id": ref.file_id}],
                    },
                ),
                StateChange(
                    "dispatches/missing",
                    {
                        "status": "completed",
                        "artifacts": [{"name": "missing.md", "file_id": "a" * 64}],
                    },
                ),
            ],
            provenance,
        )
    reader = MissionArtifacts(state, files)
    assert await reader.for_dispatch("me", "pending") == []
    assert await reader.for_dispatch("me", "failed") == []
    missing = await reader.for_dispatch("me", "missing")
    assert missing[0]["available"] is False
    assert missing[0]["download_url"] is None
    foreign = await reader.for_dispatch("other", "done")
    assert foreign[0]["available"] is False
    with pytest.raises(KeyError):
        await reader.read("other", "done", ref.file_id)
    # Recreating the reader relies on persisted ports, not a running process or cached handle.
    restored = MissionArtifacts(state, files)
    assert await restored.read("me", "done", ref.file_id) == ("brief.md", b"brief")
    assert (await restored.recent("me", "brief.md"))[0]["name"] == "brief.md"
    with pytest.raises(KeyError):
        await restored.read("me", "done", "../ppma.sqlite")


@pytest.mark.anyio
async def test_recent_finds_an_old_artifact_asked_by_its_file_name() -> None:
    """A mission artifact is stored under its workspace path; the owner asks for the file name."""
    now = [datetime(2026, 10, 1, 12, 0, tzinfo=UTC)]

    def clock() -> datetime:
        return now[0]

    state, files = InMemoryStateStore(clock=clock), InMemoryFileStore(clock=clock)
    ref = await files.put("me", b"brief", mime_type="text/markdown")
    provenance = CommitProvenance(
        actor="test", trigger="test", decision_id=None, basis=(), at=now[0]
    )
    # The still-open report is outside the bounded recency window below.
    await state.commit(
        "me",
        [
            StateChange(
                "dispatches/01OLD",
                {
                    "status": "completed",
                    "artifacts": [{"name": "reports/brief.md", "file_id": ref.file_id}],
                },
            )
        ],
        provenance,
    )
    for index in range(51):
        now[0] += timedelta(seconds=1)
        await state.commit(
            "me",
            [StateChange(f"dispatches/01NEW{index:02d}", {"status": "completed"})],
            provenance,
        )
    reader = MissionArtifacts(state, files)
    found = await reader.recent("me", "Where did brief.md go?")
    assert [row["name"] for row in found] == ["reports/brief.md"]
    assert await reader.recent("me", "Where did the other report go?") == []
