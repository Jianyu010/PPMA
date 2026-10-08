"""Sandbox — one private workspace directory per job (docs/architecture.md §2, 03 Agent Module).

v0 isolation is a private directory only: a path built from a validated job id (no path
traversal) created with mode ``0o700``. Network limits, tool limits and short-lived credentials
are NOT enforced here; real harness adapters own those later (Route A already runs in existing
harness sandboxes). Agents may write only this directory (AGENTS.md invariant 4).
"""

import re
import shutil
from pathlib import Path

_JOB_ID_RE = re.compile(r"^[0-9A-Za-z_-]+$")


class Sandbox:
    """Owns the on-disk workspace tree: one private directory per job, keyed by ``job_id``."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def create(self, job_id: str) -> Path:
        """Create and return ``root / job_id`` (private, mode 0o700).

        Rejects job ids that could escape the root (path traversal). An existing directory
        raises ``FileExistsError``.
        """
        path = self.path(job_id)
        path.mkdir(mode=0o700)
        return path

    def remove(self, job_id: str) -> None:
        """Delete the job's workspace tree; a missing workspace is a no-op."""
        shutil.rmtree(self.path(job_id), ignore_errors=True)

    def path(self, job_id: str) -> Path:
        """Resolve ``job_id`` to a path under the root, rejecting traversal."""
        if not _JOB_ID_RE.fullmatch(job_id):
            raise ValueError(f"invalid job id: {job_id!r}")
        return self._root / job_id
