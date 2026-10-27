"""Chain routes belong to the engine settings file: loaded, applied, kept (#156)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.ports.settings import EngineUpdate
from tests.hyper_agent.test_engine_runtime import MemorySecrets


def _write(path: Path, chains: Any, **extra: Any) -> None:
    payload: dict[str, Any] = {"version": 1, "slots": {}, "dispatch": {}, **extra}
    payload["chains"] = chains
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_configured_chains_are_loaded_and_applied(tmp_path: Path) -> None:
    path = tmp_path / "engines.json"
    _write(
        path,
        {"ingest.extract": ["extract", "chat"], "ingest.extract@image": ["vision"]},
        purposes={"extract": {"slot": "main"}, "chat": {"slot": "system1"}},
    )
    manager = EngineManager(path=path, secrets=MemorySecrets())
    manager.update("main", EngineUpdate(kind="claude-code"))
    manager.update(
        "system1",
        EngineUpdate(kind="openai", base_url="https://models.example/v1", model="qwen"),
    )
    assert manager._chains == {
        "ingest.extract": ("extract", "chat"),
        "ingest.extract@image": ("vision",),
    }
    assert manager.agent._chains == manager._chains, "the runtime asks the configured chain"


@pytest.mark.parametrize(
    "chains",
    [
        {"ingest.nonsense": ["chat"]},
        {"ingest.extract": []},
        {"ingest.extract": ["nowhere"]},
        {"ingest.extract": "chat"},
        {"ingest.extract@audio": ["chat"]},
    ],
)
def test_a_malformed_chain_fails_the_settings_closed(tmp_path: Path, chains: Any) -> None:
    path = tmp_path / "engines.json"
    _write(path, chains)
    manager = EngineManager(path=path, secrets=MemorySecrets())
    assert manager._chains == {}
    view = manager.views()[0]
    assert view.status == "failing", "a malformed route must not fall back to fake inference"
    assert view.detail is not None
    assert "Cannot load engine settings" in view.detail


def test_another_setting_keeps_the_configured_chains(tmp_path: Path) -> None:
    path = tmp_path / "engines.json"
    _write(path, {"ingest.extract": ["extract"]})
    manager = EngineManager(path=path, secrets=MemorySecrets())
    manager.update("main", EngineUpdate(kind="claude-code"))
    manage = EngineManager(path=path, secrets=MemorySecrets())
    assert manage._chains == {"ingest.extract": ("extract",)}, "a slot change erased the chain"


def test_a_write_after_a_failed_chain_load_keeps_the_table_on_disk(tmp_path: Path) -> None:
    malformed: dict[str, Any] = {"ingest.extract": []}
    path = tmp_path / "engines.json"
    _write(path, malformed)
    manager = EngineManager(path=path, secrets=MemorySecrets())
    assert manager.views()[0].status == "failing"
    manager.update("main", EngineUpdate(kind="claude-code"))
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["chains"] == malformed, "repairing a typo must not erase the routing table"


def test_a_write_after_an_earlier_failed_section_keeps_the_table(tmp_path: Path) -> None:
    chains = {"ingest.extract": ["extract"]}
    path = tmp_path / "engines.json"
    _write(path, chains, slots={"main": "nonsense"})
    manager = EngineManager(path=path, secrets=MemorySecrets())
    manager.update("main", EngineUpdate(kind="claude-code"))
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["chains"] == chains, "an unrelated section's failure must not erase the table"


def test_a_write_after_a_version_mismatch_keeps_the_table(tmp_path: Path) -> None:
    chains = {"ingest.extract": ["extract"]}
    path = tmp_path / "engines.json"
    path.write_text(
        json.dumps({"version": 2, "slots": {}, "dispatch": {}, "chains": chains}),
        encoding="utf-8",
    )
    manager = EngineManager(path=path, secrets=MemorySecrets())
    assert manager.views()[0].status == "failing", "a newer file is never read as this version"
    manager.update("main", EngineUpdate(kind="claude-code"))
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["chains"] == chains, "an unreadable version must not erase the table (F4)"
