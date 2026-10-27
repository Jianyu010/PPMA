"""Stage an explicitly approved local Git revision in a mission workspace.

This is a preparation primitive, not an authorization policy: the owner approves the source
repository (``PPMA_MISSION_REPOS``) and the Core names it through the dispatch's Worker key.
No credentials are copied.
"""

import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

_REPOSITORY_PART = r"[A-Za-z0-9._-]+"
_REPOSITORY = re.compile(rf"^(?P<owner>{_REPOSITORY_PART})/(?P<name>{_REPOSITORY_PART})$")
_GITHUB_WORK = re.compile(
    rf"^code://github/(?P<owner>{_REPOSITORY_PART})/"
    rf"(?P<name>{_REPOSITORY_PART})/(?:issues|pulls)/[0-9]+$"
)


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


def stage_source(source: Path, workspace: Path, *, revision: str = "HEAD") -> Path:
    """Stage an approved work tree at ``workspace / 'repo'``, keeping one already there.

    A resumed attempt continues on the checkout it was working on. Blocking filesystem and Git
    work: an event-loop caller offloads it with ``asyncio.to_thread``.
    """
    destination = workspace / "repo"
    if destination.is_symlink():
        raise ValueError("workspace repository cannot be a symbolic link")
    if destination.exists():
        return destination
    return stage_checkout(source, workspace, revision=revision)


def stage_approved_checkout(
    work: str | None,
    repositories: Mapping[str, Path],
    workspace: Path,
    *,
    revision: str = "HEAD",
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
    return stage_source(source, workspace, revision=revision)


def stage_checkout(
    source: Path, workspace: Path, *, revision: str = "HEAD", timeout: float = 300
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
    if not revision or revision.startswith("-"):
        raise ValueError("invalid revision")
    destination = workspace / "repo"
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)

    # No credential material is copied into the exported working tree.
    with tempfile.TemporaryDirectory(prefix=".mission-checkout-", dir=workspace) as temporary:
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
        with tarfile.open(archive, "r:") as tar:
            members = tar.getmembers()
            for member in members:
                name = PurePosixPath(member.name)
                if (
                    name.is_absolute()
                    or not name.parts
                    or any(part in (".", "..", ".git") for part in name.parts)
                    or not (member.isfile() or member.isdir())
                ):
                    raise ValueError(f"unsafe checkout entry: {member.name!r}")
            destination.mkdir(mode=0o700)
            try:
                for member in members:
                    target = destination.joinpath(*PurePosixPath(member.name).parts)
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
            except BaseException:
                shutil.rmtree(destination)
                raise
    return destination
