"""Stage an explicitly approved local Git revision in a mission workspace.

This is a preparation primitive, not an authorization policy: the owner approves the source
repository (``PPMA_MISSION_REPOS``) and the Core names it through the dispatch's Worker key.
No credentials are copied.
"""

import asyncio
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from ppma.common.profiling import NO_PROFILING, Component, ProfilingWiring
from ppma.hyper_agent.ports.harness import (
    Artifact,
    DispatchEnvelope,
    DispatchResult,
    Harness,
    LiveInput,
    live_input_of,
)
from ppma.missions.worker import remaining_seconds

_REPOSITORY_PART = r"[A-Za-z0-9._-]*[A-Za-z0-9_-][A-Za-z0-9._-]*"
"""One ``owner`` or ``name`` component: a name with a character that is neither ``.`` nor ``..``,
so a dot-only component names no repository (#1661 F4)."""
_REPOSITORY = re.compile(rf"^(?P<owner>{_REPOSITORY_PART})/(?P<name>{_REPOSITORY_PART})$")
_GITHUB_WORK = re.compile(
    rf"^code://github/(?P<owner>{_REPOSITORY_PART})/"
    rf"(?P<name>{_REPOSITORY_PART})/(?:issues|pulls)/[0-9]+$"
)

MAX_STAGE_SECONDS = 300.0
"""Seconds one export may take at most, however much budget the dispatch has left."""
CheckoutPreparer = Callable[[DispatchEnvelope], Awaitable[bool]]
"""An injected preparation path; False uses the approved local source as before."""
MAX_CHECKOUT_BYTES = 512 * 1024 * 1024
"""Bytes one exported tree may hold: a larger checkout is refused rather than written out."""
MAX_PATCH_BYTES = 8 * 1024 * 1024
"""Bytes one collected diff may hold: a larger diff is truncated, never silently dropped."""
MISSION_BRANCH_PREFIX = "mission/"
"""The local branch a code checkout starts on. It is never pushed by the mission."""


def repository_key(value: str) -> str:
    """Normalize an ``owner/name`` GitHub repository name, or reject it.

    GitHub repository names are case-insensitive, so approvals compare in lower case.
    """
    match = _REPOSITORY.fullmatch(value)
    if match is None:
        raise ValueError(f"not an owner/name repository: {value!r}")
    return f"{match['owner']}/{match['name']}".lower()


def work_repository(work: str | None) -> str | None:
    """The ``owner/name`` a GitHub work URI names, or ``None`` for any other Worker key.

    The Worker keys are ``code://github/<owner>/<repo>/issues/<n>`` and ``.../pulls/<n>``
    (``ppma.core.workers.keys``); only those name a repository this workspace can prepare.
    """
    match = _GITHUB_WORK.fullmatch(work) if work else None
    return repository_key(f"{match['owner']}/{match['name']}") if match else None


def approved_source(work: str | None, repositories: Mapping[str, Path]) -> Path | None:
    """The local work tree ``work`` names when the owner approved it, or ``None``.

    Pure and cheap: a caller on the event loop uses it to decide whether a checkout is due, and
    offloads the export itself (``stage_source``) to a worker thread.
    """
    repository = work_repository(work)
    return repositories.get(repository) if repository is not None else None


def stage_source(
    source: Path,
    workspace: Path,
    *,
    revision: str = "HEAD",
    timeout: float = MAX_STAGE_SECONDS,
    code: bool = False,
    branch: str = f"{MISSION_BRANCH_PREFIX}workspace",
    max_bytes: int = MAX_CHECKOUT_BYTES,
) -> Path:
    """Stage an approved work tree at ``workspace / 'repo'``, keeping one already there.

    A resumed attempt continues on the checkout it was working on. An existing ``repo`` is
    complete by construction: an export is moved into place only once it ends (#1661 F2), so
    only this attempt's own edits, never a truncated or foreign tree, can be there. With
    ``code`` the checkout is a shallow clone with its own ``.git`` and no remote, so the
    mission can run commands and commit locally; ``revision`` other than ``HEAD`` still takes
    the credential-free archive export. Blocking filesystem and Git work: an event-loop caller
    offloads it with ``asyncio.to_thread``.
    """
    destination = workspace / "repo"
    if destination.is_symlink():
        raise ValueError("workspace repository cannot be a symbolic link")
    if destination.exists():
        return destination
    if code and revision == "HEAD":
        return stage_clone(source, workspace, timeout=timeout, branch=branch, max_bytes=max_bytes)
    return stage_checkout(
        source, workspace, revision=revision, timeout=timeout, max_bytes=max_bytes
    )


def stage_approved_checkout(
    work: str | None,
    repositories: Mapping[str, Path],
    workspace: Path,
    *,
    revision: str = "HEAD",
    timeout: float = MAX_STAGE_SECONDS,
    code: bool = False,
    branch: str = f"{MISSION_BRANCH_PREFIX}workspace",
) -> Path | None:
    """Stage the repository ``work`` names into ``workspace / 'repo'`` when the owner approved it.

    ``repositories`` maps normalized ``owner/name`` keys to local Git work trees the owner
    explicitly approved. A work key of another kind, or a repository the owner did not approve,
    stages nothing and returns ``None``. A workspace that already holds ``repo`` keeps the
    checkout it was working on, so a resumed attempt continues where it stopped. With ``code``
    the checkout is a shallow clone with a local branch and no remote: the agent can read, edit,
    run commands and commit, but holds no credentials and cannot push. Without it the checkout
    is the one ``stage_checkout`` makes — tracked files only, no ``.git`` directory. Blocking:
    an event-loop caller offloads it with ``asyncio.to_thread``.
    """
    source = approved_source(work, repositories)
    if source is None:
        return None
    return stage_source(
        source, workspace, revision=revision, timeout=timeout, code=code, branch=branch
    )


class CheckoutHarness:
    """A harness that stages the work's approved local checkout before it runs (#862).

    The export is awaited inside the dispatch, so the dispatch's wall clock and deadline bound it
    like the rest of the run, and an export that cannot be made raises: ``run_dispatch`` reports
    it as a FAILED proposal through the same path a harness failure takes, so the Core reviews it
    and a claimed attempt never stays without a result (#1661 F1, F3). A dispatch whose work the
    owner did not approve stages nothing and runs as before. A run in a worker thread cannot be
    cancelled once started, so a slow export finishes on its own after the dispatch has ended.

    With ``code`` the export is a shallow clone with its own ``.git`` and no remote, and after
    the run the harness collects the mission's local commits, its working-tree diff and the base
    revision it started from as artifacts. The mission still holds no credentials: it cannot push
    or open a pull request.
    """

    def __init__(
        self,
        harness: Harness,
        repositories: Mapping[str, Path],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        code: bool = False,
        profiling: ProfilingWiring = NO_PROFILING,
        prepare: CheckoutPreparer | None = None,
    ) -> None:
        self._harness = harness
        self._repositories = dict(repositories)
        self._clock = clock
        self._code = code
        self._profiler = profiling.profiler
        self._prepare = prepare

    @property
    def name(self) -> str:
        return self._harness.name

    @property
    def supports_live_input(self) -> bool:
        """Whether the wrapped harness takes live input (#279); this wrapper adds nothing."""
        return live_input_of(self._harness) is not None

    async def deliver(self, dispatch_id: str, message: LiveInput) -> bool:
        """Forward one live input to the wrapped harness; a plain harness takes none (§6.2)."""
        target = live_input_of(self._harness)
        if target is None:
            return False
        return await target.deliver(dispatch_id, message)

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        source = approved_source(envelope.work, self._repositories)
        branch = mission_branch(envelope.dispatch_id)
        prepared = await self._prepare(envelope) if source is not None and self._prepare else False
        if source is not None and not prepared:
            seconds = min(remaining_seconds(envelope, self._clock()), MAX_STAGE_SECONDS)
            # The export is blocking, so it runs in a thread; the span stays in the event loop
            # and times the hop as well, as ``missions.artifact_check`` does (#1530 §7).
            with self._profiler.span("missions.checkout", component=Component.MISSIONS):
                await asyncio.to_thread(
                    stage_source,
                    source,
                    envelope.workspace,
                    timeout=max(seconds, 1.0),
                    code=self._code,
                    branch=branch,
                )
        result = await self._harness.run(envelope)
        if self._code and source is not None:
            result = await asyncio.to_thread(
                _collect_code_result, envelope.workspace, result, branch
            )
        return result


def mission_branch(dispatch_id: str) -> str:
    """The local branch name a dispatch's code checkout starts on: stable across a resume."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "-", dispatch_id).strip("-")[:64]
    return f"{MISSION_BRANCH_PREFIX}{safe or 'workspace'}"


def _git(repository: Path, *args: str, timeout: float = MAX_STAGE_SECONDS) -> str:
    """Run one Git command in ``repository`` and return its standard output."""
    ran = subprocess.run(
        ["git", "-C", str(repository), *args],
        capture_output=True,
        check=True,
        timeout=timeout,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return ran.stdout


def _collect_code_result(workspace: Path, result: DispatchResult, branch: str) -> DispatchResult:
    """Add the mission's local commits and diff to ``result`` as reviewable artifacts.

    The mission's own report stays a proposal. These artifacts are collected by PPMA, not named
    by the agent, so a diff the agent did not mention is still visible to the Core. A checkout
    without ``.git`` (the archive export) is left alone.
    """
    repository = workspace / "repo"
    if not (repository / ".git").exists():
        return result
    try:
        head = _git(repository, "rev-parse", "HEAD").strip()
        base = _git(repository, "rev-list", "--max-parents=0", "HEAD").strip().splitlines()
        if not base:
            raise ValueError("the checkout has no recorded base commit")
        # Stage untracked files too (honouring .gitignore), so the diff is the whole work tree.
        subprocess.run(
            ["git", "-C", str(repository), "add", "-A"],
            capture_output=True,
            check=True,
            timeout=MAX_STAGE_SECONDS,
        )
        patch = _git(repository, "diff", "--cached", "--binary", base[0])
        commits = _git(repository, "log", "--oneline", "--no-decorate", f"{base[0]}..HEAD")
    except (OSError, subprocess.CalledProcessError, ValueError) as exc:
        return replace(
            result,
            evidence=(*result.evidence, f"PPMA could not collect the checkout's diff: {exc}"),
        )
    artifacts = list(result.artifacts)
    evidence = list(result.evidence)
    artifacts.append(
        Artifact(
            path=Path("mission-base.txt"),
            mime_type="text/plain",
            description="The commit the mission's changes apply to, collected by PPMA",
        )
    )
    _write_bounded(workspace / "mission-base.txt", f"{base[0]}\n")
    if patch.strip():
        artifacts.append(
            Artifact(
                path=Path("mission.patch"),
                mime_type="text/x-diff",
                description="Changes made in the approved checkout, collected by PPMA",
            )
        )
        _write_bounded(workspace / "mission.patch", patch)
    if commits.strip():
        artifacts.append(
            Artifact(
                path=Path("mission-commits.txt"),
                mime_type="text/plain",
                description="Commits made locally in the approved checkout, collected by PPMA",
            )
        )
        _write_bounded(workspace / "mission-commits.txt", commits)
        evidence.append(f"PPMA collected {len(commits.splitlines())} local commit(s) on {branch}")
    evidence.append(f"PPMA: checkout HEAD at {head} (base {base[0]})")
    return replace(result, artifacts=tuple(artifacts), evidence=tuple(evidence))


def _write_bounded(path: Path, text: str) -> None:
    """Write ``text``, cutting it to ``MAX_PATCH_BYTES`` with a visible marker."""
    data = text.encode("utf-8")
    if len(data) > MAX_PATCH_BYTES:
        text = data[:MAX_PATCH_BYTES].decode("utf-8", "ignore") + "\n[truncated by PPMA]\n"
    path.write_text(text, encoding="utf-8")


def stage_checkout(
    source: Path,
    workspace: Path,
    *,
    revision: str = "HEAD",
    timeout: float = MAX_STAGE_SECONDS,
    max_bytes: int = MAX_CHECKOUT_BYTES,
) -> Path:
    """Export tracked files at ``revision`` into a fresh ``workspace / 'repo'``.

    Reject links, special archive entries and unsafe paths instead of unpacking
    arbitrary Git trees. Never export the source's .git directory or untracked files.
    The caller is responsible for approving the source and the revision.
    """
    if not source.is_dir() or not workspace.is_dir() or workspace.is_symlink():
        raise ValueError("source and workspace must be existing directories")
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    if not revision or revision.startswith("-"):
        raise ValueError("invalid revision")
    destination = workspace / "repo"
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)

    # The export lands in a private directory on the workspace's own filesystem and is moved into
    # place only when it is complete, so ``repo`` never holds a partial tree.
    with tempfile.TemporaryDirectory(prefix=".mission-checkout-", dir=workspace) as temporary:
        staging = Path(temporary) / "repo"
        archive = Path(temporary) / "checkout.tar"
        with archive.open("wb") as output:
            subprocess.run(
                [
                    "git",
                    "-c",
                    "protocol.file.allow=never",
                    "-C",
                    str(source),
                    "archive",
                    "--format=tar",
                    "--",
                    revision,
                ],
                stdout=output,
                stderr=subprocess.PIPE,
                check=True,
                timeout=timeout,
            )
        if archive.stat().st_size > max_bytes:
            raise ValueError(f"checkout exceeds its {max_bytes} byte bound")
        with tarfile.open(archive, "r:") as tar:
            members = tar.getmembers()
            total = 0
            for member in members:
                name = PurePosixPath(member.name)
                if (
                    name.is_absolute()
                    or not name.parts
                    or any(part in (".", "..", ".git") for part in name.parts)
                    or not (member.isfile() or member.isdir())
                ):
                    raise ValueError(f"unsafe checkout entry: {member.name!r}")
                total += member.size
                if total > max_bytes:
                    raise ValueError(f"checkout exceeds its {max_bytes} byte bound")
            staging.mkdir(mode=0o700)
            for member in members:
                target = staging.joinpath(*PurePosixPath(member.name).parts)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    data = tar.extractfile(member)
                    if data is None:
                        raise ValueError("missing archive payload")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with data, target.open("xb") as output:
                        shutil.copyfileobj(data, output)
                # Git tracks only the executable bit, not arbitrary POSIX mode bits.
                # git archive may encode group-write permissions (0o775).
                mode = 0o755 if member.isdir() or member.mode & 0o111 else 0o644
                os.chmod(target, mode)
        os.replace(staging, destination)
    return destination


def stage_clone(
    source: Path,
    workspace: Path,
    *,
    timeout: float = MAX_STAGE_SECONDS,
    branch: str = f"{MISSION_BRANCH_PREFIX}workspace",
    max_bytes: int = MAX_CHECKOUT_BYTES,
) -> Path:
    """Clone an approved work tree at HEAD into a fresh ``workspace / 'repo'``.

    The clone is shallow (one commit) and self-contained: it copies the tracked tree and its
    ``.git`` rather than linking to the source. Its remote is removed before it is moved into
    place, so the mission holds no path or URL back to the owner's work tree and no credentials;
    a fresh local ``branch`` gives its commits a name without touching the source. Commits work
    without the owner's Git identity because the clone carries its own.

    Reject a source or workspace that is not an existing directory, a branch name Git would
    reject, and a clone larger than ``max_bytes``. Blocking: an event-loop caller offloads it
    with ``asyncio.to_thread``.
    """
    if not source.is_dir() or not workspace.is_dir() or workspace.is_symlink():
        raise ValueError("source and workspace must be existing directories")
    if timeout <= 0 or max_bytes <= 0:
        raise ValueError("timeout and max_bytes must be positive")
    if not _BRANCH.fullmatch(branch) or ".." in branch or branch.endswith(("/", ".lock")):
        raise ValueError(f"invalid mission branch: {branch!r}")
    destination = workspace / "repo"
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)

    with tempfile.TemporaryDirectory(prefix=".mission-checkout-", dir=workspace) as temporary:
        staging = Path(temporary) / "repo"
        _run(
            [
                "git",
                "clone",
                "--no-local",
                "--depth",
                "1",
                "--",
                str(source),
                str(staging),
            ],
            timeout=timeout,
        )
        # Drop every way back to the source: no remote, no fetch metadata, no owner identity.
        _run(["git", "-C", str(staging), "remote", "remove", "origin"], timeout=timeout)
        _run(["git", "-C", str(staging), "config", "user.name", "PPMA mission"], timeout=timeout)
        _run(
            ["git", "-C", str(staging), "config", "user.email", "mission@ppma.invalid"],
            timeout=timeout,
        )
        _run(["git", "-C", str(staging), "switch", "-c", branch], timeout=timeout)
        for name in ("FETCH_HEAD", "ORIG_HEAD"):
            (staging / ".git" / name).unlink(missing_ok=True)
        total = sum(
            path.stat().st_size
            for path in staging.rglob("*")
            if path.is_file() and not path.is_symlink()
        )
        if total > max_bytes:
            raise ValueError(f"checkout exceeds its {max_bytes} byte bound")
        os.replace(staging, destination)
    return destination


_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")
"""A branch name Git accepts: it starts with an alphanumeric and holds no space or metacharacter."""


def _run(argv: list[str], *, timeout: float) -> None:
    """Run one Git command; a non-zero exit raises ``CalledProcessError``."""
    subprocess.run(argv, capture_output=True, check=True, timeout=timeout)
