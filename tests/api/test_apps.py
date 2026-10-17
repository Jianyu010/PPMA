"""The local apps seam uses the real owner guard and refuses cross-origin requests."""

import asyncio
from pathlib import Path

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
