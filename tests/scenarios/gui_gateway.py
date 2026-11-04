"""The scenario-owned gateway double for the configure→Test GUI journey (#2046).

Spawned by :func:`tests.scenarios.gui_browser.isolated_proxy_server` as the session's server
process. It fronts a real ``ppma serve --profile fake --agent fake`` child with two additions
the fake row deliberately does not mount (the Settings port exists only for
``--agent configured``, and the sanitized environment has no OS keychain):

* ``/_local/engines*`` and ``/_local/routing*`` are answered by a deterministic in-memory
  settings double. Saving stores no credential (an API key is refused, not written anywhere),
  and a test/probe performs one bounded HTTP ``GET {base_url}/models`` — loopback hosts only,
  so this double can never become an egress path.
* every other request is forwarded verbatim to the child, byte-for-byte after the header
  block, so streamed answers (the feed's SSE frames) pass through unbuffered.

The OpenAI-compatible stub the case configures lives in the worker process
(:func:`stub_gateway`); the double's test reaches it over loopback, the same shape a real
engine manager uses against a real endpoint. What is doubled here is the settings surface,
not the Core: the ledger, feed, requests and saved-state routes all remain the child's own.
"""

from __future__ import annotations

import argparse
import json
import os
import selectors
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_ENGINE_KINDS = {"openai", "claude-code", "codex", "opencode", "jiuwenswarm-a2a"}
_PURPOSES = ("intake", "extract", "judging", "deciding", "chat", "vision")
_MODELS_TIMEOUT = 10.0


class GatewayError(ValueError):
    """A malformed engine change the double refuses, like the real settings port would."""


class SettingsConflict(GatewayError):
    """A stale ``expected_revision``: the GUI re-reads the slot and retries, as the product does."""


def _loopback_only(base_url: str) -> str:
    """Validate a test target URL the way the product validates a draft: loopback only."""
    parsed = urlsplit(base_url.strip().rstrip("/"))
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.hostname not in _LOOPBACK_HOSTS
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise GatewayError("the fake settings port only tests loopback HTTP(S) base URLs")
    return f"{parsed.scheme}://{parsed.netloc}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The product's probe refuses redirects: a 3xx is a failing test, not a next hop."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


# One process-wide opener: never follow a redirect, so a loopback 3xx cannot turn the
# double into an egress path to an arbitrary host.
_OPENER = urllib.request.build_opener(_NoRedirect)


def _models_contain(base_url: str, model: str) -> tuple[bool, str | None]:
    """One bounded GET of the OpenAI-compatible models list, the product's own probe shape."""
    try:
        with _OPENER.open(
            urllib.request.Request(f"{base_url}/models", headers={"Accept": "application/json"}),
            timeout=_MODELS_TIMEOUT,
        ) as response:
            payload = json.loads(response.read(1024 * 1024))
    except Exception as exc:  # Any refusal is a failing test, never a crash of the double.
        return False, f"the gateway did not answer the models read: {exc}"
    data = payload.get("data") if isinstance(payload, dict) else None
    ids = [row.get("id") for row in data if isinstance(row, dict)] if isinstance(data, list) else []
    if model in ids:
        return True, None
    return False, f"the gateway's model list does not name {model!r}"


class _Settings:
    """The in-memory engine settings the double serves, fixed to the two HyperAgent slots."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._revision = 0
        self._slots: dict[str, dict[str, Any]] = {
            "main": {"kind": None, "base_url": None, "model": None, "status": "not_configured"},
            "system1": {"kind": None, "base_url": None, "model": None, "status": "not_configured"},
        }

    def _view(self, slot: str, *, status: str | None = None) -> dict[str, Any]:
        saved = self._slots[slot]
        return {
            "slot": slot,
            "kind": saved["kind"],
            "base_url": saved["base_url"],
            "model": saved["model"],
            "tier": None,
            "prices": None,
            "allow_insecure_http": False,
            "has_api_key": False,
            "session": None,
            "a2a_attested": False,
            "status": status if status is not None else saved["status"],
            "detail": None,
            "trust": "cloud",
            "cleared": [],
            "trust_source": "default",
            "trust_kept_from": None,
            "remembered": {},
            "settings_revision": self._revision,
            "profile_id": None,
            "profile_name": None,
            "profile_revision": None,
            "profile_outdated": False,
        }

    def views(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._view("main"), self._view("system1")]

    def _validated(self, change: dict[str, Any]) -> dict[str, Any]:
        """Refuse what the real port refuses: credentials and non-loopback test targets."""
        kind = change.get("kind")
        if kind is not None and kind not in _ENGINE_KINDS:
            raise GatewayError(f"unsupported engine kind {kind!r}")
        base_url = change.get("base_url")
        model = change.get("model")
        if kind == "openai":
            if not isinstance(base_url, str) or not base_url.strip():
                raise GatewayError("an API engine needs a base URL")
            base_url = _loopback_only(base_url) + "/v1"
            if not isinstance(model, str) or not model.strip():
                raise GatewayError("an API engine needs a model")
        elif kind is not None:
            base_url = None
            model = None
        if change.get("api_key"):
            raise GatewayError("the fake settings port stores no credentials")
        return {"kind": kind, "base_url": base_url, "model": model}

    def update(self, slot: str, change: dict[str, Any]) -> dict[str, Any]:
        expected = change.get("expected_revision")
        with self._lock:
            if expected is not None and expected != self._revision:
                raise SettingsConflict("the saved settings changed since this form was read")
            saved = self._validated(change)
            self._revision += 1
            saved["status"] = "untested" if saved["kind"] is not None else "not_configured"
            self._slots[slot] = saved
            return self._view(slot)

    def test(self, slot: str) -> dict[str, Any]:
        # Copy the slot under the lock, probe with it released (the GET can take the whole
        # timeout; readers must not queue behind the network), then store under the lock,
        # keeping what a concurrent save may have written (#2302 F12).
        with self._lock:
            saved = dict(self._slots[slot])
            revision = self._revision
        if saved["kind"] is None:
            with self._lock:
                return self._view(slot)
        status, detail = self._probe(saved)
        with self._lock:
            if self._revision == revision:
                self._slots[slot]["status"] = status
            view = self._view(slot, status=status)
            view["detail"] = detail
            return view

    def probe(self, slot: str, change: dict[str, Any]) -> dict[str, Any]:
        if change.get("kind") is None:
            raise GatewayError("select a model to test")
        with self._lock:
            draft = self._validated(change)
        status, detail = self._probe(draft)
        with self._lock:
            view = self._view(slot, status=status)
            view.update(
                {
                    "kind": draft["kind"],
                    "base_url": draft["base_url"],
                    "model": draft["model"],
                }
            )
            view["detail"] = detail
            return view

    @staticmethod
    def _probe(saved: dict[str, Any]) -> tuple[str, str | None]:
        if saved["kind"] != "openai":
            return "failing", "the fake row only tests the API backend against the stub gateway"
        valid, detail = _models_contain(saved["base_url"], saved["model"])
        return ("works", None) if valid else ("failing", detail)

    def discover_models(self, kind: str) -> dict[str, Any]:
        with self._lock:
            saved = dict(self._slots["main"])
        if kind != "openai" or not saved.get("base_url"):
            return {"models": []}
        try:
            with _OPENER.open(f"{saved['base_url']}/models", timeout=_MODELS_TIMEOUT) as response:
                payload = json.loads(response.read(1024 * 1024))
        except Exception:
            return {"models": []}
        data = payload.get("data") if isinstance(payload, dict) else None
        rows = data if isinstance(data, list) else []
        ids = [row["id"] for row in rows if isinstance(row, dict) and row.get("id")]
        return {"models": ids}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ppma-gui-gateway/1"

    # Injected by the server factory.
    _settings: _Settings
    _inner_port: int

    def log_message(self, *_args: Any) -> None:
        return None  # A test double never writes access logs into the artifact directory's owner.

    # ------------------------------------------------------------- the doubled settings surface
    def _json(self, status: int, body: Any) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _engines(self, method: str, path: str, body: dict[str, Any]) -> bool:
        settings = self._settings
        if method == "GET" and path == "/_local/engines":
            self._json(200, settings.views())
        elif method == "GET" and path == "/_local/engines/health":
            # A poll reports what the last test established; it never re-dials the gateway.
            self._json(200, settings.views())
        elif method == "GET" and path == "/_local/engines/purposes":
            self._json(
                200,
                [
                    {
                        "purpose": purpose,
                        "slot": "main",
                        "effort": None,
                        "thinking": None,
                        "asks": 0,
                        "calls": 0,
                        "mean_latency_ms": None,
                        "cost_usd": None,
                    }
                    for purpose in _PURPOSES
                ],
            )
        elif method == "GET" and path == "/_local/engines/dispatch":
            self._json(200, [])
        elif method == "GET" and path.startswith("/_local/engines/models"):
            query = urlsplit(self.path).query
            kind = query.split("=", 1)[-1] if "=" in query else ""
            self._json(200, settings.discover_models(kind))
        elif method == "PUT" and path in ("/_local/engines/main", "/_local/engines/system1"):
            slot = path.rsplit("/", 1)[-1]
            try:
                self._json(200, settings.update(slot, body))
            except SettingsConflict as exc:
                self._json(409, {"detail": str(exc)})
            except GatewayError as exc:
                self._json(422, {"detail": str(exc)})
        elif method == "POST" and path in (
            "/_local/engines/main/test",
            "/_local/engines/system1/test",
        ):
            slot = path.split("/")[3]
            self._json(200, settings.test(slot))
        elif method == "POST" and path in (
            "/_local/engines/main/probe",
            "/_local/engines/system1/probe",
        ):
            slot = path.split("/")[3]
            try:
                self._json(200, settings.probe(slot, body))
            except GatewayError as exc:
                self._json(422, {"detail": str(exc)})
        else:
            self._json(404, {"detail": "the fake settings port does not serve this route"})
        return True

    def _routing(self, method: str, path: str, _body: dict[str, Any]) -> bool:
        # The body is consumed by the dispatcher before this runs: an unread body would
        # desync the HTTP/1.1 connection even though no routing route writes yet (#2302 F10).
        settings = self._settings
        api_ready = settings.views()[0]["kind"] is not None
        if method == "GET" and path == "/_local/routing":
            self._json(
                200,
                {
                    "settings": {
                        "enabled": False,
                        "policy_version": "local-first-switch-v4",
                        "interactive_deadline_seconds": 120.0,
                        "local_background_deadline_seconds": None,
                        "max_target_switches": 1,
                        "shadow": {
                            "enabled": False,
                            "warmup_sample_rate": 1.0,
                            "steady_sample_rate": 0.1,
                        },
                    },
                    "local": {
                        "deployment_mode": "none",
                        "provider": "ollama",
                        "base_url": None,
                        "model": None,
                        "tier": None,
                        "status": "not_installed",
                        "detail": None,
                        "trust": "local",
                        "cleared": [],
                        "catalog_selection": None,
                        "installed_model": None,
                        "context_tokens": None,
                        "context_room_tokens": None,
                        "request_context_tokens": None,
                        "media": None,
                        "runtime_version": None,
                        "removable": False,
                        "reclaimable_bytes": None,
                    },
                    "api_ready": api_ready,
                    "shared_engine": False,
                    "migration_required": False,
                    "legacy_policy_version": None,
                },
            )
        elif method == "GET" and path == "/_local/routing/diagnostics":
            self._json(
                200,
                {
                    "asks": 0,
                    "first_api": 0,
                    "first_local": 0,
                    "answered_api": 0,
                    "answered_local": 0,
                    "switched": 0,
                    "not_asked": 0,
                    "failed": 0,
                    "reasons": {},
                    "last_reason": None,
                    "last_at": None,
                    "last_latency_ms": None,
                },
            )
        elif method == "GET" and path == "/_local/routing/local/candidates":
            self._json(
                200,
                {
                    "snapshot": {
                        "snapshot_id": "ppma-gui-journey",
                        "platform": "linux",
                        "machine": "x86_64",
                        "cpu_count": 4,
                        "memory_bytes": 17179869184,
                        "free_disk_bytes": 107374182400,
                        "accelerator": "unknown",
                        "memory_pressure": "unknown",
                    },
                    "catalog_revision": "gui-journey-v1",
                    "candidates": [],
                    "api_only": True,
                    "note": "The scenario gateway offers no installs; the API row is the journey.",
                },
            )
        elif method == "GET" and path == "/_local/routing/local/install":
            self._json(200, [])
        else:
            self._json(404, {"detail": "the fake settings port does not serve this route"})
        return True

    # ------------------------------------------------------------------ forwarding to the child
    def _body(self) -> dict[str, Any]:
        # A bodyless POST/PUT arrives as Content-Length: 0 (fetch sends an empty body for a
        # null payload), which is no payload at all, not a malformed one: the test route is
        # exactly such a POST (#2302 F2).
        length = self.headers.get("Content-Length")
        if length is None or int(length) == 0:
            return {}
        raw = self.rfile.read(int(length))
        try:
            parsed: Any = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            raise GatewayError("request body is not JSON") from None
        if not isinstance(parsed, dict):
            raise GatewayError("request body must be a JSON object")
        return parsed

    def _forward(self, method: str, path: str, body: bytes) -> None:
        """Pipe this connection to the child: header block first, then raw bytes both ways.

        The request body is already fully read (GUI bodies are small JSON), so the pipe starts
        with the child's answer and stays open for the connection's keep-alive life; streamed
        answers (feed SSE) flow as they arrive.
        """
        try:
            inner = socket.create_connection(("127.0.0.1", self._inner_port), timeout=30)
        except OSError as exc:
            self._json(503, {"detail": f"the fake PPMA child did not answer: {exc}"})
            return
        request = f"{method} {path} HTTP/1.1\r\n".encode("ascii")
        for header, value in self.headers.items():
            if header.lower() in {"connection", "keep-alive", "content-length"}:
                continue
            if header.lower() == "host":
                value = f"127.0.0.1:{self._inner_port}"
            request += f"{header}: {value}\r\n".encode("latin-1")
        request += f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
        try:
            inner.sendall(request + body)
            # The child's answer header block, up to and including the blank line.
            head = b""
            while b"\r\n\r\n" not in head and len(head) <= 65536:
                chunk = inner.recv(4096)
                if not chunk:
                    raise ConnectionError("the child closed before answering")
                head += chunk
            block, _, rest = head.partition(b"\r\n\r\n")
            lines = block.split(b"\r\n")
            status = int(lines[0].split(b" ", 2)[1])
            self.send_response(status)
            for line in lines[1:]:
                bheader, _, braw_value = line.partition(b": ")
                if bheader.lower() in {b"connection", b"keep-alive"}:
                    continue
                self.send_header(bheader.decode("latin-1"), braw_value.decode("latin-1"))
            self.send_header("Connection", "close")
            self.end_headers()
            # Announcing the header is not enough: the server side only closes the client
            # socket when the handler's own flag says so (a close-delimited body ends only
            # when this socket closes, #2302 F20).
            self.close_connection = True
            self.wfile.write(rest)
            self.wfile.flush()
            selector = selectors.DefaultSelector()
            try:
                with suppress(OSError):
                    selector.register(inner, selectors.EVENT_READ)
                with suppress(OSError):
                    selector.register(self.connection, selectors.EVENT_READ)
                inner_open, client_open = True, True
                while inner_open or client_open:
                    for selected, _mask in selector.select(timeout=60):
                        if selected.fileobj is inner:
                            data = inner.recv(65536)
                            if data:
                                self.wfile.write(data)
                                self.wfile.flush()
                            else:
                                # Upstream EOF ends a close-delimited body: stop the loop so the
                                # handler closes the client too, or both sides wait on each
                                # other until the client's own timeout (#2302 F20).
                                inner_open = False
                                client_open = False
                                with suppress(OSError):
                                    selector.unregister(inner)
                                break
                        else:
                            data = self.connection.recv(65536)
                            if data:
                                inner.sendall(data)
                            else:
                                # The client went away (a reload closes the feed's
                                # EventSource): take the child's stream down with it, or
                                # every reload leaks this thread and an upstream fd (#2302 F16).
                                client_open = False
                                inner_open = False
                                with suppress(OSError):
                                    selector.unregister(self.connection)
                                with suppress(OSError):
                                    selector.unregister(inner)
                                with suppress(OSError):
                                    inner.shutdown(socket.SHUT_RDWR)
                                inner.close()
            finally:
                selector.close()
            return
        except (OSError, ConnectionError, ValueError):
            return
        finally:
            inner.close()

    def _dispatch(self, method: str) -> None:
        path = urlsplit(self.path).path
        try:
            if path.startswith("/_local/engines"):
                # Consume any body before answering: an unread body desyncs the HTTP/1.1
                # connection, whatever the fake route decides to do with it (#2302 F10).
                self._engines(method, path, self._body())
                return
            if path.startswith("/_local/routing"):
                self._routing(method, path, self._body())
                return
            length = self.headers.get("Content-Length")
            body = self.rfile.read(int(length)) if length is not None else b""
            self._forward(method, self.path, body)
        except GatewayError as exc:
            self._json(422, {"detail": str(exc)})
        except (BrokenPipeError, ConnectionResetError):
            return

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _stop_child(process: subprocess.Popen[bytes]) -> None:
    """Stop the fake PPMA child by PID: it lives in this process's group, so its PID is
    not a process-group ID and signalling it as one would be swallowed (#2302 F8)."""
    if process.poll() is None:
        with suppress(OSError):
            process.terminate()
    try:
        process.wait(timeout=5)
        return
    except subprocess.TimeoutExpired:
        with suppress(OSError):
            process.kill()
    with suppress(subprocess.TimeoutExpired):
        process.wait(timeout=5)


@contextmanager
def stub_gateway() -> Iterator[str]:
    """The controlled OpenAI-compatible gateway the journey configures the engine against.

    Serves ``GET /v1/models`` with one fixed model id; every other path is a 404. Loopback
    only, in the worker process: the backend reaches it, the browser guard never sees it.
    """

    class _Stub(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            return None

        def do_GET(self) -> None:
            if urlsplit(self.path).path == "/v1/models":
                data = json.dumps({"data": [{"id": "ppma-journey"}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

    server = _Server(("127.0.0.1", 0), _Stub)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1})
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def main(argv: list[str] | None = None) -> int:
    """Bind the outer port, boot the fake PPMA child, forward everything else to it."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--inner-port", type=int, required=True)
    args = parser.parse_args(argv)

    settings = _Settings()
    handler = type(
        "GatewayHandler", (_Handler,), {"_settings": settings, "_inner_port": args.inner_port}
    )
    server = _Server(("127.0.0.1", args.port), handler)

    root = Path(os.environ.get("PPMA_GUI_GATEWAY_ROOT", "."))
    allowed = {
        "PATH",
        "PYTHONPATH",
        "VIRTUAL_ENV",
        "LD_LIBRARY_PATH",
        "LANG",
        "LC_ALL",
        "SYSTEMROOT",
        "WINDIR",
        "TMPDIR",
    }
    env = {key: value for key, value in os.environ.items() if key in allowed}
    env.update(
        HOME=str(root),
        XDG_CONFIG_HOME=str(root / "config"),
        XDG_DATA_HOME=str(root / "data"),
        XDG_CACHE_HOME=str(root / "cache"),
        PYTHONDONTWRITEBYTECODE="1",
    )
    command = [
        sys.executable,
        "-m",
        "ppma.cli",
        "serve",
        "--profile",
        "fake",
        "--agent",
        "fake",
        "--auth",
        "dev",
        "--host",
        "127.0.0.1",
        "--port",
        str(args.inner_port),
    ]
    script = root / "fake-script.json"
    if script.is_file():
        command += ["--fake-script", str(script)]
    # The child stays in this process's group: the launcher tears the session down with a
    # group kill, and a child in its own session would outlive the SIGTERM that never runs
    # this process's finally block (#2302 F4). The finally below remains the non-POSIX path.
    child = subprocess.Popen(
        command,
        env=env,
        cwd=str(root),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        # Refuse to serve until the child owns the inner listener: the forwarder would
        # otherwise hand every request — the dev bearer included — to any local process that
        # grabbed the port between the probe and the child's bind (#2302 F6).
        from tests.scenarios.gui_browser import _listener_owned_by_child

        deadline = time.monotonic() + 20.0
        while True:
            if child.poll() is not None:
                raise SystemExit("the fake PPMA child exited before binding its port")
            owned = _listener_owned_by_child(child.pid, args.inner_port)
            if owned is True:
                break
            if owned is None:
                raise SystemExit("cannot verify the inner listener owner: Linux /proc unavailable")
            if time.monotonic() >= deadline:
                raise SystemExit("the fake PPMA child did not bind its port in time")
            time.sleep(0.1)
        server.serve_forever(poll_interval=0.1)
    finally:
        server.server_close()
        _stop_child(child)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
