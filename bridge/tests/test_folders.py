"""A linked app's watched folders, relayed with its pairing key (#663)."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from ppma_bridge import local
from ppma_bridge import service as module
from ppma_bridge.host import create_host
from ppma_bridge.local import BridgeError
from ppma_bridge.models import AppLink, FolderRequest, SavedLink
from ppma_bridge.service import BridgeService

KEY = "pairing-key-for-tests-" * 2
HOST_KEY = "isolated-bridge-management-credential-" * 2


def linked(tmp_path: Path) -> BridgeService:
    discovery = tmp_path / "discovery"
    discovery.mkdir()
    (discovery / "code.json").write_text(
        json.dumps({"app_id": "code", "address": "http://127.0.0.1:8791", "pairing_key": KEY}),
        encoding="utf-8",
    )
    service = BridgeService(tmp_path / "links.json", discovery)
    card = AppLink(
        app_id="code",
        name="Git & GitHub",
        shares=[],
        contract_version="0.4.0",
        linked_at=datetime.now(UTC),
    )
    service.store.links = {
        "code": SavedLink(
            link=card, address="http://127.0.0.1:8791", ppma_url="http://127.0.0.1:8765", space="me"
        )
    }
    return service


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str, Any, bool, bool]]:
    seen: list[tuple[str, str, str, Any, bool, bool]] = []
    folders = ["/repos/one"]

    async def request(
        method: str,
        url: str,
        token: str,
        body: Any = None,
        *,
        pairing: bool = False,
        relay: bool = False,
    ) -> Any:
        seen.append((method, url, token, body, pairing, relay))
        if url.endswith("/remove"):
            if body["path"] not in folders:
                raise BridgeError("refused", 404)
            folders.remove(body["path"])
        elif method == "POST":
            if body["path"] == "/plain":
                raise BridgeError("refused", 422)
            folders.append(body["path"])
        return {"label": "Repositories", "folders": list(folders)}

    monkeypatch.setattr(module, "request", request)
    return seen


@pytest.mark.anyio
async def test_folders_reach_the_linked_app_with_its_pairing_key(
    tmp_path: Path, calls: list[Any]
) -> None:
    service = linked(tmp_path)
    assert (await service.folders("code")).folders == ["/repos/one"]
    added = await service.add_folder("code", FolderRequest(path="/repos/two"))
    assert added.folders == ["/repos/one", "/repos/two"]
    removed = await service.remove_folder("code", FolderRequest(path="/repos/one"))
    assert removed.folders == ["/repos/two"]
    assert [(m, u, b) for m, u, _, b, _, _ in calls] == [
        ("GET", "http://127.0.0.1:8791/_ppma/folders", None),
        ("POST", "http://127.0.0.1:8791/_ppma/folders", {"path": "/repos/two"}),
        ("POST", "http://127.0.0.1:8791/_ppma/folders/remove", {"path": "/repos/one"}),
    ]
    assert all(token == KEY and pairing and relay for _, _, token, _, pairing, relay in calls)
    with pytest.raises(BridgeError) as refused:
        await service.add_folder("code", FolderRequest(path="/plain"))
    assert refused.value.status == 422


@pytest.mark.anyio
async def test_an_unlinked_or_stopped_app_is_not_asked(tmp_path: Path, calls: list[Any]) -> None:
    service = linked(tmp_path)
    with pytest.raises(BridgeError) as unlinked:
        await service.folders("gcal")
    assert unlinked.value.status == 404
    (tmp_path / "discovery" / "code.json").unlink()
    with pytest.raises(BridgeError) as stopped:
        await service.folders("code")
    assert stopped.value.status == 503
    assert calls == []


@pytest.mark.anyio
async def test_the_host_serves_folders_and_passes_refusals_on(
    tmp_path: Path, calls: list[Any]
) -> None:
    host = create_host(linked(tmp_path), HOST_KEY)
    headers = {"Authorization": f"Bearer {HOST_KEY}"}
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8787", transport=httpx.ASGITransport(app=host)
    ) as client:
        listed = await client.get("/apps/code/folders", headers=headers)
        assert listed.json() == {"label": "Repositories", "folders": ["/repos/one"]}
        assert listed.headers["cache-control"] == "no-store"
        refused = await client.post("/apps/code/folders", json={"path": "/plain"}, headers=headers)
        assert refused.status_code == 422
        gone = await client.post(
            "/apps/code/folders/remove", json={"path": "/nope"}, headers=headers
        )
        assert gone.status_code == 404
        assert (await client.get("/apps/code/folders")).status_code == 401


@pytest.mark.anyio
async def test_relay_keeps_a_client_error_status_and_drops_the_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    replies = iter([httpx.Response(409, json={"detail": "app text"}), httpx.Response(500)])
    real = httpx.AsyncClient

    def client(**kwargs: Any) -> httpx.AsyncClient:
        return real(transport=httpx.MockTransport(lambda _: next(replies)), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    with pytest.raises(BridgeError) as conflict:
        await local.request("POST", "http://127.0.0.1:8791/x", KEY, {}, pairing=True, relay=True)
    assert conflict.value.status == 409
    assert "app text" not in str(conflict.value)
    with pytest.raises(BridgeError) as broken:
        await local.request("POST", "http://127.0.0.1:8791/x", KEY, {}, pairing=True, relay=True)
    assert broken.value.status == 502
