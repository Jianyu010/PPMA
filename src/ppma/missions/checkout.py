"""Stage an explicitly approved local Git revision in a mission workspace.

This is a preparation primitive, not an authorization policy: the Core must choose
and approve the source repository before calling it. No credentials are copied.
"""

import os
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path, PurePosixPath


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
