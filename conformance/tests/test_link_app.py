"""Unit tests for the fake connector fixture: the stream's start, stop and failed start."""

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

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
