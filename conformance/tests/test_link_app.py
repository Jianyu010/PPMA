"""Unit tests for the fake connector fixture: the stream's start, stop and failed start."""

import socket
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from ppma_conformance import link_app
from ppma_conformance.link_app import FakeLinkApp


@contextmanager
def listener(reply: bytes) -> Iterator[str]:
    """A loopback socket that accepts connections and answers only what ``reply`` holds."""
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = int(server.getsockname()[1])
    held: list[socket.socket] = []

    def accept() -> None:
        try:
            while True:
                connection, _ = server.accept()
                held.append(connection)
                connection.sendall(reply)
        except OSError:
            pass  # The test closed the listener.

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.close()
        for connection in held:
            connection.close()


def linked(app: FakeLinkApp, address: str) -> None:
    """Point the fixture at ``address``, as a pairing would."""
    app.connection = {"ppma_url": address, "space": "me", "token": "app-token"}


def test_connect_stops_the_reader_when_the_stream_never_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(link_app, "STREAM_START_TIMEOUT", 0.5)
    with listener(b"") as address:  # Accepts the connection, never sends the response headers.
        app = FakeLinkApp(tmp_path / "native")
        app.start()
        linked(app, address)
        started = time.monotonic()
        with pytest.raises(RuntimeError, match="did not start"):
            app.connect()
        assert time.monotonic() - started < 10  # The reader stopped instead of blocking the join.
        assert app._reader is None  # Nothing left for the fixture's close() to time out on.
        app.close()


def test_connect_and_disconnect_round_trip_records_no_error(tmp_path: Path) -> None:
    with listener(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n") as address:
        app = FakeLinkApp(tmp_path / "native")
        app.start()
        linked(app, address)
        app.connect()
        app.disconnect()
        assert app._reader is None
        assert app.errors == []
        app.close()


def test_a_pairing_put_answers_when_the_stream_never_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pairing whose stream fails answers a status and forgets the link, as the bridge expects."""
    monkeypatch.setattr(link_app, "STREAM_START_TIMEOUT", 0.5)
    with listener(b"") as address:  # Accepts the connection, never sends the response headers.
        app = FakeLinkApp(tmp_path / "native")
        app.start()
        try:
            with httpx.Client(trust_env=False, timeout=20) as client:
                result = client.put(
                    app.address + "/_ppma/connection",
                    headers={"X-PPMA-Pairing-Key": app.key},
                    json={"ppma_url": address, "space": "me", "token": "app-token"},
                )
            assert result.status_code == 502, "a failed pairing is answered, not dropped"
            assert "did not start" in result.json()["detail"]
            assert app.connection is None, "the half-established link is not kept"
        finally:
            app.close()


class _ReaderThatNeverStops:
    """A reader thread that outlives the join, as one behind a wedged event loop would."""

    def join(self, timeout: float | None = None) -> None:
        return None

    def is_alive(self) -> bool:
        return True


def test_an_unlink_that_cannot_stop_the_stream_answers_a_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A DELETE the fixture cannot complete answers, and forgets the link it can no longer serve."""
    app = FakeLinkApp(tmp_path / "native")
    app.start()
    linked(app, "http://127.0.0.1:1")  # Never contacted: the reader below replaces the stream.
    monkeypatch.setattr(app, "_reader", _ReaderThatNeverStops())
    try:
        with httpx.Client(trust_env=False, timeout=20) as client:
            result = client.delete(
                app.address + "/_ppma/connection",
                headers={"X-PPMA-Pairing-Key": app.key},
            )
        assert result.status_code == 502, "a failed unlink is answered, not dropped"
        assert "did not stop" in result.json()["detail"]
        assert app.connection is None, "the link the fixture cannot stream is not kept"
    finally:
        app.close()  # A reader that would not stop must not hold up the endpoint's teardown.
    assert not app.discovery.exists(), "the discovery record goes with the endpoint"


class _StreamThatFailsWhileReading:
    """The stream the fixture reads, failing the way httpx reports a stream closed under it."""

    async def __aenter__(self) -> "_StreamThatFailsWhileReading":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def raise_for_status(self) -> None:
        return None

    async def aiter_lines(self) -> AsyncIterator[str]:
        yield "data: {}"  # A line arrives, then the stream is closed under the reader.
        raise httpx.StreamClosed()


class _ClientWhoseStreamCloses:
    """Stands in for httpx.AsyncClient: it connects, and its stream fails at the first read."""

    def __init__(self, **kwargs: Any) -> None:
        return None

    async def __aenter__(self) -> "_ClientWhoseStreamCloses":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def stream(self, *args: Any, **kwargs: Any) -> _StreamThatFailsWhileReading:
        return _StreamThatFailsWhileReading()


def test_a_stream_error_while_reading_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """httpx reports a closed stream as a StreamError, which is not an HTTPError."""
    monkeypatch.setattr("ppma_conformance.link_app.httpx.AsyncClient", _ClientWhoseStreamCloses)
    app = FakeLinkApp(tmp_path / "native")
    app.start()
    linked(app, "http://127.0.0.1:1")  # Never contacted: the client above replaces the stream.
    try:
        app.connect()  # The stream starts, then the read fails.
        app.disconnect()
        assert app.errors, "a stream that fails while reading is recorded, not just printed"
        assert "fake connector stream failed" in app.errors[0]
        assert "StreamClosed" in app.errors[0]
    finally:
        app.close()
