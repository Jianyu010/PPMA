"""Offline Calendar acceptance across separate PPMA and Bridge processes, over HTTP only."""

import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx

from ppma_conformance.fake_calendar import FakeCalendar
from ppma_conformance.fake_gmail import FakeGmail
from scripts.conformance_linking import free_port, ready, stop


def run(directory: Path) -> int:
    """Only temporary accounts/data, random loopback ports and a scripted fake agent."""
    repo = Path(__file__).resolve().parents[1]
    owner, bridge_key = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    bridge_port, backend_port = free_port(), free_port()
    bridge_url, backend_url = f"http://127.0.0.1:{bridge_port}", f"http://127.0.0.1:{backend_port}"
    upstream = FakeCalendar()
    upstream_url = upstream.start()
    gmail = FakeGmail()
    gmail_url = gmail.start()
    upstream_control = upstream_url.removesuffix("/calendar/v3")
    env = {**os.environ, "PYTHONUTF8": "1", "PPMA_NATIVE_DIR": str(directory / "native")}
    env.pop("PPMA_BRIDGE_URL", None)
    env.pop("PPMA_BRIDGE_TOKEN", None)
    env.pop("PPMA_OWNER_TOKEN", None)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    bridge: subprocess.Popen[bytes] | None = None
    backend: subprocess.Popen[bytes] | None = None

    with (
        (directory / "bridge.log").open("ab") as bridge_log,
        (directory / "backend.log").open("ab") as backend_log,
    ):

        def start_bridge() -> None:
            nonlocal bridge
            if bridge is not None:
                stop(bridge)
            bridge = subprocess.Popen(
                [
                    sys.executable,
                    str(repo / "bridge/tests/serve_fake_calendar.py"),
                    "--data-dir",
                    str(directory / "bridge"),
                    "--port",
                    str(bridge_port),
                    "--upstream",
                    upstream_url,
                    "--gmail-upstream",
                    gmail_url,
                ],
                cwd=repo,
                env={**env, "PPMA_BRIDGE_TOKEN": bridge_key},
                stdout=bridge_log,
                stderr=bridge_log,
                creationflags=flags,
            )
            # The bridge readiness path is its own authenticated API.
            with httpx.Client(trust_env=False, timeout=1) as http:
                import time

                deadline = time.monotonic() + 20
                while time.monotonic() < deadline and bridge.poll() is None:
                    try:
                        response = http.get(
                            bridge_url + "/health",
                            headers={"Authorization": f"Bearer {bridge_key}"},
                        )
                        if response.status_code == 200:
                            return
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.05)
            raise RuntimeError("isolated Bridge fixture did not start")

        try:
            start_bridge()
            upstream.restart_bridge = start_bridge
            backend = subprocess.Popen(
                [
                    sys.executable,
                    str(repo / "tests/bridge_backend.py"),
                    "--data-dir",
                    str(directory / "ppma"),
                    "--port",
                    str(backend_port),
                ],
                cwd=repo,
                env={
                    **env,
                    "PPMA_OWNER_TOKEN": owner,
                    "PPMA_BRIDGE_URL": bridge_url,
                    "PPMA_BRIDGE_TOKEN": bridge_key,
                },
                stdout=backend_log,
                stderr=backend_log,
                creationflags=flags,
            )
            if not ready(backend_url, owner, backend):
                raise RuntimeError("isolated PPMA fixture did not start")
            test_env = {
                **env,
                "PPMA_OWNER_TOKEN": owner,
                "PPMA_BASE_URL": backend_url,
                "PPMA_CONFORMANCE_AUTH": "strict",
                "PPMA_CONFORMANCE_CALENDAR": "1",
                "PPMA_TEST_BRIDGE_URL": bridge_url,
                "PPMA_TEST_BRIDGE_KEY": bridge_key,
                "PPMA_TEST_UPSTREAM_URL": upstream_control,
                "PPMA_CONFORMANCE_GMAIL": "1",
                "PPMA_TEST_GMAIL_UPSTREAM_URL": gmail_url.removesuffix("/gmail/v1"),
            }
            return subprocess.call(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "--pyargs",
                    "ppma_conformance.suite.test_calendar_connector",
                    "ppma_conformance.suite.test_gmail_connector",
                    "-q",
                    "--tb=short",
                ],
                cwd=repo,
                env=test_env,
            )
        except Exception as exc:
            print(f"Calendar conformance runner failed ({type(exc).__name__}).", file=sys.stderr)
            return 1
        finally:
            if backend is not None:
                stop(backend)
            if bridge is not None:
                stop(bridge)
            upstream.close()
            gmail.close()


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="ppma-calendar-conformance-") as temporary:
        directory = Path(temporary).resolve()
        result = run(directory)
        if result:
            for name in ("bridge.log", "backend.log"):
                print(
                    (directory / name).read_text(encoding="utf-8", errors="replace")[-10000:],
                    file=sys.stderr,
                )
        return result


if __name__ == "__main__":
    raise SystemExit(main())
