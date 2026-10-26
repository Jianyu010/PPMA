"""The real status route exposes content-free local estimates beside actual usage (#773)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ppma.bootstrap import build
from ppma.hyper_agent.adapters.agents.switch_stats import SwitchStats
from tests.hyper_agent.adapters.agents.test_local_router import _ask
from tests.hyper_agent.adapters.agents.test_local_savings import PricedLocal
from tests.hyper_agent.test_engine_runtime import MemorySecrets


def test_status_serializes_live_savings_without_deducting_actual_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stats = SwitchStats()
    monkeypatch.setattr("ppma.bootstrap.engine_runtime.SwitchStats", lambda **kwargs: stats)
    settings = tmp_path / "engines.json"
    app = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "data",
        engine_settings_path=settings,
        engine_secrets=MemorySecrets(),
    )
    token = settings.with_name("setup-token").read_text().strip()
    client = TestClient(app, client=("127.0.0.1", 50000))
    headers = {"host": "127.0.0.1", "X-PPMA-Setup-Token": token, "Authorization": f"Bearer {token}"}
    before = client.get("/_local/status?space=me", headers=headers)
    assert before.status_code == 200
    initial = before.json()["inference"]
    assert initial["local_savings"]["estimated_api_tokens_saved"] == 0
    stats.record_local_answer(asyncio.run(PricedLocal().ask(_ask())))
    after = client.get("/_local/status?space=me", headers=headers).json()["inference"]
    assert after["local_savings"] == {
        "estimated_api_tokens_saved": 150,
        "local_only_answers": 1,
        "unestimated_answers": 0,
    }
    assert after["live"] == initial["live"]
