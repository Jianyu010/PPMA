"""Offline native pairing smoke against real PPMA and native App HTTP servers (PPMA#290).

Run from this checkout: uv run python scripts/bridge_smoke.py
The Apps are ``tests.native_app`` processes on the bridge SDK (#1028). Uses temporary app/PPMA
data, random loopback ports, strict auth and a scripted fake agent.
"""

import asyncio
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import uvicorn

from ppma.bootstrap import build
from ppma.hyper_agent.adapters.agents.fake import FakeAgent

ROOT = Path(__file__).resolve().parent.parent
"""The checkout: ``tests.native_app`` runs from here."""


def free_port() -> int:
    """Choose a free loopback port for the smoke's own services."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def wait_for(http: httpx.AsyncClient, path: str, check: Any) -> Any:
    """Wait for an observable state, with a short bounded timeout."""
    async with asyncio.timeout(45):
        while True:
            try:
                response = await http.get(path)
                if response.is_success and check(response.json()):
                    return response.json()
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.1)


async def smoke(root: Path) -> None:
    """Exercise discover, link, app event, PPMA query, outcome, restart and revoke."""
    owner = secrets.token_urlsafe(32)
    os.environ["PPMA_OWNER_TOKEN"] = owner
    os.environ["PPMA_NATIVE_DIR"] = str(root / "native")
    answer = {
        "review": "Offline bridge smoke: query the health app.",
        "commands": [
            {
                "target": "health",
                "type": "health.project_weight",
                "args": {"goal_kg": 75, "by": "2027-01-01"},
                "about": [],
                "confidence": 0.9,
                "reason": "Verify native command delivery.",
            }
        ],
        "dispatch": None,
        "plans": [],
        "unmet": [],
        "silence": None,
    }
    quiet = {**answer, "commands": [], "silence": "smoke complete"}
    agent = FakeAgent({"command.decide": [answer, quiet]})
    app = build(data_dir=root / "ppma", auth="strict", agent_instance=agent)
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    task = asyncio.create_task(server.serve())
    children: dict[str, subprocess.Popen[bytes]] = {}
    ports = {name: free_port() for name in ("health", "diet", "mail")}
    env = {
        **os.environ,
        "PPMA_LINK_MODE": "bridge",
        "PPMA_SUITE_DATA": str(root / "apps"),
        "PYTHONUTF8": "1",
    }
    # App processes never inherit the owner credential.
    env.pop("PPMA_OWNER_TOKEN", None)

    async def ready(name: str, nonce: str) -> bool | None:
        """Whether this App (its own nonce, not a process on a raced port) became ready.

        None when it answered with its nonce but never became ready (its pairing did not
        advertise): a fresh port cannot fix that, as in ``conformance_linking.serving``.
        """
        child = children[name]
        answered = False
        deadline = time.monotonic() + 20
        async with httpx.AsyncClient(trust_env=False, timeout=1) as probe:
            while time.monotonic() < deadline:
                if child.poll() is not None:
                    return False
                try:
                    answer = await probe.get(f"http://127.0.0.1:{ports[name]}/ready")
                    body = answer.json()
                    if body.get("nonce") == nonce:
                        if answer.status_code == 200:
                            return True
                        answered = True
                except (httpx.HTTPError, ValueError, AttributeError):
                    pass
                await asyncio.sleep(0.1)
        return None if answered else False

    async def start(name: str, *, fresh_port: bool) -> None:
        """Start ``name`` and wait until it is ready; a first start retries a port lost to a race.

        A restart keeps its port: the saved pairing points at that address.
        """
        for _ in range(3 if fresh_port else 1):
            nonce = secrets.token_urlsafe(16)
            child_env = {
                **env,
                "NATIVE_APP_ID": name,
                "NATIVE_APP_PORT": str(ports[name]),
                "NATIVE_APP_NONCE": nonce,
            }
            with (root / f"{name}.log").open("ab") as log:
                children[name] = subprocess.Popen(
                    [sys.executable, "-m", "tests.native_app"],
                    cwd=ROOT,
                    env=child_env,
                    stdout=log,
                    stderr=log,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            result = await ready(name, nonce)
            if result:
                return
            stop(name)
            if result is None:
                raise RuntimeError(
                    f"The {name} App served but its pairing never advertised; "
                    f"see {root / f'{name}.log'}"
                )
            if fresh_port:
                ports[name] = free_port()
        raise RuntimeError(f"The {name} App never became ready; see {root / f'{name}.log'}")

    def stop(name: str) -> None:
        process = children.pop(name)
        process.terminate()
        process.wait(timeout=10)

    try:
        async with httpx.AsyncClient(
            base_url=base, headers={"Authorization": f"Bearer {owner}"}, trust_env=False, timeout=10
        ) as http:
            await wait_for(http, "/_local/apps", lambda value: value == [])
            for name in list(ports):
                await start(name, fresh_port=True)
            await wait_for(http, "/_local/apps/available", lambda value: len(value) == 3)
            for name in ports:
                selection = (
                    {"address": f"http://127.0.0.1:{ports[name]}"}
                    if name == "mail"
                    else {"candidate_id": name}
                )
                linked = await http.post("/_local/apps", json=selection)
                assert linked.status_code == 201, linked.text
            await wait_for(
                http,
                "/_local/apps",
                lambda value: (
                    len(value) == 3 and all(item["status"] == "connected" for item in value)
                ),
            )
            print("PASS: discover and link health, diet, mail (including Add by address).")
            async with httpx.AsyncClient(trust_env=False) as health:
                response = await health.post(
                    f"http://127.0.0.1:{ports['health']}/health/weight",
                    json={"kg": 78, "measured_at": datetime.now(UTC).isoformat()},
                )
                assert response.status_code == 201, response.text
            await wait_for(
                http,
                "/_local/ledger?space=me",
                lambda value: any(
                    entry.get("kind") == "outcome"
                    and entry.get("command_type") == "health.project_weight"
                    and entry.get("status") == "executed"
                    for entry in value["entries"]
                ),
            )
            print("PASS: app fact -> PPMA -> query command -> native execution -> outcome.")
            stop("health")
            await wait_for(
                http,
                "/_local/apps",
                lambda value: any(
                    item["app_id"] == "health" and item["status"] == "disconnected"
                    for item in value
                ),
            )
            await start("health", fresh_port=False)
            await wait_for(
                http,
                "/_local/apps",
                lambda value: all(item["status"] == "connected" for item in value),
            )
            print("PASS: stopped app is disconnected; restart restores the saved pairing.")
            credential_file = root / "apps" / "health" / "ppma-connection.json"
            token = json.loads(credential_file.read_text(encoding="utf-8"))["token"]
            unlinked = await http.delete("/_local/apps/health")
            assert unlinked.status_code == 204, unlinked.text
            rejected = await http.get(
                "/v0/spaces/me/stream?app=health", headers={"Authorization": f"Bearer {token}"}
            )
            assert rejected.status_code == 401
            # The App forgets its credential on its own, once it sees the revoked stream.
            for _ in range(100):
                if not credential_file.exists():
                    break
                await asyncio.sleep(0.1)
            assert not credential_file.exists()
            assert len((await http.get("/_local/apps")).json()) == 2
            print("PASS: Unlink clears the app credential and PPMA rejects the revoked token.")
    finally:
        for name in list(children):
            stop(name)
        server.should_exit = True
        await asyncio.wait_for(task, 15)


def main() -> None:
    """Run in isolated temporary state; print no credentials."""
    with tempfile.TemporaryDirectory(prefix="ppma-bridge-smoke-") as directory:
        asyncio.run(smoke(Path(directory)))


if __name__ == "__main__":
    main()
