"""ASGI checks for local-only settings authentication and secret handling."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ppma.bootstrap.model_settings_ui import create_settings_app
from tests.api import helpers

ACCESS = "test-long-lived-token-for-process-only"


@pytest.mark.anyio
async def test_admin_requires_bearer_and_loopback_origin(tmp_path: Path) -> None:
    app = create_settings_app(ACCESS, path=tmp_path / "settings.json")
    headers = {"host": "127.0.0.1:8766"}
    unauth = await helpers.request(app, "GET", "/api/settings", headers=headers)
    assert unauth.status == 401
    foreign = await helpers.request(
        app, "GET", "/api/settings",
        headers={**headers, "authorization": "Bearer " + ACCESS, "origin": "https://evil.test"},
    )
    assert foreign.status == 403
    rebinding = await helpers.request(
        app, "GET", "/api/settings",
        headers={"host": "evil.test", "authorization": "Bearer " + ACCESS},
    )
    assert rebinding.status == 403


@pytest.mark.anyio
async def test_save_and_read_redact_keys(tmp_path: Path) -> None:
    config = tmp_path / "settings.json"
    app = create_settings_app(ACCESS, path=config)
    headers = {
        "host": "127.0.0.1:8766",
        "authorization": "Bearer " + ACCESS,
        "content-type": "application/json",
    }
    request = {
        "settings": {
            "primary_mode": "api",
            "primary_base_url": "https://example.com/v1",
            "primary_model": "test-model",
            "primary_api_key": "private-example-key",
            "system1_mode": "jev",
            "system1_model": "JEV",
        }
    }
    saved = await helpers.request(
        app, "PUT", "/api/settings", headers=headers, body=json.dumps(request).encode()
    )
    assert saved.status == 200
    assert saved.json()["has_primary_api_key"] is True
    assert saved.json()["system1_status"] == "not_implemented"
    assert b"private-example-key" not in saved.body
    shown = await helpers.request(app, "GET", "/api/settings", headers=headers)
    assert shown.status == 200
    assert b"private-example-key" not in shown.body
    assert "private-example-key" in config.read_text(encoding="utf-8")
    page = await helpers.request(app, "GET", "/", headers={"host": "127.0.0.1:8766"})
    assert page.status == 200
    assert b"private-example-key" not in page.body
    assert page.header("cache-control") == "no-store"


@pytest.mark.anyio
async def test_invalid_and_oversized_payloads_fail_closed(tmp_path: Path) -> None:
    app = create_settings_app(ACCESS, path=tmp_path / "settings.json")
    headers = {
        "host": "localhost:8766",
        "authorization": "Bearer " + ACCESS,
        "content-type": "application/json",
    }
    wrong_url = await helpers.request(
        app, "PUT", "/api/settings", headers=headers,
        body=b'{"settings":{"primary_base_url":"file:///etc/passwd"}}',
    )
    assert wrong_url.status == 422
    oversized = await helpers.request(
        app, "PUT", "/api/settings", headers=headers, body=b"x" * 17_000
    )
    assert oversized.status == 413


@pytest.mark.anyio
async def test_cli_check_does_not_claim_authentication(tmp_path: Path) -> None:
    app = create_settings_app(ACCESS, path=tmp_path / "settings.json")
    response = await helpers.request(
        app, "GET", "/api/cli",
        headers={"host": "localhost:8766", "authorization": "Bearer " + ACCESS},
    )
    assert response.status == 200
    assert response.json()["claude"]["authenticated"] is None
    assert response.json()["codex"]["runtime_supported"] is False
