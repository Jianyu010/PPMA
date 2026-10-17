"""Run HTTP-only linking conformance with isolated strict PPMA and optional real suite App."""

import argparse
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


def run(root: Path, suite: Path | None, log: BinaryIO) -> int:
    """Launch only fake agents and disposable App stores; never use user's Demo config."""
    owner = secrets.token_urlsafe(32)
    discovery = root / "native"
    base = f"http://127.0.0.1:{free_port()}"
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "PPMA_OWNER_TOKEN": owner,
        "PPMA_NATIVE_DIR": str(discovery),
        "PPMA_CONFORMANCE_NATIVE_DIR": str(discovery),
        "PPMA_CONFORMANCE_LINKING": "1",
        "PPMA_CONFORMANCE_AUTH": "strict",
        "PPMA_BASE_URL": base,
    }
    # Do not let a previous invocation select an unrelated App or credential.
    env.pop("PPMA_CONFORMANCE_SUITE_HEALTH_URL", None)
    env.pop("PPMA_BRIDGE_URL", None)
    env.pop("PPMA_BRIDGE_TOKEN", None)
    children: list[subprocess.Popen[bytes]] = []
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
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
        if not ready(base, owner, backend):
            return 1
        if suite is not None:
            python = suite / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            if not python.is_file():
                raise RuntimeError("The suite needs its installed Python environment.")
            port = free_port()
            app_env = {
                **env,
                "PPMA_LINK_MODE": "bridge",
                "PPMA_SUITE_DATA": str(root / "apps"),
                "HEALTH_PORT": str(port),
            }
            app_env.pop("PPMA_OWNER_TOKEN", None)
            children.append(
                subprocess.Popen(
                    [
                        str(python),
                        "-m",
                        "health_app.main",
                    ],
                    cwd=suite,
                    env=app_env,
                    stdout=log,
                    stderr=log,
                    creationflags=flags,
                )
            )
            env["PPMA_CONFORMANCE_SUITE_HEALTH_URL"] = f"http://127.0.0.1:{port}"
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
    """With --suite, verify the real suite health App as well as the offline connector."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="ppma-link-conformance-") as directory:
        root = Path(directory).resolve()
        log_path = root / "servers.log"
        with log_path.open("wb") as log:
            result = run(root, args.suite.resolve() if args.suite else None, log)
        if result:
            print(log_path.read_text(encoding="utf-8", errors="replace")[-10000:], file=sys.stderr)
        return result


if __name__ == "__main__":
    raise SystemExit(main())
