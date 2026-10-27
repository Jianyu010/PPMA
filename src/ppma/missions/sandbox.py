"""Sandbox — one private workspace directory per dispatch (ARCHITECTURE.md §2, 03).

v0 isolation is a private directory only: a path built from a validated dispatch id (no path
traversal) created with mode ``0o700``. Network limits, tool limits and short-lived credentials
are NOT enforced here; real harness adapters own those later (Route A already runs in existing
harness sandboxes). Agents may write only this directory (AGENTS.md invariant 4).
"""

import re
import shutil
from pathlib import Path

from ppma.common.profiling import NO_PROFILING, Component, ProfilingWiring

_DISPATCH_ID_RE = re.compile(r"^[0-9A-Za-z_-]+$")


def is_dispatch_id(value: str) -> bool:
    """Whether ``value`` is a valid dispatch id (a safe single path segment).

    The take directory's sandbox workspaces are the subdirectories the sandbox creates, one per
    dispatch id; the take uses this predicate to tell them from unrelated entries (PPMA#227).
    """
    return _DISPATCH_ID_RE.fullmatch(value) is not None


class Sandbox:
    """Own the workspace tree: one private directory per dispatch, keyed by ``dispatch_id``."""

    def __init__(self, root: Path, *, profiling: ProfilingWiring = NO_PROFILING) -> None:
        self._root = root
        self._profiler = profiling.profiler

    def create(self, dispatch_id: str) -> Path:
        """Create and return ``root / dispatch_id`` (private, mode 0o700).

        Rejects dispatch ids that could escape the root (path traversal). An existing directory
        raises ``FileExistsError``.
        """
        path = self.path(dispatch_id)
        path.mkdir(mode=0o700)
        return path

    def reopen(self, dispatch_id: str) -> Path:
        """The dispatch's workspace for a resumed run: kept from the cut-off attempt, or made.

        The sandbox outlives a restart for the mission's lifetime (ADR-0029 point 1, #171).
        """
        with self._profiler.span("missions.sandbox", component=Component.MISSIONS):
            path = self.path(dispatch_id)
            path.mkdir(mode=0o700, exist_ok=True)
            return path

    def workspaces(self) -> tuple[str, ...]:
        """The dispatch ids with a workspace under the root (directories named by a valid id)."""
        if not self._root.is_dir():
            return ()
        return tuple(
            sorted(
                entry.name
                for entry in self._root.iterdir()
                if entry.is_dir() and not entry.is_symlink() and is_dispatch_id(entry.name)
            )
        )

    def remove(self, dispatch_id: str) -> None:
        """Delete the dispatch's workspace tree; a missing workspace is a no-op."""
        with self._profiler.span("missions.sandbox", component=Component.MISSIONS):
            shutil.rmtree(self.path(dispatch_id), ignore_errors=True)

    def path(self, dispatch_id: str) -> Path:
        """Resolve ``dispatch_id`` to a path under the root, rejecting traversal."""
        if not is_dispatch_id(dispatch_id):
            raise ValueError(f"invalid dispatch id: {dispatch_id!r}")
        return self._root / dispatch_id
