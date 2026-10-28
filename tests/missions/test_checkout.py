"""Offline safety tests for mission checkout preparation."""

import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from ppma.common.profiling import ProfilingWiring
from ppma.hyper_agent.ports.harness import (
    Budget,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    LiveInput,
)
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from ppma.missions import checkout
from ppma.missions.checkout import (
    MAX_STAGE_SECONDS,
    CheckoutHarness,
    repository_key,
    stage_approved_checkout,
    stage_checkout,
    work_repository,
)
from ppma.missions.worker import run_dispatch
from ppma.runtime.mission_host import MissionHost
from tests.missions.test_profiling import RecordingProfiler

_NOW = datetime(2026, 10, 27, 6, 0, tzinfo=UTC)
_WORK = "code://github/owner/repo/issues/1"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _envelope(
    workspace: Path,
    work: str | None = _WORK,
    *,
    wall: int = 600,
    deadline: datetime | None = None,
) -> DispatchEnvelope:
    return DispatchEnvelope(
        dispatch_id="01JGF7V3B6Q0K3M5N7P9R1T2V4",
        goal="Fix the lock the nightly soak leaves behind",
        completion_criteria=(),
        context=(),
        tool_scope=("Read", "Write", "Edit"),
        budget=Budget(max_wall_seconds=wall),
        deadline=deadline,
        stop_conditions=(),
        workspace=workspace,
        work=work,
    )


class _RecordingHarness:
    """A harness that records the envelopes it saw and completes at once."""

    name = "recording"

    def __init__(self) -> None:
        self.envelopes: list[DispatchEnvelope] = []

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        self.envelopes.append(envelope)
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=DispatchOutcome.COMPLETED,
            report="",
            evidence=(),
            artifacts=(),
            log="",
            proposed_delta=None,
            usage=Usage(),
            provenance=ModelProvenance(adapter=self.name, model=None, at=_NOW),
        )


@pytest.fixture
def repository(tmp_path: Path) -> Path:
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


def test_exports_only_tracked_revision(repository: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    checkout = stage_checkout(repository, workspace)
    assert (checkout / "tracked.txt").read_text() == "approved"
    assert not (checkout / ".git").exists()
    assert not (checkout / "untracked-token").exists()


def test_refuses_existing_destination(repository: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "repo").mkdir()
    with pytest.raises(FileExistsError):
        stage_checkout(repository, workspace)


def test_refuses_symlinks(repository: Path, tmp_path: Path) -> None:
    (repository / "escape").symlink_to("/etc/passwd")
    _git(repository, "add", "escape")
    _git(repository, "commit", "-qm", "add symlink")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with pytest.raises(ValueError, match="unsafe checkout entry"):
        stage_checkout(repository, workspace)
    assert not (workspace / "repo").exists()


def test_refuses_workspace_symlink(repository: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "actual"
    workspace.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(workspace, target_is_directory=True)
    with pytest.raises(ValueError, match="existing directories"):
        stage_checkout(repository, alias)


def test_preserves_executable_bit(repository: Path, tmp_path: Path) -> None:
    executable = repository / "run.sh"
    executable.write_text("#!/bin/sh\\nexit 0\\n")
    executable.chmod(0o755)
    _git(repository, "add", "run.sh")
    _git(repository, "commit", "-qm", "add executable")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    staged = stage_checkout(repository, workspace)
    assert (staged / "run.sh").stat().st_mode & 0o777 == 0o755


def test_rejects_invalid_timeout(repository: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with pytest.raises(ValueError, match="timeout must be positive"):
        stage_checkout(repository, workspace, timeout=0)


def test_work_repository_reads_the_github_work_keys() -> None:
    assert work_repository("code://github/Owner/Repo/issues/12") == "owner/repo"
    assert work_repository("code://github/owner/repo/pulls/7") == "owner/repo"
    assert work_repository(None) is None
    assert work_repository("") is None
    assert work_repository("code://github/owner/repo/issues/") is None
    assert work_repository("note://local/item") is None
    assert work_repository("code://gitlab/owner/repo/issues/1") is None


def test_repository_key_rejects_a_non_key() -> None:
    assert repository_key("Owner/Repo") == "owner/repo"
    assert repository_key("Org/.github") == "org/.github"
    with pytest.raises(ValueError, match="owner/name"):
        repository_key("owner")
    with pytest.raises(ValueError, match="owner/name"):
        repository_key("owner/repo/extra")
    for malformed in (".", "..", "../..", "owner/..", "../repo", "./repo"):
        with pytest.raises(ValueError, match="owner/name"):
            repository_key(malformed)


def test_a_dot_only_component_names_no_work_repository() -> None:
    """A malformed key is never a repository approval, so nothing is staged (#1661 F4)."""
    assert work_repository("code://github/../../issues/1") is None
    assert work_repository("code://github/owner/../issues/1") is None
    assert work_repository("code://github/owner/./pulls/1") is None


def test_an_interrupted_export_never_becomes_the_checkout(
    repository: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``repo`` appears only once the export is complete, so a resume never adopts a torn tree."""
    (repository / "second.txt").write_text("also approved")
    _git(repository, "add", "second.txt")
    _git(repository, "commit", "-qm", "second file")
    copy = shutil.copyfileobj
    copied: list[Any] = []

    def torn(source: Any, target: Any, *args: Any, **kwargs: Any) -> None:
        if copied:
            raise RuntimeError("disk full")
        copied.append(source)
        copy(source, target, *args, **kwargs)

    monkeypatch.setattr(shutil, "copyfileobj", torn)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with pytest.raises(RuntimeError, match="disk full"):
        stage_checkout(repository, workspace)
    assert not (workspace / "repo").exists()
    assert list(workspace.iterdir()) == [], "the export left nothing behind"


def test_a_checkout_larger_than_the_bound_is_refused(repository: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with pytest.raises(ValueError, match="byte bound"):
        stage_checkout(repository, workspace, max_bytes=16)
    assert not (workspace / "repo").exists()


@pytest.mark.anyio
async def test_the_wrapper_stages_the_approved_checkout_before_the_harness(
    repository: Path, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    harness = _RecordingHarness()
    wrapper = CheckoutHarness(harness, {"owner/repo": repository}, clock=lambda: _NOW)
    assert wrapper.name == harness.name
    await wrapper.run(_envelope(workspace))
    assert harness.envelopes, "the harness ran on the prepared workspace"
    assert (workspace / "repo" / "tracked.txt").read_text() == "approved"
    assert not (workspace / "repo" / ".git").exists()


@pytest.mark.anyio
async def test_the_approved_checkout_is_recorded_under_the_harness_stage(
    repository: Path, tmp_path: Path
) -> None:
    """Staging is a Missions stage of its own, timed under the harness span (#1530 §7)."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    profiler = RecordingProfiler()
    wiring = ProfilingWiring(profiler=profiler)
    wrapper = CheckoutHarness(
        _RecordingHarness(), {"owner/repo": repository}, clock=lambda: _NOW, profiling=wiring
    )
    with profiler.trace("dispatch.run"):
        await run_dispatch(wrapper, _envelope(workspace), clock=lambda: _NOW, profiling=wiring)

    assert profiler.span_names == [
        "missions.harness",
        "missions.checkout",
        "missions.artifact_check",
        "missions.stage",
    ]
    harness = profiler.one("missions.harness")
    staging = profiler.one("missions.checkout")
    assert staging.parent_span_id == harness.span_id, "staging belongs to the harness stage"
    assert staging.closed is True


@pytest.mark.anyio
async def test_a_dispatch_with_unapproved_work_records_no_checkout_stage(tmp_path: Path) -> None:
    profiler = RecordingProfiler()
    wrapper = CheckoutHarness(
        _RecordingHarness(),
        {"owner/repo": tmp_path},
        clock=lambda: _NOW,
        profiling=ProfilingWiring(profiler=profiler),
    )
    with profiler.trace("dispatch.run"):
        await wrapper.run(_envelope(tmp_path, "entry:notes"))

    assert "missions.checkout" not in profiler.span_names


@pytest.mark.anyio
async def test_an_unstageable_checkout_is_reviewed_as_a_failed_run(tmp_path: Path) -> None:
    """The Core reviews a checkout that cannot be made; the attempt is never left claimed
    without a dispatch result (#1661 F1)."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    harness = _RecordingHarness()
    wrapper = CheckoutHarness(harness, {"owner/repo": tmp_path / "gone"}, clock=lambda: _NOW)
    result = await run_dispatch(wrapper, _envelope(workspace), clock=lambda: _NOW)
    assert result.outcome is DispatchOutcome.FAILED
    assert "existing directories" in result.log
    assert result.provenance.adapter == harness.name
    assert not harness.envelopes, "the harness never saw a workspace it could not prepare"


@pytest.mark.anyio
async def test_the_export_is_bounded_by_what_the_dispatch_has_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, float] = {}

    def recording_stage(
        source: Path,
        workspace: Path,
        *,
        revision: str = "HEAD",
        timeout: float = 0,
        code: bool = False,
        branch: str = "",
    ) -> Path:
        seen["timeout"] = timeout
        seen["code"] = float(code)
        return workspace / "repo"

    monkeypatch.setattr(checkout, "stage_source", recording_stage)
    wrapper = CheckoutHarness(_RecordingHarness(), {"owner/repo": tmp_path}, clock=lambda: _NOW)
    deadline = _NOW + timedelta(seconds=45)
    await wrapper.run(_envelope(tmp_path, wall=600, deadline=deadline))
    assert seen["timeout"] == 45.0, "the export stops when the dispatch's deadline does"
    await wrapper.run(_envelope(tmp_path, wall=600))
    assert seen["timeout"] == MAX_STAGE_SECONDS


@pytest.mark.anyio
async def test_a_dispatch_without_approved_work_stages_nothing(tmp_path: Path) -> None:
    harness = _RecordingHarness()
    wrapper = CheckoutHarness(harness, {"owner/repo": tmp_path}, clock=lambda: _NOW)
    await wrapper.run(_envelope(tmp_path, "entry:notes"))
    await wrapper.run(_envelope(tmp_path, "code://github/other/repo/issues/1"))
    assert len(harness.envelopes) == 2
    assert not (tmp_path / "repo").exists()


def test_a_managed_host_prepares_the_checkout_inside_the_dispatch(tmp_path: Path) -> None:
    """The managed path installs the same preparing harness as the legacy runner."""
    harness = _RecordingHarness()
    host = MissionHost(
        cast(Any, None),
        cast(Any, None),
        cast(Any, None),
        harness,
        cast(Any, None),
        cast(Any, None),
        clock=lambda: _NOW,
        mission_repos={"owner/repo": tmp_path},
    )
    installed = host.executor._harness
    assert isinstance(installed, CheckoutHarness)
    assert installed.name == harness.name


def test_approved_checkout_stages_only_an_approved_repository(
    repository: Path, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    assert stage_approved_checkout("code://github/owner/repo/issues/1", {}, workspace) is None
    assert not (workspace / "repo").exists()
    assert (
        stage_approved_checkout(
            "code://github/other/repo/issues/1", {"owner/repo": repository}, workspace
        )
        is None
    )
    assert not (workspace / "repo").exists()
    staged = stage_approved_checkout(
        "code://github/Owner/Repo/issues/1", {"owner/repo": repository}, workspace
    )
    assert staged == workspace / "repo"
    assert (staged / "tracked.txt").read_text() == "approved"
    assert not (staged / "untracked-token").exists()


def test_approved_checkout_keeps_a_resumed_checkout(repository: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "repo").mkdir()
    (workspace / "repo" / "in-progress.txt").write_text("kept")
    staged = stage_approved_checkout(
        "code://github/owner/repo/issues/1", {"owner/repo": repository}, workspace
    )
    assert staged == workspace / "repo"
    assert (staged / "in-progress.txt").read_text() == "kept"
    assert not (staged / "tracked.txt").exists()


def _output(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


def test_code_checkout_is_a_self_contained_clone_with_no_remote(
    repository: Path, tmp_path: Path
) -> None:
    """#1466: code mode gives a local `.git` and a branch, never a path or URL back to the owner."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    staged = stage_approved_checkout(
        _WORK,
        {"owner/repo": repository},
        workspace,
        code=True,
        branch="mission/dispatch-1",
    )
    assert staged is not None
    assert (staged / ".git").is_dir()
    assert (staged / "tracked.txt").read_text() == "approved"
    assert not (staged / "untracked-token").exists()
    assert _output(staged, "remote").strip() == "", "no remote, so no push destination"
    assert _output(staged, "branch", "--show-current").strip() == "mission/dispatch-1"
    config = (staged / ".git" / "config").read_text(encoding="utf-8")
    assert str(repository) not in config, "the source work tree is not recorded"

    (staged / "tracked.txt").write_text("fixed")
    _git(staged, "add", "-A")
    _git(staged, "commit", "-qm", "fix the lock")
    assert "fix the lock" in _output(staged, "log", "--oneline")


def test_code_checkout_rejects_a_branch_git_would_refuse(repository: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with pytest.raises(ValueError, match="invalid mission branch"):
        stage_approved_checkout(
            _WORK, {"owner/repo": repository}, workspace, code=True, branch="bad branch"
        )
    assert not (workspace / "repo").exists()


def test_mission_branch_is_stable_and_safe() -> None:
    assert checkout.mission_branch("01JGF7V3B6Q0K3M5N7P9R1T2V4") == (
        "mission/01JGF7V3B6Q0K3M5N7P9R1T2V4"
    )
    assert checkout.mission_branch("a b/c?") == "mission/a-b-c"
    assert checkout.mission_branch("") == "mission/workspace"


class _EditingHarness:
    """A harness that edits and commits in the staged checkout, as a code mission would."""

    name = "editing"

    def __init__(self, *, commit: bool = True) -> None:
        self.commit = commit

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        repository = envelope.workspace / "repo"
        (repository / "tracked.txt").write_text("fixed")
        (repository / "new-file.txt").write_text("new")
        if self.commit:
            _git(repository, "add", "-A")
            _git(repository, "commit", "-qm", "fix the lock")
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=DispatchOutcome.COMPLETED,
            report="fixed",
            evidence=(),
            artifacts=(),
            log="",
            proposed_delta=None,
            usage=Usage(),
            provenance=ModelProvenance(adapter=self.name, model=None, at=_NOW),
        )


@pytest.mark.anyio
async def test_code_harness_collects_commits_and_diff(repository: Path, tmp_path: Path) -> None:
    """The agent's local commits and diff reach the Core as PPMA-collected artifacts."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    wrapper = CheckoutHarness(
        _EditingHarness(), {"owner/repo": repository}, clock=lambda: _NOW, code=True
    )
    result = await wrapper.run(_envelope(workspace))
    paths = {artifact.path for artifact in result.artifacts}
    assert paths == {Path("mission.patch"), Path("mission-commits.txt"), Path("mission-base.txt")}
    patch = (workspace / "mission.patch").read_text(encoding="utf-8")
    assert "-approved" in patch
    assert "+fixed" in patch
    assert "new-file.txt" in patch, "untracked work is part of the collected diff"
    assert "fix the lock" in (workspace / "mission-commits.txt").read_text(encoding="utf-8")
    assert (workspace / "mission-base.txt").read_text(encoding="utf-8").strip()
    assert any("local commit" in item for item in result.evidence)


@pytest.mark.anyio
async def test_code_harness_collects_an_uncommitted_diff(repository: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    wrapper = CheckoutHarness(
        _EditingHarness(commit=False), {"owner/repo": repository}, clock=lambda: _NOW, code=True
    )
    result = await wrapper.run(_envelope(workspace))
    assert {artifact.path for artifact in result.artifacts} == {
        Path("mission.patch"),
        Path("mission-base.txt"),
    }
    assert "+fixed" in (workspace / "mission.patch").read_text(encoding="utf-8")


@pytest.mark.anyio
async def test_archive_checkout_collects_nothing(repository: Path, tmp_path: Path) -> None:
    """Without code mode the workspace has no `.git`, so there is nothing PPMA can collect."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    wrapper = CheckoutHarness(
        _EditingHarness(commit=False), {"owner/repo": repository}, clock=lambda: _NOW
    )
    result = await wrapper.run(_envelope(workspace))
    assert result.artifacts == ()
    assert not (workspace / "mission.patch").exists()


class _LiveHarness(_RecordingHarness):
    """A harness that also takes live input, as a live-input engine would (#279)."""

    supports_live_input = True

    def __init__(self) -> None:
        super().__init__()
        self.delivered: list[tuple[str, LiveInput]] = []

    async def deliver(self, dispatch_id: str, message: LiveInput) -> bool:
        self.delivered.append((dispatch_id, message))
        return True


@pytest.mark.anyio
async def test_checkout_harness_forwards_live_input_to_the_wrapped_harness(
    tmp_path: Path,
) -> None:
    inner = _LiveHarness()
    wrapper = CheckoutHarness(inner, {})
    assert wrapper.supports_live_input
    message = LiveInput(("task-1", "event-1", "event"), "new evidence")
    assert await wrapper.deliver("dispatch-1", message)
    assert inner.delivered == [("dispatch-1", message)]


@pytest.mark.anyio
async def test_checkout_harness_refuses_live_input_without_a_live_harness() -> None:
    wrapper = CheckoutHarness(_RecordingHarness(), {})
    assert not wrapper.supports_live_input
    assert not await wrapper.deliver(
        "dispatch-1", LiveInput(("task-1", "event-1", "event"), "new evidence")
    )
