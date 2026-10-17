"""The linking conformance runner stops its own children without failing the run."""

import os
import subprocess

import pytest

from scripts.conformance_linking import stop


class _UnkillableTree:
    """A child whose tree outlives the stop grace, as a hung grandchild leaves it."""

    def __init__(self) -> None:
        self.pid = 4711
        self.killed = False
        self.waits = 0

    def poll(self) -> None:
        return None

    def wait(self, timeout: float | None = None) -> int:
        self.waits += 1
        if not self.killed:
            raise subprocess.TimeoutExpired(cmd="conformance child", timeout=timeout or 0)
        return 0

    def kill(self) -> None:
        self.killed = True

    def terminate(self) -> None:
        return None


def test_stop_reaps_a_child_that_outlives_the_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows stops a tree with taskkill and POSIX with a signal; both then reap it."""
    child = _UnkillableTree()
    commands: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda command, **kwargs: commands.append(command))
    stop(child)  # type: ignore[arg-type]
    assert child.killed, "a child that outlives the grace is killed outright"
    assert child.waits == 2, "both the graceful wait and the kill are reaped"
    if os.name == "nt":
        assert commands == [["taskkill", "/PID", "4711", "/T", "/F"]]
    else:
        assert commands == []
