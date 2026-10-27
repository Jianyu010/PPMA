"""Run HTTP-only linking conformance against an isolated strict PPMA and a native SDK App."""

import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from typing import BinaryIO

import httpx

BIND_ATTEMPTS = 3
"""Ports are reserved and released again, so a port lost to another process is retried."""

ROOT = Path(__file__).resolve().parent.parent
"""The checkout: ``tests.native_app`` runs from here."""

NATIVE_READY_PATH = "/ready"
"""The native test App's probe (``tests.native_app``): answers once the App has bound its port."""


def free_port() -> int:
    """Reserve an ephemeral loopback port for one of this runner's servers."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def reap(child: subprocess.Popen[bytes]) -> None:
    """Wait out a stopped child; one that outlives the grace is killed outright."""
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        child.kill()
        with suppress(subprocess.TimeoutExpired):
            # The wait after the kill is guarded too: a process stuck in uninterruptible I/O can
            # outlive SIGKILL, and ``stop`` must never raise out of the runner's ``finally``.
            child.wait(timeout=5)


def stop(child: subprocess.Popen[bytes]) -> None:
    """Stop only a direct child created by this runner (Windows and POSIX)."""
    if child.poll() is None:
        if os.name == "nt":
            # Windows' venv Python redirector has a child interpreter. Terminating only
            # the redirector leaves that server holding SQLite; this is our live child
            # handle, so /T is limited to the process tree this runner created.
            subprocess.run(
                ["taskkill", "/PID", str(child.pid), "/T", "/F"],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            child.terminate()
        # Both branches reap here: a stop that raises would replace the runner's return code
        # from ``run``'s finally and abandon the children it had left to stop.
        reap(child)


def ready(url: str, owner: str, child: subprocess.Popen[bytes]) -> bool:
    """Wait for the owner API before starting the black-box tests."""
    with httpx.Client(trust_env=False, timeout=1) as client:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and child.poll() is None:
            try:
                result = client.get(
                    url + "/_local/apps",
                    headers={
                        "Authorization": f"Bearer {owner}",
                    },
                )
                if result.status_code == 200:
                    return True
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
    return False


def own_answer(response: httpx.Response, nonce: str) -> bool:
    """Whether ``response`` is from the App started with ``nonce``, not one on a raced port."""
    try:
        body = response.json()
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("nonce") == nonce


def serving(address: str, child: subprocess.Popen[bytes], nonce: str) -> bool | None:
    """Wait for a direct child to be ready on ``address``.

    True when ready; False when it never answered (it exited, or lost its port to a race);
    None when it answered but never became ready (its pairing did not advertise), which a fresh
    port cannot fix. Only answers that echo ``nonce`` count: another process that took the port
    first is a race like any other.
    """
    answered = False
    with httpx.Client(trust_env=False, timeout=1) as client:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and child.poll() is None:
            try:
                response = client.get(address + NATIVE_READY_PATH)
                if own_answer(response, nonce):
                    if response.status_code == 200:
                        return True
                    answered = True
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
    return None if answered else False


def start_native_app(
    env: dict[str, str], root: Path, log: BinaryIO, flags: int, app_id: str = "health"
) -> tuple[subprocess.Popen[bytes], str] | None:
    """Start the native test App on a port it really bound, retrying one lost to a race.

    ``free_port()`` releases the port as soon as it closes the socket, so another process can
    take it before the App binds; the App then exits instead of serving. Retry on a fresh port
    rather than letting the tests wait out a stream-loss timeout against nobody. Returns ``None``
    when the App cannot serve, with the reason in ``log`` so the runner reports it like any other
    failed start instead of a traceback that hides the App's own output. ``app_id`` names the App
    (the scenario runner's link step starts one named for its case's events, #1785).
    """
    for _ in range(BIND_ATTEMPTS):
        port = free_port()
        address = f"http://127.0.0.1:{port}"
        nonce = secrets.token_urlsafe(16)
        app_env = {
            **env,
            "PPMA_LINK_MODE": "bridge",
            "PPMA_SUITE_DATA": str(root / "apps"),
            "NATIVE_APP_ID": app_id,
            "NATIVE_APP_PORT": str(port),
            "NATIVE_APP_NONCE": nonce,
        }
        app_env.pop("PPMA_OWNER_TOKEN", None)
        child = subprocess.Popen(
            [sys.executable, "-m", "tests.native_app"],
            cwd=ROOT,
            env=app_env,
            stdout=log,
            stderr=log,
            creationflags=flags,
        )
        result = serving(address, child, nonce)
        if result:
            return child, address
        stop(child)
        if result is None:
            log.write(b"The native test App served but its pairing never advertised.\n")
            return None
    log.write(b"The native test App did not serve on any free port; see its output above.\n")
    return None


def run(root: Path, log: BinaryIO) -> int:
    """Launch only fake agents and disposable App stores; never use user's Demo config."""
    owner = secrets.token_urlsafe(32)
    discovery = root / "native"
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "PPMA_OWNER_TOKEN": owner,
        "PPMA_NATIVE_DIR": str(discovery),
        "PPMA_CONFORMANCE_NATIVE_DIR": str(discovery),
        "PPMA_CONFORMANCE_LINKING": "1",
        "PPMA_CONFORMANCE_AUTH": "strict",
    }
    # Do not let a previous invocation select an unrelated App or credential.
    env.pop("PPMA_CONFORMANCE_NATIVE_APP_URL", None)
    env.pop("PPMA_BRIDGE_URL", None)
    env.pop("PPMA_BRIDGE_TOKEN", None)
    children: list[subprocess.Popen[bytes]] = []
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        backend = None
        # The backend takes a reserved-then-released port like the native App, so it is started
        # the same way: a port another process takes makes it exit instead of serving.
        for _ in range(BIND_ATTEMPTS):
            base = f"http://127.0.0.1:{free_port()}"
            env["PPMA_BASE_URL"] = base
            backend = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "ppma.cli",
                    "serve",
                    "--agent",
                    "fake",
                    "--auth",
                    "strict",
                    "--data-dir",
                    str(root / "ppma"),
                    "--port",
                    base.rsplit(":", 1)[1],
                ],
                env=env,
                stdout=log,
                stderr=log,
                creationflags=flags,
            )
            children.append(backend)
            if ready(base, owner, backend):
                break
            stop(backend)
            children.remove(backend)
            backend = None
        if backend is None:
            return 1
        started = start_native_app(env, root, log, flags)
        if started is None:
            return 1
        app, address = started
        children.append(app)
        env["PPMA_CONFORMANCE_NATIVE_APP_URL"] = address
        return subprocess.call(
            [
                sys.executable,
                "-m",
                "pytest",
                "--pyargs",
                "ppma_conformance.suite.test_linking",
                "-q",
                "--tb=short",
            ],
            env=env,
        )
    finally:
        for child in reversed(children):
            stop(child)


def main() -> int:
    """Verify the offline connector and a native SDK App against one isolated PPMA."""
    with tempfile.TemporaryDirectory(prefix="ppma-link-conformance-") as directory:
        root = Path(directory).resolve()
        log_path = root / "servers.log"
        with log_path.open("wb") as log:
            result = run(root, log)
        if result:
            print(log_path.read_text(encoding="utf-8", errors="replace")[-10000:], file=sys.stderr)
        return result


if __name__ == "__main__":
    raise SystemExit(main())
