"""Offline tests for the scenario-owned gateway double and its stub (#2046)."""

from __future__ import annotations

import http.client
import json
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from tests.scenarios.gui_gateway import (
    GatewayError,
    SettingsConflict,
    _Handler,
    _models_contain,
    _Settings,
    stub_gateway,
)


def test_settings_double_refuses_credentials_and_non_loopback_targets() -> None:
    settings = _Settings()
    with pytest.raises(GatewayError, match="stores no credentials"):
        settings.update(
            "main",
            {"kind": "openai", "base_url": "http://127.0.0.1:9/v1", "model": "m", "api_key": "k"},
        )
    with pytest.raises(GatewayError, match="loopback"):
        settings.update(
            "main", {"kind": "openai", "base_url": "https://api.example.com/v1", "model": "m"}
        )
    with pytest.raises(GatewayError, match="needs a model"):
        settings.update("main", {"kind": "openai", "base_url": "http://127.0.0.1:9/v1"})
    with pytest.raises(GatewayError, match="unsupported engine kind"):
        settings.update("main", {"kind": "mystery"})
    view = settings.update("system1", {"kind": None})
    assert view["status"] == "not_configured"


def test_settings_double_save_test_and_probe_against_the_stub() -> None:
    settings = _Settings()
    with stub_gateway() as gateway:
        saved = settings.update(
            "main", {"kind": "openai", "base_url": gateway, "model": "ppma-journey"}
        )
        assert saved["status"] == "untested"
        assert saved["base_url"] == gateway
        tested = settings.test("main")
        assert tested["status"] == "works"
        assert tested["detail"] is None
        # A probe of different draft values does not move the saved slot.
        probed = settings.probe("main", {"kind": "openai", "base_url": gateway, "model": "other"})
        assert probed["status"] == "failing"
        assert "does not name 'other'" in (probed["detail"] or "")
        assert settings.views()[0]["model"] == "ppma-journey"
        assert settings.views()[0]["status"] == "works"
        assert settings.discover_models("openai")["models"] == ["ppma-journey"]
    # The stub is gone: the same saved engine now fails honestly instead of passing stale.
    failing = settings.test("main")
    assert failing["status"] == "failing"
    assert "did not answer" in (failing["detail"] or "")


def test_settings_double_conflict_and_view_identity() -> None:
    settings = _Settings()
    view = settings.update("main", {"kind": None})
    with pytest.raises(SettingsConflict):
        settings.update("main", {"kind": None, "expected_revision": view["settings_revision"] + 1})
    views = settings.views()
    assert [item["slot"] for item in views] == ["main", "system1"]
    assert views[1]["status"] == "not_configured"


class _InnerApp(BaseHTTPRequestHandler):
    gate: threading.Event | None = None

    def log_message(self, *_args: Any) -> None:
        return None

    def do_GET(self) -> None:
        if self.path.startswith("/_local/ledger"):
            data = json.dumps({"head": 0, "first": 1, "entries": []}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif self.path == "/stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for frame in (b"data: one\n\n", b"data: two\n\n"):
                self.wfile.write(f"{len(frame):x}\r\n".encode("ascii") + frame + b"\r\n")
                self.wfile.flush()
                if _InnerApp.gate is not None and frame.startswith(b"data: one"):
                    # Unblock only after the test has seen the first frame: buffering the whole
                    # stream would deadlock on this gate and fail the test by timeout.
                    assert _InnerApp.gate.wait(timeout=5)
                time.sleep(0.05)
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _proxy_fixture() -> Any:
    """A live gateway double fronting a minimal inner app; returns (proxy_port, inner)."""
    inner = _Server(("127.0.0.1", 0), _InnerApp)
    thread = threading.Thread(target=inner.serve_forever, kwargs={"poll_interval": 0.05})
    thread.start()
    settings = _Settings()
    handler = type(
        "GatewayHandlerUnderTest",
        (_Handler,),
        {"_settings": settings, "_inner_port": inner.server_address[1]},
    )
    proxy = _Server(("127.0.0.1", 0), handler)
    proxy_thread = threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.05})
    proxy_thread.start()
    return proxy, proxy_thread, inner, thread


def _read_json(connection: http.client.HTTPConnection, path: str) -> Any:
    connection.request("GET", path, headers={"Authorization": "Bearer dev"})
    response = connection.getresponse()
    data = response.read()
    assert response.status == 200, data
    return json.loads(data)


def test_proxy_serves_settings_and_forwards_the_rest() -> None:
    proxy, proxy_thread, inner, inner_thread = _proxy_fixture()
    try:
        connection = http.client.HTTPConnection("127.0.0.1", proxy.server_address[1], timeout=5)
        views = _read_json(connection, "/_local/engines")
        assert [view["slot"] for view in views] == ["main", "system1"]
        connection.close()

        connection = http.client.HTTPConnection("127.0.0.1", proxy.server_address[1], timeout=5)
        ledger = _read_json(connection, "/_local/ledger?space=me&after=0&limit=1")
        assert ledger == {"head": 0, "first": 1, "entries": []}
        connection.close()

        connection = http.client.HTTPConnection("127.0.0.1", proxy.server_address[1], timeout=5)
        connection.request("GET", "/nope")
        response = connection.getresponse()
        response.read()
        assert response.status == 404
        connection.close()
    finally:
        proxy.shutdown()
        proxy.server_close()
        proxy_thread.join(timeout=5)
        inner.shutdown()
        inner.server_close()
        inner_thread.join(timeout=5)


def test_bodyless_post_to_test_runs_the_probe_instead_of_422() -> None:
    """F2: fetch POSTs an empty body as Content-Length: 0; the test route must still run."""
    proxy, proxy_thread, inner, inner_thread = _proxy_fixture()
    try:
        port = proxy.server_address[1]

        def post(path: str) -> Any:
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            # body=None sends Content-Length: 0, exactly what the GUI's test fetch does.
            connection.request("POST", path)
            response = connection.getresponse()
            payload = json.loads(response.read())
            connection.close()
            return response.status, payload

        with stub_gateway() as gateway:
            put = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            body = json.dumps({"kind": "openai", "base_url": gateway, "model": "ppma-journey"})
            put.request("PUT", "/_local/engines/main", body=body)
            saved_response = put.getresponse()
            assert saved_response.status == 200
            saved_response.read()
            put.close()
            status, tested = post("/_local/engines/main/test")
            assert status == 200
            assert tested["status"] == "works"
    finally:
        proxy.shutdown()
        proxy.server_close()
        proxy_thread.join(timeout=5)
        inner.shutdown()
        inner.server_close()
        inner_thread.join(timeout=5)


def test_proxy_streams_the_childs_answer_without_buffering() -> None:
    proxy, proxy_thread, inner, inner_thread = _proxy_fixture()
    gate = threading.Event()
    _InnerApp.gate = gate
    try:
        connection = http.client.HTTPConnection("127.0.0.1", proxy.server_address[1], timeout=5)
        connection.request("GET", "/stream")
        response = connection.getresponse()
        assert response.status == 200
        first = response.read1(64)
        assert b"data: one" in first
        # The inner app holds its second frame until this gate opens: arriving here proves the
        # first frame crossed the proxy before the upstream finished.
        gate.set()
        rest = response.read()
        assert b"data: two" in rest
        connection.close()
    finally:
        gate.set()
        _InnerApp.gate = None
        proxy.shutdown()
        proxy.server_close()
        proxy_thread.join(timeout=5)
        inner.shutdown()
        inner.server_close()
        inner_thread.join(timeout=5)


def test_routing_write_consumes_its_body_and_keeps_the_connection_in_sync() -> None:
    """F10: a 404 for an unimplemented routing write must not poison the next request."""

    class _RedirectStub(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            return None

        def do_GET(self) -> None:
            if self.path == "/v1/models":
                self.send_response(302)
                self.send_header("Location", "http://203.0.113.10/v1/models")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

    inner = _Server(("127.0.0.1", 0), _InnerApp)
    inner_thread = threading.Thread(target=inner.serve_forever, kwargs={"poll_interval": 0.05})
    inner_thread.start()
    settings = _Settings()
    handler = type(
        "GatewayHandlerF10",
        (_Handler,),
        {"_settings": settings, "_inner_port": inner.server_address[1]},
    )
    proxy = _Server(("127.0.0.1", 0), handler)
    proxy_thread = threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.05})
    proxy_thread.start()
    try:
        connection = http.client.HTTPConnection("127.0.0.1", proxy.server_address[1], timeout=5)
        connection.request("PUT", "/_local/routing", body=json.dumps({"enabled": True}))
        response = connection.getresponse()
        response.read()
        assert response.status == 404
        # The unread body would be parsed as the next request's status line without the fix.
        connection.request("GET", "/_local/engines")
        response = connection.getresponse()
        assert response.status == 200
        json.loads(response.read())
        connection.close()
    finally:
        proxy.shutdown()
        proxy.server_close()
        proxy_thread.join(timeout=5)
        inner.shutdown()
        inner.server_close()
        inner_thread.join(timeout=5)


def test_models_probe_refuses_redirects_off_loopback() -> None:
    """F11/F13: a loopback 302 must fail the probe and must never reach the redirect target."""
    hits: list[str] = []

    class _TargetStub(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            return None

        def do_GET(self) -> None:
            hits.append(self.path)
            data = json.dumps({"data": [{"id": "ppma-journey"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    target = _Server(("127.0.0.1", 0), _TargetStub)
    target_thread = threading.Thread(target=target.serve_forever, kwargs={"poll_interval": 0.05})
    target_thread.start()

    class _RedirectStub(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            return None

        def do_GET(self) -> None:
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{target.server_address[1]}/v1/models")
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = _Server(("127.0.0.1", 0), _RedirectStub)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    thread.start()
    try:
        origin = f"http://127.0.0.1:{server.server_address[1]}/v1"
        valid, detail = _models_contain(origin, "ppma-journey")
        assert valid is False
        assert "did not answer" in (detail or "")
        # The redirect target serves a valid model list: reaching it would have PASSED the
        # probe, so an empty hit log proves the redirect was refused, not merely unlucky.
        assert hits == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        target.shutdown()
        target.server_close()
        target_thread.join(timeout=5)


def test_close_delimited_response_ends_for_the_client() -> None:
    """F20: a body the child ends by closing the connection must reach the client's EOF."""

    class _CloseStub(BaseHTTPRequestHandler):
        # BaseHTTPRequestHandler's default HTTP/1.0: no Content-Length, the body ends
        # when the handler returns and the connection closes.
        def log_message(self, *_args: Any) -> None:
            return None

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"closed": true}')
            self.wfile.flush()

    inner = _Server(("127.0.0.1", 0), _CloseStub)
    inner_thread = threading.Thread(target=inner.serve_forever, kwargs={"poll_interval": 0.05})
    inner_thread.start()
    settings = _Settings()
    handler = type(
        "GatewayHandlerF20",
        (_Handler,),
        {"_settings": settings, "_inner_port": inner.server_address[1]},
    )
    proxy = _Server(("127.0.0.1", 0), handler)
    proxy_thread = threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.05})
    proxy_thread.start()
    try:
        connection = http.client.HTTPConnection("127.0.0.1", proxy.server_address[1], timeout=5)
        connection.request("GET", "/raw")
        response = connection.getresponse()
        assert response.status == 200
        # Without the fix both sides wait on each other and this read hangs past 5 s.
        assert json.loads(response.read()) == {"closed": True}
        connection.close()
    finally:
        proxy.shutdown()
        proxy.server_close()
        proxy_thread.join(timeout=5)
        inner.shutdown()
        inner.server_close()
        inner_thread.join(timeout=5)


def test_stop_child_terminates_by_pid_without_a_group_signal() -> None:
    """F8: the child shares the gateway's group, so teardown must signal the PID, not a PGID."""
    from tests.scenarios.gui_gateway import _stop_child

    calls: list[str] = []

    class Stubborn:
        pid = 424242  # Deliberately not a PGID this test owns: killpg(pid, ...) must never run.
        killed = False

        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            calls.append("term")

        def wait(self, timeout: float | None = None) -> int:
            calls.append("wait")
            if not self.killed and calls.count("wait") == 1:
                raise subprocess.TimeoutExpired(
                    cmd="ppma", timeout=timeout if timeout is not None else 5.0
                )
            return 0

        def kill(self) -> None:
            calls.append("kill")
            self.killed = True

    child = Stubborn()
    _stop_child(child)  # type: ignore[arg-type]
    assert calls[:3] == ["term", "wait", "kill"]
    assert calls[-1] == "wait"

    calls.clear()

    class Gone:
        def poll(self) -> int:
            return 0

        def wait(self, timeout: int | None = None) -> int:
            calls.append("wait")
            return 0

    _stop_child(Gone())  # type: ignore[arg-type]
    assert calls == ["wait"]


def test_stub_gateway_serves_only_its_one_model_list() -> None:
    from urllib.parse import urlsplit

    with stub_gateway() as origin:
        port = urlsplit(origin).port
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        connection.request("GET", "/v1/models")
        response = connection.getresponse()
        assert response.status == 200
        assert json.loads(response.read()) == {"data": [{"id": "ppma-journey"}]}
        connection.close()
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        connection.request("GET", "/v1/chat/completions")
        response = connection.getresponse()
        response.read()
        assert response.status == 404
        connection.close()
