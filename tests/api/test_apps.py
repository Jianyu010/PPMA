"""The local apps seam uses the real owner guard and refuses cross-origin requests."""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap import build
from tests.api import helpers


@pytest.mark.anyio
async def test_stream_liveness_tracks_last_connection_and_records_grace_loss(
    tmp_path: Path,
) -> None:
    built = helpers.build_app(tmp_path, heartbeat_interval=0.01)
    runtime = built.runtime
    await runtime.start()
    await runtime.liveness.stop()
    runtime.liveness.grace = 0.01
    readers = []
    try:
        for _ in range(2):
            status, _, reader = await helpers.open_stream(
                built.app,
                "GET",
                "/v0/spaces/me/stream?app=notes",
                headers=helpers.AUTH,
            )
            assert status == 200
            readers.append(reader)
            await anext(reader)  # First heartbeat confirms the response is being consumed.
        await runtime.liveness.poll()
        assert (await runtime.liveness.snapshot("me", "notes"))["status"] == "connected"
        await readers.pop().aclose()
        await runtime.liveness.poll()
        assert (await runtime.liveness.snapshot("me", "notes"))["status"] == "connected"
        # Internal transport events never echo out as app data.
        assert b"ppma.app_stream_status" not in await anext(readers[0])
        await readers.pop().aclose()
        await runtime.liveness.poll()
        await asyncio.sleep(0.02)
        await runtime.liveness.poll()
        assert (await runtime.liveness.snapshot("me", "notes"))["status"] == "disconnected"
        events = [
            entry.message
            for entry in await built.ledger.read("me")
            if entry.message.type == "ppma.app_stream_status"
        ]
        assert [message.payload["state"] for message in events] == ["ok", "disconnected"]
        assert all(message.source.app == "ppma" for message in events)
    finally:
        for reader in readers:
            await reader.aclose()
        await runtime.stop()


@pytest.mark.anyio
async def test_apps_routes_are_live_owner_only_and_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = "test-owner-credential-" * 2
    monkeypatch.setenv("PPMA_OWNER_TOKEN", owner)
    monkeypatch.setenv("PPMA_NATIVE_DIR", str(tmp_path / "native"))
    app = build("fake", auth="strict")
    headers = {"authorization": f"Bearer {owner}", "host": "127.0.0.1:8765"}
    async with app.router.lifespan_context(app):
        for path in ("/_local/apps", "/_local/apps/available"):
            result = await helpers.request(app, "GET", path, headers=headers)
            assert result.status == 200
            assert result.json() == []
            assert result.header("cache-control") == "no-store"
        registered = await helpers.request(
            app,
            "PUT",
            "/v0/apps/demo/manifest",
            headers={**headers, **helpers.JSON_HEADERS},
            body=helpers.json_body(helpers.manifest("demo")),
        )
        assert registered.status == 200
        minted = await helpers.request(
            app,
            "POST",
            "/v0/apps/demo/token",
            headers={**headers, **helpers.JSON_HEADERS},
            body=b"{}",
        )
        assert minted.status == 200
        app_headers = {**headers, "authorization": f"Bearer {minted.json()['token']}"}
        result = await helpers.request(app, "GET", "/_local/apps", headers=app_headers)
        assert result.status == 403
        result = await helpers.request(app, "GET", "/_local/apps", headers={"host": "localhost"})
        assert result.status == 401
        result = await helpers.request(
            app, "GET", "/_local/apps", headers={**headers, "origin": "https://foreign.test"}
        )
        assert result.status == 403
        result = await helpers.request(
            app, "GET", "/_local/apps", headers={**headers, "host": "foreign.test"}
        )
        assert result.status == 403
        result = await helpers.request(
            app, "GET", "/_local/apps", headers=headers, client=("192.168.1.5", 123)
        )
        assert result.status == 403


@pytest.mark.anyio
async def test_a_link_selection_that_is_not_exactly_one_is_rejected_as_input(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The model's own rule answers a bad selection with 422, not a 500 (review #415 F1).

    ``LinkRequest.model_post_init`` raises ``ValueError``; Pydantic wraps it in
    ``ValidationError``, which is both a ``ValueError`` and the type the app already maps to a
    validation error, so FastAPI reports it as unusable input before any service call.
    """
    owner = "test-owner-credential-" * 2
    monkeypatch.setenv("PPMA_OWNER_TOKEN", owner)
    monkeypatch.setenv("PPMA_NATIVE_DIR", str(tmp_path / "native"))
    app = build("fake", auth="strict")
    headers = {"authorization": f"Bearer {owner}", "host": "127.0.0.1:8765"}
    bodies = [
        b"{}",
        helpers.json_body({"candidate_id": "demo", "address": "http://127.0.0.1:9/"}),
    ]
    async with app.router.lifespan_context(app):
        for body in bodies:
            result = await helpers.request(
                app,
                "POST",
                "/_local/apps",
                headers={**headers, **helpers.JSON_HEADERS},
                body=body,
            )
            assert result.status == 422
            assert "choose an app or enter its address" in result.json()["detail"]


@pytest.mark.anyio
async def test_apps_router_remains_usable_without_observer() -> None:
    import httpx
    from fastapi import FastAPI

    from ppma.api.apps import apps_router
    from ppma.api.bridge_proxy import BridgeProxy

    async def endpoint() -> tuple[str, str]:
        return "http://127.0.0.1:8787", "test-management-key"

    service = BridgeProxy(
        endpoint, transport=httpx.MockTransport(lambda request: httpx.Response(200, json=[]))
    )
    app = FastAPI()
    app.include_router(apps_router(service, []))
    result = await helpers.request(app, "GET", "/_local/apps", headers={"host": "localhost"})
    assert result.status == 200
    assert result.json() == []


@pytest.mark.anyio
async def test_post_link_reports_the_recorded_stream_status(tmp_path: Path) -> None:
    """A just-linked card agrees with the next GET although the bridge reports metadata only."""
    from datetime import UTC, datetime

    from fastapi import FastAPI

    from ppma.api.app_links import AppCandidate, AppLink, LinkRequest
    from ppma.api.apps import apps_router

    class MetadataOnly:
        """An app service that never probes the app, as the bridge's does."""

        def __init__(self, card: AppLink) -> None:
            self._card = card

        async def available(self) -> list[AppCandidate]:
            return []

        async def list_links(self) -> list[AppLink]:
            return [self._card.model_copy(deep=True)]

        async def link(self, selection: LinkRequest, ppma_url: str, owner: str) -> AppLink:
            return self._card.model_copy(deep=True)

        async def unlink(self, app_id: str, ppma_url: str, owner: str) -> None:
            return None

    built = helpers.build_app(tmp_path)
    runtime = built.runtime
    await runtime.start()
    try:
        await runtime.liveness.stop()  # Drive the observer explicitly.
        runtime.delivery._streams[("me", "notes")] = 1
        await runtime.liveness.poll()
        card = AppLink(
            app_id="notes",
            name="Notes",
            shares=[],
            status_detail="Linked; waiting for the App command stream.",
            contract_version="0.1",
            linked_at=datetime.now(UTC),
        )
        app = FastAPI()
        app.include_router(apps_router(MetadataOnly(card), [], liveness=runtime.liveness))
        headers = {"host": "localhost"}
        posted = await helpers.request(
            app,
            "POST",
            "/_local/apps",
            headers={**headers, **helpers.JSON_HEADERS},
            body=helpers.json_body({"candidate_id": "notes"}),
        )
        listed = await helpers.request(app, "GET", "/_local/apps", headers=headers)
        assert posted.status == 201
        assert posted.json()["status"] == "connected"
        assert posted.json() == listed.json()[0]
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_a_failed_ledger_read_degrades_a_card_instead_of_the_route(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transient ledger read costs a card its freshness, not the Apps page its answer (F11)."""
    from datetime import UTC, datetime
    from typing import Any

    from fastapi import FastAPI

    from ppma.api.app_links import AppCandidate, AppLink, LinkRequest
    from ppma.api.apps import apps_router

    card = AppLink(
        app_id="notes",
        name="Notes",
        shares=[],
        status_detail="Linked; waiting for the App command stream.",
        contract_version="0.1",
        linked_at=datetime.now(UTC),
    )

    class MetadataOnly:
        """An app service that never probes the app, as the bridge's does."""

        async def available(self) -> list[AppCandidate]:
            return []

        async def list_links(self) -> list[AppLink]:
            return [card.model_copy(deep=True)]

        async def link(self, selection: LinkRequest, ppma_url: str, owner: str) -> AppLink:
            return card.model_copy(deep=True)

        async def unlink(self, app_id: str, ppma_url: str, owner: str) -> None:
            return None

    built = helpers.build_app(tmp_path)
    runtime = built.runtime
    await runtime.start()
    try:
        await runtime.liveness.stop()  # Drive the observer explicitly.
        runtime.delivery._streams[("me", "notes")] = 1
        await runtime.liveness.poll()
        app = FastAPI()
        app.include_router(apps_router(MetadataOnly(), [], liveness=runtime.liveness))
        headers = {"host": "localhost"}
        listed = await helpers.request(app, "GET", "/_local/apps", headers=headers)
        assert listed.status == 200
        assert listed.json()[0]["status"] == "connected"

        async def unavailable(*args: Any, **kwargs: Any) -> Any:
            raise OSError("the ledger is unavailable")

        monkeypatch.setattr(runtime.liveness.ledger, "read", unavailable)
        degraded = await helpers.request(app, "GET", "/_local/apps", headers=headers)
        assert degraded.status == 200
        # The bridge's own metadata stands when the projection cannot be read.
        assert degraded.json()[0]["status"] == "disconnected"
        posted = await helpers.request(
            app,
            "POST",
            "/_local/apps",
            headers={**headers, **helpers.JSON_HEADERS},
            body=helpers.json_body({"candidate_id": "notes"}),
        )
        assert posted.status == 201, "a link that happened is not reported as failed"
        assert posted.json()["status"] == "disconnected"
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_listed_cards_report_each_directions_real_traffic(tmp_path: Path) -> None:
    """A card says when PPMA last heard from the app and last told it to act (#1137).

    The home orbit draws one dot per direction only when traffic actually happened, so the
    ledger's projection of newest event and command reaches the GUI on the card itself.
    """
    from datetime import UTC, datetime

    from fastapi import FastAPI

    from ppma.api.app_links import AppCandidate, AppLink, LinkRequest
    from ppma.api.apps import apps_router
    from tests.runtime.helpers import event, issued_command

    card = AppLink(
        app_id="notes",
        name="Notes",
        shares=[],
        status_detail="Linked; waiting for the App command stream.",
        contract_version="0.1",
        linked_at=datetime.now(UTC),
    )

    class MetadataOnly:
        """An app service that never probes the app, as the bridge's does."""

        def __init__(self, card: AppLink) -> None:
            self._card = card

        async def available(self) -> list[AppCandidate]:
            return []

        async def list_links(self) -> list[AppLink]:
            return [self._card.model_copy(deep=True)]

        async def link(self, selection: LinkRequest, ppma_url: str, owner: str) -> AppLink:
            return self._card.model_copy(deep=True)

        async def unlink(self, app_id: str, ppma_url: str, owner: str) -> None:
            return None

    built = helpers.build_app(tmp_path)
    runtime = built.runtime
    await runtime.start()
    try:
        received = (await built.ledger.append("me", event("me", "notes.page_saved"))).entry
        commanded = (
            await built.ledger.append("me", issued_command("me", "notes.open_page", "notes"))
        ).entry
        app = FastAPI()
        app.include_router(apps_router(MetadataOnly(card), [], liveness=runtime.liveness))
        listed = await helpers.request(app, "GET", "/_local/apps", headers={"host": "localhost"})
        assert listed.status == 200
        # The card's stamps match the ledger's recorded instants (JSON renders UTC as "Z").
        assert listed.json()[0]["last_event_at"] == received.recorded_at.isoformat().replace(
            "+00:00", "Z"
        )
        assert listed.json()[0]["last_command_at"] == commanded.recorded_at.isoformat().replace(
            "+00:00", "Z"
        )
        # The overlay read the projection: the stamps are known, not merely absent.
        assert listed.json()[0]["traffic_known"] is True
    finally:
        await runtime.stop()


@pytest.mark.anyio
async def test_connector_routes_follow_the_bridge_and_its_refusals() -> None:
    """The GUI adds and removes shipped connectors through the owner-only local routes (#543)."""
    import httpx
    from fastapi import FastAPI

    from ppma.api.apps import apps_router
    from ppma.api.bridge_proxy import BridgeProxy

    async def endpoint() -> tuple[str, str]:
        return "http://127.0.0.1:8787", "test-management-key"

    offer = {
        "app": "gcal",
        "distribution": "ppma-gcal",
        "version": "0.1.0",
        "installed": False,
        "compatible": True,
    }

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/connectors/downloads":
            return httpx.Response(200, json={"state": "rolling", "release": None})
        if request.method == "GET":
            return httpx.Response(200, json=[offer])
        if request.method == "POST":
            return httpx.Response(201, json={**offer, "installed": True})
        return httpx.Response(409, json={"detail": "linked"})

    service = BridgeProxy(endpoint, transport=httpx.MockTransport(respond))
    app = FastAPI()
    app.include_router(apps_router(service, []))
    local = {"host": "localhost"}
    listed = await helpers.request(app, "GET", "/_local/connectors", headers=local)
    assert listed.status == 200
    assert listed.json()[0]["app"] == "gcal"
    added = await helpers.request(app, "POST", "/_local/connectors/gcal", headers=local)
    assert added.status == 201
    assert added.json()["installed"] is True
    refused = await helpers.request(app, "DELETE", "/_local/connectors/gcal", headers=local)
    assert refused.status == 409
    assert refused.json()["detail"] == "Unlink this connector before removing it."
    state = await helpers.request(app, "GET", "/_local/connectors/downloads", headers=local)
    assert state.status == 200
    assert state.json() == {"state": "rolling", "release": None}
    bad = await helpers.request(app, "POST", "/_local/connectors/Not%20An%20App", headers=local)
    assert bad.status == 422


@pytest.mark.anyio
async def test_account_routes_start_a_sign_in_and_read_its_status() -> None:
    """The GUI connects an added connector's account through the owner-only routes (#543)."""
    import json

    import httpx
    from fastapi import FastAPI

    from ppma.api.apps import apps_router
    from ppma.api.bridge_proxy import BridgeProxy

    async def endpoint() -> tuple[str, str]:
        return "http://127.0.0.1:8787", "test-management-key"

    status = {"app": "gcal", "state": "none", "has_client": True}

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/connectors/gcal/account"
        if request.method in ("GET", "DELETE"):
            return httpx.Response(200, json=status)
        return httpx.Response(202, json={**status, "state": "waiting", "account": "personal"})

    service = BridgeProxy(endpoint, transport=httpx.MockTransport(respond))
    app = FastAPI()
    app.include_router(apps_router(service, []))
    local = {"host": "localhost"}
    json_local = {**local, "content-type": "application/json"}
    read = await helpers.request(app, "GET", "/_local/connectors/gcal/account", headers=local)
    assert read.status == 200
    assert read.json()["state"] == "none"
    body = {"account": "personal", "test_account": True}
    started = await helpers.request(
        app,
        "POST",
        "/_local/connectors/gcal/account",
        headers=json_local,
        body=json.dumps(body).encode(),
    )
    assert started.status == 202
    assert started.json()["state"] == "waiting"
    undeclared = await helpers.request(
        app,
        "POST",
        "/_local/connectors/gcal/account",
        headers=json_local,
        body=json.dumps({"account": "personal", "test_account": False}).encode(),
    )
    assert undeclared.status == 422
    # A sign-in Google refused never calls back; the owner cancels it (#658).
    cancelled = await helpers.request(
        app, "DELETE", "/_local/connectors/gcal/account", headers=local
    )
    assert cancelled.status == 200
    assert cancelled.json()["state"] == "none"


@pytest.mark.anyio
async def test_folder_routes_reach_the_bridge_with_the_path_in_the_body() -> None:
    """*Repositories* on the Git & GitHub card lists, adds and removes folders (#663)."""
    import json

    import httpx
    from fastapi import FastAPI

    from ppma.api.apps import apps_router
    from ppma.api.bridge_proxy import BridgeProxy

    async def endpoint() -> tuple[str, str]:
        return "http://127.0.0.1:8787", "test-management-key"

    folders = ["/repos/one"]
    seen: list[tuple[str, str]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        assert "X-PPMA-Owner-Token" not in request.headers
        if request.url.path.startswith("/apps/gcal/"):
            return httpx.Response(404, json={"detail": "no such route"})
        if request.method == "POST":
            path = json.loads(request.content)["path"]
            if request.url.path.endswith("/remove"):
                if path not in folders:
                    return httpx.Response(404, json={"detail": "daemon text"})
                if len(folders) == 1:
                    return httpx.Response(409, json={"detail": "daemon text"})
                folders.remove(path)
            elif path == "/plain":
                return httpx.Response(422, json={"detail": "daemon text"})
            else:
                folders.append(path)
        return httpx.Response(200, json={"label": "Repositories", "folders": list(folders)})

    app = FastAPI()
    app.include_router(
        apps_router(BridgeProxy(endpoint, transport=httpx.MockTransport(respond)), [])
    )
    local = {"host": "localhost", "content-type": "application/json"}

    async def post(path: str, folder: str) -> Any:
        body = json.dumps({"path": folder}).encode()
        return await helpers.request(app, "POST", path, headers=local, body=body)

    listed = await helpers.request(app, "GET", "/_local/apps/code/folders", headers=local)
    assert listed.json() == {"label": "Repositories", "folders": ["/repos/one"]}
    added = await post("/_local/apps/code/folders", "/repos/two")
    assert added.json()["folders"] == ["/repos/one", "/repos/two"]
    plain = await post("/_local/apps/code/folders", "/plain")
    assert plain.status == 422
    assert plain.json()["detail"] == "That folder is not a Git work tree (it has no .git)."
    removed = await post("/_local/apps/code/folders/remove", "/repos/one")
    assert removed.json()["folders"] == ["/repos/two"]
    unknown = await post("/_local/apps/code/folders/remove", "/nope")
    assert unknown.json()["detail"] == "That folder is not watched."
    last = await post("/_local/apps/code/folders/remove", "/repos/two")
    assert last.status == 409
    assert "daemon text" not in last.json()["detail"]
    none = await helpers.request(app, "GET", "/_local/apps/gcal/folders", headers=local)
    assert none.status == 404
    assert none.json()["detail"] == "This app has no folders PPMA can change."
    assert ("POST", "/apps/code/folders/remove") in seen
    assert all("/repos" not in path for _, path in seen)
