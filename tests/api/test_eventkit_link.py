"""The EventKit connector (PPMA#402) links through *Link your apps* and works end to end.

Real PPMA (strict auth, SQLite, fake agent) and the real connector over HTTP; only Calendar and
Reminders are faked (``FakeStore``). Covers: discover and link, history import, a user's change
reaching PPMA as news, the command it wakes landing in the PPMA calendar with its outcome, and
that block never coming back as news.
"""

import asyncio
import secrets
import socket
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn

from ppma.bootstrap import build
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma_eventkit.main import build as build_connector
from ppma_eventkit.store import Event, FakeStore

H = timedelta(hours=1)


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _until(http: httpx.AsyncClient, path: str, check: Callable[[Any], bool]) -> Any:
    async with asyncio.timeout(20):
        while True:
            try:
                response = await http.get(path)
                if response.is_success and check(response.json()):
                    return response.json()
            except httpx.HTTPError:
                pass  # a server still starting
            await asyncio.sleep(0.1)


def _events(ledger: Any, type_: str) -> list[dict[str, Any]]:
    return [e for e in ledger["entries"] if e.get("kind") == "event" and e["type"] == type_]


@pytest.mark.anyio
async def test_link_import_command_and_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = secrets.token_urlsafe(32)
    monkeypatch.setenv("PPMA_OWNER_TOKEN", owner)
    monkeypatch.setenv("PPMA_NATIVE_DIR", str(tmp_path / "native"))
    start = (datetime.now(UTC) + 2 * H).replace(microsecond=0)
    block = {
        "target": "eventkit",
        "type": "eventkit.add_block",
        "args": {"title": "Run", "start": start.isoformat(), "end": (start + H).isoformat()},
        "about": [],
        "confidence": 0.9,
        "reason": "Block time for the run.",
    }
    decide = {
        "review": "Plan a run.",
        "commands": [block],
        "dispatch": None,
        "plans": [],
        "unmet": [],
        "silence": None,
    }
    quiet = {**decide, "commands": [], "silence": "nothing more"}
    ppma_app = build(
        data_dir=tmp_path / "ppma",
        auth="strict",
        agent_instance=FakeAgent({"command.decide": [decide, quiet]}),
    )
    store = FakeStore(events=[Event("u1", "Dentist", start - H, start, False, "Home")])
    ppma_port, app_port = _port(), _port()
    connector_app = build_connector(
        store, tmp_path / "eventkit", f"http://127.0.0.1:{app_port}", poll_seconds=0.2
    )
    servers = [
        uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        for app, port in ((ppma_app, ppma_port), (connector_app, app_port))
    ]
    tasks = [asyncio.create_task(server.serve()) for server in servers]
    try:
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{ppma_port}",
            headers={"Authorization": f"Bearer {owner}"},
            trust_env=False,
            timeout=10,
        ) as http:
            available = await _until(http, "/_local/apps/available", lambda v: len(v) == 1)
            assert available[0]["candidate_id"] == "eventkit"
            assert available[0]["compatible"]
            linked = await http.post("/_local/apps", json={"candidate_id": "eventkit"})
            assert linked.status_code == 201, linked.text
            await _until(http, "/_local/apps", lambda v: v and v[0]["status"] == "connected")

            ledger = await _until(
                http, "/_local/ledger?space=me", lambda v: bool(_events(v, "import.finished"))
            )
            assert [e["payload"]["id"] for e in _events(ledger, "eventkit.event_added")] == ["u1"]

            store.event_items["u1"] = Event("u1", "Dentist", start, start + H, False, "Home")
            changed = "eventkit.event_changed"
            await _until(http, "/_local/ledger?space=me", lambda v: bool(_events(v, changed)))

            await _until(
                http,
                "/_local/ledger?space=me",
                lambda v: any(
                    e.get("kind") == "outcome"
                    and e.get("command_type") == "eventkit.add_block"
                    and e.get("status") == "executed"
                    for e in v["entries"]
                ),
            )
            mine = [e for e in store.event_items.values() if e.ppma]
            assert [e.title for e in mine] == ["Run"]
            await asyncio.sleep(1.0)  # several polls: PPMA's own block must not come back as news
            ledger = (await http.get("/_local/ledger?space=me")).json()
            reported = [
                e["payload"]["id"]
                for e in ledger["entries"]
                if e.get("kind") == "event" and e["type"].startswith("eventkit.event_")
            ]
            assert reported == ["u1", "u1"]  # added (history), changed (live); never the block
    finally:
        for server in servers:
            server.should_exit = True
        await asyncio.wait_for(asyncio.gather(*tasks), 15)
