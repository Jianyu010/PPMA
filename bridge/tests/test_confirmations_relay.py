"""Linked apps' pending confirmations, relayed with their pairing keys for PPMA's Feed (#1650)."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from ppma_bridge import service as module
from ppma_bridge.host import create_host
from ppma_bridge.local import BridgeError
from ppma_bridge.models import AppLink, ConfirmationAnswer, SavedLink
from ppma_bridge.service import BridgeService

KEY = "pairing-key-for-tests-" * 2
HOST_KEY = "isolated-bridge-management-credential-" * 2
DIGEST = "a" * 64


def _item(command_id: str, **extra: Any) -> dict[str, Any]:
    return {
        "command_id": command_id,
        "tool": "obsidian.update_note",
        "app": "someone-else",  # an app's own claim is never trusted
        "heading": "PPMA wants to: replace the note plan.md in the vault Notes",
        "prompt": "-Thursday\n+Friday",
        "choices": [{"label": "Allow", "effect": "writes it"}, {"label": "Don't allow"}],
        "decision_id": "01JDECISION",
        "occurred_at": "2026-10-27T08:00:00+00:00",
        "expires_at": "2026-10-27T09:00:00+00:00",
        "digest": DIGEST,
    } | extra


def linked(tmp_path: Path, *apps: str) -> BridgeService:
    discovery = tmp_path / "discovery"
    discovery.mkdir()
    service = BridgeService(tmp_path / "links.json", discovery)
    for port, app in enumerate(apps, start=8791):
        address = f"http://127.0.0.1:{port}"
        (discovery / f"{app}.json").write_text(
            json.dumps({"app_id": app, "address": address, "pairing_key": KEY}),
            encoding="utf-8",
        )
        card = AppLink(
            app_id=app, name=app, shares=[], contract_version="0.4.0", linked_at=datetime.now(UTC)
        )
        service.store.links[app] = SavedLink(
            link=card, address=address, ppma_url="http://127.0.0.1:8765", space="me"
        )
    return service


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, Any, bool, bool]]:
    seen: list[tuple[str, str, Any, bool, bool]] = []

    async def request(
        method: str,
        url: str,
        token: str,
        body: Any = None,
        *,
        pairing: bool = False,
        relay: bool = False,
    ) -> Any:
        assert token == KEY
        assert pairing
        seen.append((method, url, body, pairing, relay))
        if url == "http://127.0.0.1:8791/_ppma/confirmations":
            return {"confirmations": [_item("01A"), _item("01BAD", digest="not-a-digest")]}
        if url == "http://127.0.0.1:8792/_ppma/confirmations":
            raise BridgeError("an older SDK has no such route", 502)
        if url.endswith("/_ppma/confirmations/01A"):
            if body["digest"] != DIGEST:
                raise BridgeError("changed", 409)
            return {"command_id": "01A", "status": "executed"}
        raise BridgeError("settled", 404)

    monkeypatch.setattr(module, "request", request)
    return seen


@pytest.mark.anyio
async def test_the_feed_gets_every_running_apps_confirmations(
    tmp_path: Path, calls: list[Any]
) -> None:
    service = linked(tmp_path, "obsidian", "anki")

    listed = await service.confirmations()

    # The malformed item and the unreachable app are left out; the link names the app.
    assert [(item.app, item.command_id) for item in listed] == [("obsidian", "01A")]
    assert listed[0].choices[0].label == "Allow"


@pytest.mark.anyio
async def test_an_answer_reaches_the_app_with_its_digest(tmp_path: Path, calls: list[Any]) -> None:
    service = linked(tmp_path, "obsidian")

    done = await service.confirm(
        "obsidian", "01A", ConfirmationAnswer(action="allow", digest=DIGEST)
    )

    assert (done.command_id, done.status) == ("01A", "executed")
    method, url, body, _, relay = calls[-1]
    assert (method, url, body, relay) == (
        "POST",
        "http://127.0.0.1:8791/_ppma/confirmations/01A",
        {"action": "allow", "digest": DIGEST},
        True,
    )
    with pytest.raises(BridgeError) as changed:
        await service.confirm(
            "obsidian", "01A", ConfirmationAnswer(action="allow", digest="b" * 64)
        )
    assert changed.value.status == 409
    with pytest.raises(BridgeError) as unlinked:
        await service.confirm("anki", "01A", ConfirmationAnswer(action="allow", digest=DIGEST))
    assert unlinked.value.status == 404


@pytest.mark.anyio
async def test_the_host_serves_them_to_its_management_client_only(
    tmp_path: Path, calls: list[Any]
) -> None:
    app = create_host(linked(tmp_path, "obsidian"), HOST_KEY)
    auth = {"Authorization": f"Bearer {HOST_KEY}"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8790"
    ) as http:
        assert (await http.get("/confirmations")).status_code == 401
        listed = (await http.get("/confirmations", headers=auth)).json()
        assert [item["command_id"] for item in listed] == ["01A"]
        answer = {"action": "allow", "digest": DIGEST}
        done = await http.post("/apps/obsidian/confirmations/01A", headers=auth, json=answer)
        assert done.json() == {"command_id": "01A", "status": "executed"}
        odd = await http.post("/apps/obsidian/confirmations/..%2Fx", headers=auth, json=answer)
        assert odd.status_code in (404, 422)
