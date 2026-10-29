"""The owner's resource endpoint is a cheap cache read behind the existing guards (#773)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient

from ppma.bootstrap import build
from tests.hyper_agent.test_engine_runtime import MemorySecrets


def test_local_resources_are_optional_owner_only_and_not_the_heavy_status(tmp_path: Path) -> None:
    settings = tmp_path / "engines.json"
    app = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "data",
        engine_settings_path=settings,
        engine_secrets=MemorySecrets(),
    )
    token = settings.with_name("setup-token").read_text().strip()
    headers = {"host": "127.0.0.1", "X-PPMA-Setup-Token": token, "Authorization": f"Bearer {token}"}
    route = "/_local/metrics/local-runtime"
    client = TestClient(app, client=("127.0.0.1", 50000))
    assert client.get(route).status_code == 401
    assert client.get(route, headers=headers).json() == {"local_runtime": None}
    observed = {"model": "qwen3:8b", "status": "ok", "cpu_percent": 12.5, "memory_bytes": 1024**3}

    def no_tally() -> None:
        raise AssertionError("resource requests must not collect full status or inference")

    app.state.local = replace(app.state.local, local_resources=lambda: observed, inference=no_tally)
    assert client.get(route, headers=headers).json() == {"local_runtime": observed}
    remote = TestClient(app, client=("192.0.2.10", 50000))
    assert remote.get(route, headers=headers).status_code == 403
    app.state.local = replace(app.state.local, local_resources=None)
    assert client.get(route, headers=headers).json() == {"local_runtime": None}
