"""Run the conformance suite against a ``ppma serve`` it starts (make conformance-fake/-default).

Binds a free 127.0.0.1 port, launches the fake backend as a subprocess in its own process group
with stdout/stderr captured, waits until ``GET /v0/spaces/ready-probe/dispatches`` returns
200, runs ``pytest --pyargs ppma_conformance.suite`` against it, then always terminates the server
(SIGTERM, then SIGKILL after a grace period). Exits with pytest's status; on failure it prints the
last 100 lines of the server log. Standard library only.

``--auth strict`` (ADR-0030) starts the backend with ``--auth strict``, a fresh owner token in
``PPMA_OWNER_TOKEN`` and a rotation grace of ``ROTATION_GRACE`` seconds instead of five minutes,
and runs the suite with ``PPMA_CONFORMANCE_AUTH=strict`` and that token, so the suite mints its
own app tokens and can watch a rotated one turn 401 (#1503). ``--profile default`` runs the real
path on a fresh temporary ``--data-dir`` (removed afterwards); ``fake`` is the in-memory mock.
``make conformance-fake`` and ``make conformance-default`` run both auth modes on their profile.
"""

from __future__ import annotations

import argparse
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import suppress
from pathlib import Path
from typing import BinaryIO

READY_PATH = "/v0/spaces/ready-probe/dispatches"
"""Readiness probe: any auth-protected GET; ``list_dispatches`` needs no prior state."""

READY_TIMEOUT = 20.0
"""Seconds to wait for the backend to answer the readiness probe before giving up."""

GRACE = 5.0
"""Seconds between SIGTERM and SIGKILL when tearing the server down."""

ROTATION_GRACE = "2"
"""Seconds a rotated app token stays valid in strict mode, so the suite can watch it end (#1503).

The backend reads it from ``PPMA_ROTATION_GRACE_SECONDS``, the suite from
``PPMA_CONFORMANCE_ROTATION_GRACE``; the contract's default is five minutes."""


def _free_port() -> int:
    """Bind to an ephemeral port and return it, closing the socket so the server can reuse it."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_server(
    port: int, log: BinaryIO, env: dict[str, str], auth: str, profile: str, data_dir: Path | None
) -> subprocess.Popen[bytes]:
    """Start ``ppma serve`` in its own process group, output captured to ``log``."""
    extra = ["--data-dir", str(data_dir)] if data_dir is not None else []
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "ppma.cli",
            "serve",
            "--profile",
            profile,
            "--agent",
            "fake",
            *extra,
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--auth",
            auth,
        ],
        start_new_session=True,
        stdout=log,
        stderr=subprocess.STDOUT,
        env=env,
    )


def _probe_status(base_url: str, token: str) -> int | None:
    """Return the readiness probe's status code, or ``None`` if the server is not up yet."""
    request = urllib.request.Request(
        f"{base_url}{READY_PATH}",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=1.0) as response:
            return int(response.status)
    except (urllib.error.URLError, OSError):
        return None


def _wait_ready(base_url: str, token: str, proc: subprocess.Popen[bytes]) -> bool:
    """Poll the readiness probe until it answers 200, the server dies, or the timeout elapses."""
    deadline = time.monotonic() + READY_TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        if _probe_status(base_url, token) == 200:
            return True
        time.sleep(0.1)
    return False


def _signal_group(proc: subprocess.Popen[bytes], sig: int) -> None:
    with suppress(ProcessLookupError):
        os.killpg(proc.pid, sig)


def _terminate(proc: subprocess.Popen[bytes]) -> None:
    """Stop the server: SIGTERM to its process group, escalating to SIGKILL after ``GRACE``."""
    if proc.poll() is not None:
        return
    _signal_group(proc, signal.SIGTERM)
    try:
        proc.wait(timeout=GRACE)
    except subprocess.TimeoutExpired:
        _signal_group(proc, signal.SIGKILL)
        proc.wait()


def _read(path: Path) -> str:
    """Return the full contents of ``path`` (empty if unreadable)."""
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


def _tail(path: Path, lines: int = 100) -> str:
    """Return the last ``lines`` lines of ``path``."""
    return "\n".join(_read(path).splitlines()[-lines:])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--auth", choices=["dev", "strict"], default="dev")
    parser.add_argument("--profile", choices=["fake", "default"], default="fake")
    args = parser.parse_args(argv)
    auth, profile = args.auth, args.profile
    data_dir = (
        Path(tempfile.mkdtemp(prefix="ppma-conformance-data-")) if profile == "default" else None
    )
    owner = secrets.token_urlsafe(32)
    token = owner if auth == "strict" else os.environ.get("PPMA_TOKEN", "conformance")
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"

    fd, tmp_name = tempfile.mkstemp(prefix="ppma-conformance-", suffix=".log")
    os.close(fd)
    log_path = Path(tmp_name)

    server_env = os.environ.copy()
    server_env["PYTHONUNBUFFERED"] = "1"
    if auth == "strict":
        server_env["PPMA_OWNER_TOKEN"] = owner
        server_env["PPMA_ROTATION_GRACE_SECONDS"] = ROTATION_GRACE

    code = 1
    try:
        with open(log_path, "wb") as log:
            proc = _start_server(port, log, server_env, auth, profile, data_dir)
            try:
                if not _wait_ready(base_url, token, proc):
                    print(
                        f"{profile} backend did not answer the readiness probe "
                        f"within {READY_TIMEOUT:.0f}s; server log follows",
                        file=sys.stderr,
                    )
                    print(_read(log_path), file=sys.stderr)
                    return 1

                env = os.environ.copy()
                env["PPMA_BASE_URL"] = base_url
                env.setdefault("PPMA_TOKEN", token)
                env["PPMA_CONFORMANCE_AUTH"] = auth
                if auth == "strict":
                    env["PPMA_OWNER_TOKEN"] = owner
                    env["PPMA_CONFORMANCE_ROTATION_GRACE"] = ROTATION_GRACE
                code = subprocess.call(
                    [sys.executable, "-m", "pytest", "--pyargs", "ppma_conformance.suite", "-q"],
                    env=env,
                )
                if code != 0:
                    print("conformance suite failed; server log tail follows", file=sys.stderr)
                    print(_tail(log_path), file=sys.stderr)
            finally:
                _terminate(proc)
    finally:
        log_path.unlink(missing_ok=True)
        if data_dir is not None:
            shutil.rmtree(data_dir, ignore_errors=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
