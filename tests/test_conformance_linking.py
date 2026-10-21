"""The linking conformance runner stops its own children without failing the run."""

import io
import os
import subprocess
from pathlib import Path

import pytest

from scripts import conformance_linking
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


class _TreeThatNeverDies(_UnkillableTree):
    """A child still alive after the kill, as one stuck in uninterruptible I/O leaves it."""

    def wait(self, timeout: float | None = None) -> int:
        self.waits += 1
        raise subprocess.TimeoutExpired(cmd="conformance child", timeout=timeout or 0)


def test_stop_survives_a_child_that_outlives_even_the_kill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The wait after the kill is guarded, so stop never raises out of the runner's finally."""
    child = _TreeThatNeverDies()
    monkeypatch.setattr(subprocess, "run", lambda command, **kwargs: None)
    stop(child)  # type: ignore[arg-type]
    assert child.killed
    assert child.waits == 2


def test_an_app_whose_pairing_never_advertises_is_not_retried_as_a_port_race(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A fresh port cannot fix a pairing that never advertised, so the runner says so once."""
    started: list[object] = []

    def popen(*args: object, **kwargs: object) -> _UnkillableTree:
        started.append(args)
        return _UnkillableTree()

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(conformance_linking, "serving", lambda address, child: None)
    monkeypatch.setattr(conformance_linking, "stop", lambda child: None)
    log = io.BytesIO()
    assert conformance_linking.start_native_app({}, tmp_path, log, 0) is None
    assert len(started) == 1
    assert b"pairing never advertised" in log.getvalue()
