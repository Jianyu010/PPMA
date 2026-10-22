"""The linking conformance runner stops its own children without failing the run."""

import io
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast

import httpx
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
    monkeypatch.setattr(conformance_linking, "serving", lambda address, child, nonce: None)
    monkeypatch.setattr(conformance_linking, "stop", lambda child: None)
    log = io.BytesIO()
    assert conformance_linking.start_native_app({}, tmp_path, log, 0) is None
    assert len(started) == 1
    assert b"pairing never advertised" in log.getvalue()


class _Foreign(BaseHTTPRequestHandler):
    """Another process that took the reserved port first: it answers 200 with no nonce."""

    def do_GET(self) -> None:
        body = b'{"ready": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


class _ExitsSoon(_UnkillableTree):
    """Our child, which lost the port: alive for a few polls, then exits."""

    def __init__(self) -> None:
        super().__init__()
        self.polls = 0

    def poll(self) -> int | None:  # type: ignore[override]  # returns the exit code once done
        self.polls += 1
        return None if self.polls < 4 else 1


def test_a_foreign_server_on_a_raced_port_is_a_lost_port_not_a_ready_app() -> None:
    """Only an answer echoing this start's nonce counts, so the runner retries on a fresh port."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Foreign)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        address = f"http://127.0.0.1:{server.server_address[1]}"
        child = cast("subprocess.Popen[bytes]", _ExitsSoon())
        assert conformance_linking.serving(address, child, "this-start") is False
    finally:
        server.shutdown()
        server.server_close()


def test_own_answer_needs_the_nonce() -> None:
    def answer(content: bytes) -> httpx.Response:
        return httpx.Response(503, content=content)

    assert conformance_linking.own_answer(answer(b'{"ready": false, "nonce": "n"}'), "n")
    assert not conformance_linking.own_answer(answer(b'{"ready": false, "nonce": "x"}'), "n")
    assert not conformance_linking.own_answer(answer(b'{"ready": true}'), "n")
    assert not conformance_linking.own_answer(answer(b"<html>"), "n")
