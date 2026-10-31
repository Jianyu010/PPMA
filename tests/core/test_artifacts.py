"""Committed artifacts remain discoverable without a live mission workspace (#1388)."""

from datetime import UTC, datetime, timedelta
from typing import Any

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


async def _old_artifacts(*named: tuple[str, str]) -> MissionArtifacts:
    """Dispatches older than the recency window, each holding one committed artifact."""
    now = [datetime(2026, 10, 1, 12, 0, tzinfo=UTC)]

    def clock() -> datetime:
        return now[0]

    state, files = InMemoryStateStore(clock=clock), InMemoryFileStore(clock=clock)
    provenance = CommitProvenance(
        actor="test", trigger="test", decision_id=None, basis=(), at=now[0]
    )
    for dispatch_id, name in named:
        ref = await files.put("me", name.encode(), mime_type="text/markdown")
        await state.commit(
            "me",
            [
                StateChange(
                    dispatch_id,
                    {"status": "completed", "artifacts": [{"name": name, "file_id": ref.file_id}]},
                )
            ],
            provenance,
        )
        now[0] += timedelta(seconds=1)
    for index in range(51):
        now[0] += timedelta(seconds=1)
        await state.commit(
            "me",
            [StateChange(f"dispatches/01FILL{index:02d}", {"status": "completed"})],
            provenance,
        )
    return MissionArtifacts(state, files)


@pytest.mark.anyio
async def test_recent_ignores_a_file_name_that_only_contains_the_asked_one() -> None:
    """`date.md` is not the file named by "where is update.md?"."""
    reader = await _old_artifacts(("dispatches/01OLD", "reports/date.md"))
    assert await reader.recent("me", "Where is update.md?") == []


@pytest.mark.anyio
async def test_recent_ranks_the_named_workspace_path_ahead_of_a_basename_lookalike() -> None:
    """The turn names one full path; another file merely shares the file name."""
    reader = await _old_artifacts(
        ("dispatches/01OLD", "reports/brief.md"),
        ("dispatches/01NEWER", "archive/brief.md"),
    )
    found = await reader.recent("me", "Please open reports/brief.md")
    assert next(row["name"] for row in found) == "reports/brief.md"


@pytest.mark.anyio
async def test_recent_ignores_an_artifact_named_only_by_a_separator() -> None:
    """A stored name ending in a separator has no file name to ask for."""
    reader = await _old_artifacts(("dispatches/01OLD", "reports/"))
    assert await reader.recent("me", "Where is the plan?") == []


@pytest.mark.anyio
async def test_recent_finds_a_file_name_written_without_separating_spaces() -> None:
    """A Chinese turn or an English possessive wraps the name without whitespace."""
    reader = await _old_artifacts(("dispatches/01OLD", "reports/meeting-brief.md"))
    assert [row["name"] for row in await reader.recent("me", "给我meeting-brief.md的链接")] == [
        "reports/meeting-brief.md"
    ]
    assert [row["name"] for row in await reader.recent("me", "reports/meeting-brief.md的链接")] == [
        "reports/meeting-brief.md"
    ]


@pytest.mark.anyio
async def test_recent_finds_a_file_name_followed_by_a_possessive() -> None:
    """`brief.md's` still names `brief.md`."""
    reader = await _old_artifacts(("dispatches/01OLD", "notes/brief.md"))
    assert [row["name"] for row in await reader.recent("me", "brief.md's contents")] == [
        "notes/brief.md"
    ]


@pytest.mark.anyio
async def test_recent_ranks_the_named_path_ahead_of_a_flat_file_name() -> None:
    """A bare file name is not a workspace path, so it never outranks the path the turn names."""
    reader = await _old_artifacts(
        ("dispatches/01OLD", "reports/brief.md"),
        ("dispatches/01NEWER", "brief.md"),
    )
    found = await reader.recent("me", "Please open reports/brief.md")
    assert next(row["name"] for row in found) == "reports/brief.md"


@pytest.mark.anyio
async def test_recent_finds_a_file_name_that_ends_the_sentence() -> None:
    """A sentence-final full stop is the sentence's, not part of the file name."""
    reader = await _old_artifacts(("dispatches/01OLD", "reports/brief.md"))
    assert [row["name"] for row in await reader.recent("me", "I saved it in brief.md.")] == [
        "reports/brief.md"
    ]
    assert [
        row["name"] for row in await reader.recent("me", "Please open reports/brief.md. Thanks.")
    ] == ["reports/brief.md"]
    assert await reader.recent("me", "Open brief.md.bak instead") == []


@pytest.mark.anyio
async def test_recent_does_not_treat_a_named_parent_path_as_the_stored_one() -> None:
    """`archive/reports/brief.md` names another file than `reports/brief.md`."""
    reader = await _old_artifacts(
        ("dispatches/01OLD", "archive/reports/brief.md"),
        ("dispatches/01NEWER", "reports/brief.md"),
    )
    found = await reader.recent("me", "Please open archive/reports/brief.md")
    assert next(row["name"] for row in found) == "archive/reports/brief.md"


@pytest.mark.anyio
async def test_recent_falls_back_to_recency_when_the_turn_is_not_text() -> None:
    """A caller may hand over an absent turn; that is no query, not a crash."""
    state, files = InMemoryStateStore(), InMemoryFileStore()
    ref = await files.put("me", b"brief", mime_type="text/markdown")
    provenance = CommitProvenance(
        actor="test", trigger="test", decision_id=None, basis=(), at=datetime.now(UTC)
    )
    await state.commit(
        "me",
        [
            StateChange(
                "dispatches/01ONE",
                {
                    "status": "completed",
                    "artifacts": [{"name": "brief.md", "file_id": ref.file_id}],
                },
            )
        ],
        provenance,
    )
    reader = MissionArtifacts(state, files)
    absent: Any = None
    assert [row["name"] for row in await reader.recent("me", absent)] == ["brief.md"]
