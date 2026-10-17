"""Pairing changes actual credentials and survives restart, not just GUI tiles."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from ppma_bridge import service as module
from ppma_bridge.local import BridgeError, LinkStore, local_url
from ppma_bridge.models import AppLink, LinkRequest, SavedLink
from ppma_bridge.service import BridgeService

KEY = "pairing-key-for-tests-" * 2


@pytest.fixture
def native(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    discovery = tmp_path / "discovery"
    discovery.mkdir()
    (discovery / "demo.json").write_text(
        json.dumps(
            {
                "app_id": "demo",
                "address": "http://127.0.0.1:8002",
                "pairing_key": KEY,
            }
        ),
        encoding="utf-8",
    )
    state: dict[str, Any] = {
        "calls": [],
        "linked": False,
        "connected": False,
        "token_active": False,
        "offline": False,
        "fail_pairing": False,
        "fail_revoke": False,
        "fail_token": False,
        "contract": "0.3.0",
    }

    async def request(
        method: str, url: str, token: str, body: Any = None, *, pairing: bool = False
    ) -> Any:
        state["calls"].append((method, url, token, body))
        if pairing:
            assert token == KEY  # Owner credential must never be delivered to an App.
            if state["offline"]:
                raise BridgeError("offline")
        else:
            assert token == "owner-test"
        if url.endswith("/descriptor"):
            return {
                "protocol": 1,
                "contract_version": state["contract"],
                "manifest": {"app": "demo", "version": "1", "display_name": "Demo"},
            }
        if url.endswith("/connection"):
            if method == "PUT":
                if state["fail_pairing"]:
                    raise BridgeError("pairing failed")
                assert body["token"] == "app-specific-test-token"
                state.update(linked=True, connected=True)
            elif method == "DELETE":
                state.update(linked=False, connected=False)
                return None
            return {
                "linked": state["linked"],
                "connected": state["connected"],
                "ppma_url": "http://127.0.0.1:8765",
                "space": "me",
                "last_seen_at": datetime.now(UTC).isoformat(),
            }
        if method == "POST" and url.endswith("/token"):
            if state["fail_token"]:
                raise BridgeError("token mint failed")
            state["token_active"] = True
            return {"token": "app-specific-test-token"}
        if method == "DELETE" and url.endswith("/token"):
            if state["fail_revoke"]:
                raise BridgeError("revoke failed")
            state["token_active"] = False
            return {}
        return {}

    monkeypatch.setattr(module, "request", request)
    return state


@pytest.mark.anyio
async def test_link_restart_status_and_offline_revoke(
    tmp_path: Path, native: dict[str, Any]
) -> None:
    path = tmp_path / "links.json"
    service = BridgeService(path, tmp_path / "discovery")
    assert (await service.available())[0].compatible
    await service.link(LinkRequest(candidate_id="demo"), "http://127.0.0.1:8765", "owner-test")
    assert await service.available() == []
    assert "app-specific-test-token" not in path.read_text(encoding="utf-8")
    assert "owner-test" not in path.read_text(encoding="utf-8")
    restored = BridgeService(path, tmp_path / "discovery")
    assert (await restored.list_links())[0].status == "disconnected"
    assert not any(call[0] == "GET" and call[1].endswith("/connection") for call in native["calls"])
    await restored.link(LinkRequest(candidate_id="demo"), "http://127.0.0.1:8765", "owner-test")
    assert sum(call[0] == "POST" for call in native["calls"]) == 1
    native["connected"] = False  # Reachable HTTP alone is insufficient for a green card.
    assert (await restored.list_links())[0].status == "disconnected"
    native["offline"] = True
    await restored.unlink("demo", "http://127.0.0.1:8765", "owner-test")
    assert any(
        method == "DELETE" and url.endswith("/token") for method, url, _, _ in native["calls"]
    )
    assert not native["token_active"]
    assert await BridgeService(path, tmp_path / "discovery").list_links() == []


@pytest.mark.anyio
async def test_failed_pairing_revokes_new_token(tmp_path: Path, native: dict[str, Any]) -> None:
    service = BridgeService(None, tmp_path / "discovery")
    native["fail_pairing"] = True
    with pytest.raises(BridgeError, match="pairing failed"):
        await service.link(
            LinkRequest(address="http://localhost:8002/"), "http://localhost:8765", "owner-test"
        )
    assert await service.list_links() == []
    assert not native["token_active"]
    assert native["calls"][-2][0:2] == ("DELETE", "http://127.0.0.1:8765/v0/apps/demo/token")
    assert native["calls"][-1][0:2] == ("DELETE", "http://127.0.0.1:8002/_ppma/connection")


@pytest.mark.anyio
async def test_failed_pairing_preserves_original_error_when_revoke_fails(
    tmp_path: Path, native: dict[str, Any]
) -> None:
    service = BridgeService(None, tmp_path / "discovery")
    native.update(fail_pairing=True, fail_revoke=True)
    with pytest.raises(BridgeError, match="pairing failed"):
        await service.link(LinkRequest(candidate_id="demo"), "http://localhost:8765", "owner-test")
    assert await service.list_links() == []


@pytest.mark.anyio
async def test_failed_token_mint_attempts_revoke_without_disconnecting_app(
    tmp_path: Path, native: dict[str, Any]
) -> None:
    service = BridgeService(None, tmp_path / "discovery")
    native.update(fail_token=True, linked=True, connected=True)
    with pytest.raises(BridgeError, match="token mint failed"):
        await service.link(LinkRequest(candidate_id="demo"), "http://localhost:8765", "owner-test")
    assert any(
        method == "DELETE" and url.endswith("/token") for method, url, _, _ in native["calls"]
    )
    assert not any(
        method == "DELETE" and url.endswith("/_ppma/connection")
        for method, url, _, _ in native["calls"]
    )
    assert native["linked"]
    assert await service.list_links() == []


@pytest.mark.anyio
async def test_link_persistence_failure_rolls_back_remote_state(
    tmp_path: Path, native: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "links.json"
    service = BridgeService(path, tmp_path / "discovery")

    def fail_save(_links: Any = None) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(service.store, "save", fail_save)
    with pytest.raises(BridgeError, match="could not save the link"):
        await service.link(LinkRequest(candidate_id="demo"), "http://localhost:8765", "owner-test")
    assert service.store.links == {}
    assert not native["token_active"]
    assert not native["linked"]
    assert not path.exists()


@pytest.mark.anyio
async def test_link_persistence_failure_reports_failed_token_cleanup(
    tmp_path: Path, native: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    service = BridgeService(tmp_path / "links.json", tmp_path / "discovery")
    native["fail_revoke"] = True

    def fail_save(_links: Any = None) -> None:
        raise OSError("read only")

    monkeypatch.setattr(service.store, "save", fail_save)
    with pytest.raises(BridgeError, match="automatic token revocation also failed"):
        await service.link(LinkRequest(candidate_id="demo"), "http://localhost:8765", "owner-test")
    assert service.store.links == {}
    assert native["token_active"]
    assert not native["linked"]


@pytest.mark.anyio
async def test_unlink_persistence_failure_keeps_retryable_local_record(
    tmp_path: Path, native: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "links.json"
    service = BridgeService(path, tmp_path / "discovery")
    await service.link(LinkRequest(candidate_id="demo"), "http://localhost:8765", "owner-test")
    original = path.read_text(encoding="utf-8")
    original_save = service.store.save
    attempts = 0

    def fail_once(links: Any = None) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("read only")
        original_save(links)

    monkeypatch.setattr(service.store, "save", fail_once)
    with pytest.raises(BridgeError, match="could not persist the unlink"):
        await service.unlink("demo", "http://localhost:8765", "owner-test")
    assert "demo" in service.store.links
    assert path.read_text(encoding="utf-8") == original
    assert not native["token_active"]
    assert not native["linked"]

    await service.unlink("demo", "http://localhost:8765", "owner-test")
    assert service.store.links == {}
    assert json.loads(path.read_text(encoding="utf-8")) == {}


@pytest.mark.anyio
async def test_available_rechecks_link_state_after_descriptor_probe(
    tmp_path: Path, native: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    service = BridgeService(None, tmp_path / "discovery")
    original = service._descriptor

    async def raced(record: Any) -> Any:
        descriptor = await original(record)
        service.store.links[record.app_id] = SavedLink(
            link=AppLink(
                app_id=record.app_id,
                name="Demo",
                shares=[],
                contract_version="0.3.0",
                linked_at=datetime.now(UTC),
            ),
            address=record.address,
            ppma_url="http://127.0.0.1:8765",
            space="me",
        )
        return descriptor

    monkeypatch.setattr(service, "_descriptor", raced)
    assert await service.available() == []


@pytest.mark.anyio
async def test_incompatible_app_is_visible_and_never_gets_token(
    tmp_path: Path, native: dict[str, Any]
) -> None:
    native["contract"] = "9.0.0"
    service = BridgeService(None, tmp_path / "discovery")
    assert not (await service.available())[0].compatible
    card = await service.link(
        LinkRequest(candidate_id="demo"), "http://127.0.0.1:8765", "owner-test"
    )
    assert card.status == "not_supported"
    assert not any(call[0] == "POST" for call in native["calls"])


@pytest.mark.parametrize(
    "address",
    [
        "https://example.com",
        "http://127.0.0.1.evil.test",
        "http://u:p@localhost:1234",
        "http://127.0.0.1/x",
        "http://localhost:1234?token=x",
        "http://[::1",
    ],
)
def test_credentials_are_only_sent_to_fixed_loopback_hosts(address: str) -> None:
    with pytest.raises(BridgeError) as exc_info:
        local_url(address)
    assert exc_info.value.status == 422


def test_malformed_link_store_does_not_prevent_startup(tmp_path: Path) -> None:
    path = tmp_path / "links.json"
    path.write_text("{not valid json", encoding="utf-8")
    service = BridgeService(path, tmp_path / "discovery")
    assert service.store.links == {}

    path.write_text(json.dumps({"demo": {"unexpected": True}}), encoding="utf-8")
    service = BridgeService(path, tmp_path / "discovery")
    assert service.store.links == {}


def test_link_store_save_does_not_follow_predictable_temp_symlink(tmp_path: Path) -> None:
    path = tmp_path / "links.json"
    target = tmp_path / "target"
    target.write_text("untouched", encoding="utf-8")
    legacy_temp = path.with_suffix(".tmp")
    try:
        legacy_temp.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    store = LinkStore(path)
    store.save()
    assert target.read_text(encoding="utf-8") == "untouched"
    assert json.loads(path.read_text(encoding="utf-8")) == {}


def test_supported_contracts_run_from_the_oldest_to_the_shipped_one() -> None:
    from ppma_bridge.service import supported_contract

    import ppma_contracts

    assert supported_contract("0.3.0")
    assert supported_contract(ppma_contracts.__version__)
    assert not supported_contract("0.2.0")
    assert not supported_contract("99.0.0")
    assert not supported_contract("not-a-version")
    assert supported_contract("0.3"), "a short version is padded"
    assert supported_contract("0.4.0rc1"), "a suffix is ignored"
