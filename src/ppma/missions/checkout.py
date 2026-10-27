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
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from ppma.hyper_agent.ports.harness import DispatchEnvelope, DispatchResult, Harness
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
MAX_CHECKOUT_BYTES = 512 * 1024 * 1024
"""Bytes one exported tree may hold: a larger checkout is refused rather than written out."""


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
) -> Path:
    """Stage an approved work tree at ``workspace / 'repo'``, keeping one already there.

    A resumed attempt continues on the checkout it was working on. An existing ``repo`` is
    complete by construction: an export is moved into place only once it ends (#1661 F2), so
    only this attempt's own edits, never a truncated or foreign tree, can be there. Blocking
    filesystem and Git work: an event-loop caller offloads it with ``asyncio.to_thread``.
    """
    destination = workspace / "repo"
    if destination.is_symlink():
        raise ValueError("workspace repository cannot be a symbolic link")
    if destination.exists():
        return destination
    return stage_checkout(source, workspace, revision=revision, timeout=timeout)


def stage_approved_checkout(
    work: str | None,
    repositories: Mapping[str, Path],
    workspace: Path,
    *,
    revision: str = "HEAD",
    timeout: float = MAX_STAGE_SECONDS,
) -> Path | None:
    """Stage the repository ``work`` names into ``workspace / 'repo'`` when the owner approved it.

    ``repositories`` maps normalized ``owner/name`` keys to local Git work trees the owner
    explicitly approved. A work key of another kind, or a repository the owner did not approve,
    stages nothing and returns ``None``. A workspace that already holds ``repo`` keeps the
    checkout it was working on, so a resumed attempt continues where it stopped. The checkout is
    the one ``stage_checkout`` makes: tracked files only, no ``.git`` directory and no
    credentials, so the agent can read and edit but cannot commit or push. Blocking: an
    event-loop caller offloads it with ``asyncio.to_thread``.
    """
    source = approved_source(work, repositories)
    if source is None:
        return None
    return stage_source(source, workspace, revision=revision, timeout=timeout)


class CheckoutHarness:
    """A harness that stages the work's approved local checkout before it runs (#862).

    The export is awaited inside the dispatch, so the dispatch's wall clock and deadline bound it
    like the rest of the run, and an export that cannot be made raises: ``run_dispatch`` reports
    it as a FAILED proposal through the same path a harness failure takes, so the Core reviews it
    and a claimed attempt never stays without a result (#1661 F1, F3). A dispatch whose work the
    owner did not approve stages nothing and runs as before. A run in a worker thread cannot be
    cancelled once started, so a slow export finishes on its own after the dispatch has ended.
    """

    def __init__(
        self,
        harness: Harness,
        repositories: Mapping[str, Path],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._harness = harness
        self._repositories = dict(repositories)
        self._clock = clock

    @property
    def name(self) -> str:
        return self._harness.name

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        source = approved_source(envelope.work, self._repositories)
        if source is not None:
            seconds = min(remaining_seconds(envelope, self._clock()), MAX_STAGE_SECONDS)
            await asyncio.to_thread(
                stage_source, source, envelope.workspace, timeout=max(seconds, 1.0)
            )
        return await self._harness.run(envelope)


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
