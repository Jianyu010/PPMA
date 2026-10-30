"""The dispatch runner carries the Core's difficulty into the envelope (#855)."""

import asyncio
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from ppma.common.profiling import Component, ProfilingWiring
from ppma.core.decisions import DispatchRequest
from ppma.core.mission_control.framing import MISSION_ANSWER_SCHEMA, MISSION_FRAMING
from ppma.core.triggers import DispatchResultTrigger
from ppma.hyper_agent.ports.harness import (
    Budget,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
)
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from ppma.missions.sandbox import Sandbox
from ppma.runtime.dispatches import DispatchRunner
from ppma.runtime.lanes import LaneItem, Lanes
from ppma.storage.adapters.memory import InMemoryFileStore
from ppma.storage.ports.read import FileRef
from tests.profiling_support import RecordingProfiler


class RecordingCore:
    """The Core seam the runner talks to: records the status moves."""

    def __init__(self) -> None:
        self.statuses: list[tuple[str, Any, int | None]] = []
        self.files = InMemoryFileStore()

    async def dispatch_status(
        self,
        space: str,
        dispatch_id: str,
        status: Any,
        *,
        attempt: int | None = None,
        artifacts: Any = None,
    ) -> None:
        self.statuses.append((dispatch_id, status, attempt))

    async def store_file(self, space: str, data: bytes, **kwargs: Any) -> FileRef:
        return await self.files.put(space, data, **kwargs)


class CapturingHarness:
    """Records the envelope the runner built and answers a completed result."""

    def __init__(self) -> None:
        self.envelopes: list[DispatchEnvelope] = []

    @property
    def name(self) -> str:
        return "capture"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        self.envelopes.append(envelope)
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=DispatchOutcome.COMPLETED,
            report="done",
            evidence=(),
            artifacts=(),
            log="",
            proposed_delta=None,
            usage=Usage(),
            provenance=ModelProvenance(adapter="capture", model=None, at=datetime.now(UTC)),
        )


class DispatchesLane:
    """The one lane the runner submits a result to; the review settles at once."""

    def __init__(self, *, review_fails: bool = False) -> None:
        self.items: list[LaneItem] = []
        self._review_fails = review_fails

    def submit(self, item: LaneItem) -> asyncio.Future[None]:
        self.items.append(item)
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        if self._review_fails:
            future.set_exception(RuntimeError("the review lane refused the result"))
        else:
            future.set_result(None)
        return future


@pytest.mark.anyio
async def test_the_difficulty_reaches_the_dispatch_envelope(tmp_path: Path) -> None:
    request = DispatchRequest(
        title="T",
        goal="G",
        completion_criteria=("a verdict",),
        context=(),
        budget=Budget(max_wall_seconds=60),
        stop_conditions=("the sensor is unreachable",),
        difficulty="hard",
    )
    harness = CapturingHarness()
    core = RecordingCore()
    lane = DispatchesLane()
    runner = DispatchRunner(
        cast(Any, core), harness, sandbox=Sandbox(tmp_path), lanes=cast(Lanes, {"dispatches": lane})
    )
    await runner._run("me", "dispatch-1", "decision-1", request, workspace=tmp_path, attempt=1)
    (envelope,) = harness.envelopes
    assert envelope.difficulty == "hard"
    # #763: the Core's criteria are not dropped on the way to the harness.
    assert envelope.completion_criteria == ("a verdict",)
    assert envelope.stop_conditions == ("the sensor is unreachable",)
    assert envelope.goal == "G"
    # #763: the Core's framing and answer shape reach the harness too, not an adapter's.
    assert envelope.instructions == MISSION_FRAMING
    assert envelope.answer_schema == MISSION_ANSWER_SCHEMA
    assert [status for _, status, _ in core.statuses] == ["running", "reviewing"]
    assert lane.items, "the result was submitted for review"


@pytest.mark.anyio
async def test_a_review_that_fails_closes_the_review_stage_as_an_error(tmp_path: Path) -> None:
    """#1530 §7: a failed review is an error stage, not an ok one with only a log line (F25)."""
    profiler = RecordingProfiler()
    lane = DispatchesLane(review_fails=True)
    runner = DispatchRunner(
        cast(Any, RecordingCore()),
        CapturingHarness(),
        sandbox=Sandbox(tmp_path),
        lanes=cast(Lanes, {"dispatches": lane}),
        profiling=ProfilingWiring(profiler=profiler),
    )
    await runner._run(
        "me", "dispatch-1", "decision-1", _request(None), workspace=tmp_path, attempt=1
    )
    assert lane.items, "the result was still submitted for review"
    (review,) = [span for span in profiler.spans if span.name == "dispatch.review"]
    assert review.failed is True, "the failed review must close its span as an error"
    assert review.component is Component.DISPATCH


@pytest.mark.anyio
async def test_a_review_that_settles_closes_the_review_stage_as_ok(tmp_path: Path) -> None:
    profiler = RecordingProfiler()
    lane = DispatchesLane()
    runner = DispatchRunner(
        cast(Any, RecordingCore()),
        CapturingHarness(),
        sandbox=Sandbox(tmp_path),
        lanes=cast(Lanes, {"dispatches": lane}),
        profiling=ProfilingWiring(profiler=profiler),
    )
    await runner._run(
        "me", "dispatch-1", "decision-1", _request(None), workspace=tmp_path, attempt=1
    )
    (review,) = [span for span in profiler.spans if span.name == "dispatch.review"]
    assert review.failed is False


def _git(repository: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repository), *args], check=True, capture_output=True)


def _git_output(repository: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repository), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


@pytest.fixture
def approved_repository(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-q")
    _git(source, "config", "user.name", "Test")
    _git(source, "config", "user.email", "test@example.com")
    (source / "tracked.txt").write_text("approved")
    _git(source, "add", "tracked.txt")
    _git(source, "commit", "-qm", "initial")
    (source / "untracked-token").write_text("secret")
    return source


def _request(work: str | None) -> DispatchRequest:
    return DispatchRequest(
        title="T",
        goal="G",
        completion_criteria=(),
        context=(),
        budget=Budget(max_wall_seconds=60),
        work=work,
    )


@pytest.mark.anyio
async def test_an_approved_repository_is_staged_in_the_workspace(
    tmp_path: Path, approved_repository: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    harness = CapturingHarness()
    lane = DispatchesLane()
    runner = DispatchRunner(
        cast(Any, RecordingCore()),
        harness,
        sandbox=Sandbox(tmp_path / "sandboxes"),
        lanes=cast(Lanes, {"dispatches": lane}),
        mission_repos={"owner/repo": approved_repository},
    )
    await runner._run(
        "me",
        "dispatch-1",
        "decision-1",
        _request("code://github/Owner/Repo/issues/1"),
        workspace=workspace,
        attempt=1,
    )
    assert harness.envelopes, "the harness ran"
    assert (workspace / "repo" / "tracked.txt").read_text() == "approved"
    assert not (workspace / "repo" / "untracked-token").exists()
    assert not (workspace / "repo" / ".git").exists()


@pytest.mark.anyio
async def test_mission_code_stages_a_committable_checkout(
    tmp_path: Path, approved_repository: Path
) -> None:
    """#1466: the owner's opt-in reaches the runner as a clone with no remote."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runner = DispatchRunner(
        cast(Any, RecordingCore()),
        CapturingHarness(),
        sandbox=Sandbox(tmp_path / "sandboxes"),
        lanes=cast(Lanes, {"dispatches": DispatchesLane()}),
        mission_repos={"owner/repo": approved_repository},
        mission_code=True,
    )
    await runner._run(
        "me",
        "dispatch-1",
        "decision-1",
        _request("code://github/Owner/Repo/issues/1"),
        workspace=workspace,
        attempt=1,
    )
    repository = workspace / "repo"
    assert (repository / ".git").is_dir()
    assert _git_output(repository, "remote").strip() == ""
    assert _git_output(repository, "branch", "--show-current").startswith("mission/")


@pytest.mark.anyio
async def test_an_unapproved_repository_stages_nothing(
    tmp_path: Path, approved_repository: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    harness = CapturingHarness()
    runner = DispatchRunner(
        cast(Any, RecordingCore()),
        harness,
        sandbox=Sandbox(tmp_path / "sandboxes"),
        lanes=cast(Lanes, {"dispatches": DispatchesLane()}),
        mission_repos={"other/repo": approved_repository},
    )
    await runner._run(
        "me",
        "dispatch-1",
        "decision-1",
        _request("code://github/owner/repo/issues/1"),
        workspace=workspace,
        attempt=1,
    )
    assert harness.envelopes, "the harness ran"
    assert not (workspace / "repo").exists()


@pytest.mark.anyio
async def test_a_failed_checkout_is_reviewed_as_a_failed_run(
    tmp_path: Path, approved_repository: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    harness = CapturingHarness()
    lane = DispatchesLane()
    runner = DispatchRunner(
        cast(Any, RecordingCore()),
        harness,
        sandbox=Sandbox(tmp_path / "sandboxes"),
        lanes=cast(Lanes, {"dispatches": lane}),
        mission_repos={"owner/repo": tmp_path / "not-a-repository"},
    )
    await runner._run(
        "me",
        "dispatch-1",
        "decision-1",
        _request("code://github/owner/repo/issues/1"),
        workspace=workspace,
        attempt=1,
    )
    assert not harness.envelopes, "the harness never saw a workspace it could not prepare"
    (item,) = lane.items
    trigger = item.trigger
    assert isinstance(trigger, DispatchResultTrigger)
    assert trigger.result.outcome is DispatchOutcome.FAILED
