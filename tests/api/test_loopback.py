"""``/_demo`` routes carry no app auth, so they serve loopback only (ADR-0030 decision 7)."""

from pathlib import Path
from typing import Any

import pytest

import ppma.cli as cli
from tests.api import helpers
from tests.api.test_demo import running_demo


@pytest.mark.anyio
@pytest.mark.parametrize("client", ["10.0.0.7", "192.168.1.20", "testclient"])
async def test_demo_routes_reject_a_non_loopback_client(tmp_path: Path, client: str) -> None:
    async with running_demo(tmp_path) as app:
        response = await helpers.request(app, "GET", "/_demo/clock", client=(client, 40000))
        assert response.status == 403


@pytest.mark.anyio
@pytest.mark.parametrize("client", ["127.0.0.1", "::1"])
async def test_demo_routes_serve_a_loopback_client(tmp_path: Path, client: str) -> None:
    async with running_demo(tmp_path) as app:
        response = await helpers.request(app, "GET", "/_demo/clock", client=(client, 40000))
        assert response.status == 200


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.20", "::", "example.org"])
def test_cli_refuses_to_bind_demo_routes_off_loopback(
    host: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uvicorn

    monkeypatch.setattr(cli, "build", lambda profile, **kwargs: object())
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    for auth in ("dev", "strict"):
        with pytest.raises(SystemExit):
            cli.main(["serve", "--profile", "demo", "--host", host, "--auth", auth])


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_cli_binds_demo_routes_on_loopback(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    monkeypatch.setattr(cli, "build", lambda profile, **kwargs: object())
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    assert cli.main(["serve", "--profile", "demo", "--host", host]) == 0


def test_cli_threads_auth_through(monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    seen: dict[str, Any] = {}

    def fake_build(profile: str, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return object()

    monkeypatch.setattr(cli, "build", fake_build)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    assert cli.main(["serve", "--host", "0.0.0.0", "--auth", "strict"]) == 0
    assert seen["auth"] == "strict"
    assert cli.main(["serve"]) == 0
    assert seen["auth"] == "dev"
