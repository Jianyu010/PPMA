"""#773 §20 E02: a local engine needs no key, and attaching one leaves the API's key alone.

E02 asks for two things at once — the two engines keep *separate* credentials, and a fresh local
configuration does not depend on the vault. The row recorded the first half as asserted and the
second as not: the settings view was walked and names no key, the saved local payload has no
``api_key``, and ``_build_local`` builds a keyless client — but nothing said the API slot's own key
still reached its engine *after* a local model was attached. That is the half this file closes,
because "the two do not interfere" is a claim about both sides and only one side had been checked.

The assertion is made where the key actually leaves the vault: ``EngineManager._build`` is handed
``(value, secret)`` when a slot's engine is built, so a stand-in sees exactly what the wiring would
have given the real engine, with no HTTP and no key ever printed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.ports.ask import Agent, AskAnswer, AskRequest
from ppma.hyper_agent.ports.settings import EngineUpdate, LocalAttach
from tests.hyper_agent.test_engine_runtime import MemorySecrets

API_URL = "https://api.example.test/v1"
LOCAL_URL = "http://127.0.0.1:11434"
API_KEY = "sk-main-only"


class _Silent(Agent):
    """A stand-in engine: this file is about what a builder is handed, not about answering."""

    def __init__(self) -> None:
        self.seen: list[AskRequest] = []

    @property
    def name(self) -> str:
        return "silent"

    async def ask(self, request: AskRequest) -> AskAnswer:  # pragma: no cover - never asked
        self.seen.append(request)
        raise AssertionError("no engine is asked by this file")


def _configured(tmp_path: Path, secrets: MemorySecrets) -> tuple[Path, EngineManager]:
    """A settings file whose main slot is an OpenAI-compatible API with its key saved."""
    settings = tmp_path / "engines.json"
    manager = EngineManager(path=settings, secrets=secrets)
    manager.update(
        "main",
        EngineUpdate(kind="openai", base_url=API_URL, model="api-model", api_key=API_KEY),
    )
    return settings, manager


def test_attaching_a_local_model_leaves_the_apis_key_working(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets = MemorySecrets()
    settings, manager = _configured(tmp_path, secrets)
    assert manager._saved_probe_key("main", API_URL) == API_KEY

    view = manager.attach_local(LocalAttach(base_url=LOCAL_URL, model="qwen3:8b"))

    # The attach did what it says it does: one binding, routing on, the mode the owner named.
    assert (view.settings.enabled, view.local.deployment_mode) == (True, "external")
    assert (view.local.base_url, view.local.model) == (LOCAL_URL, "qwen3:8b")
    assert view.local.status != "failing", "a binding that cannot build would be the local failure"

    # Nothing about the local engine is a credential: the vault holds the API slot's key and
    # nothing else, so a fresh local configuration never asks the vault for anything (E02's second
    # half). A key stored for the local binding would be a key nothing ever sends.
    assert list(secrets.data) == ["main"], "the attach wrote no key of its own"
    saved = settings.read_text()
    assert API_KEY not in saved, "the key belongs in the vault, never in the settings file"
    local_section = json.loads(saved)["local"]
    assert "api_key" not in json.dumps(local_section), "a local binding carries no key at all"
    # The view is walked too, because a field is where a secret would leak to the GUI.
    for name in type(view.local).model_fields:
        assert API_KEY not in repr(getattr(view.local, name)), f"local.{name} names the API secret"

    # Now the half the row said was untested: the API slot still gets its own key afterwards.
    # A restart is the honest way to ask, because that is when a slot's engine is rebuilt from
    # the file the attach just rewrote — the key comes back from the vault, not from memory.
    handed: list[tuple[dict[str, Any], str | None]] = []

    def spy(self: EngineManager, value: dict[str, Any], secret: str | None) -> Agent | None:
        handed.append((value, secret))
        return _Silent()

    monkeypatch.setattr(EngineManager, "_build", spy)
    restarted = EngineManager(path=settings, secrets=secrets)

    built = [pair for pair in handed if pair[0].get("base_url") == API_URL]
    assert built, "the main slot is still built from the file the attach rewrote"
    assert built[-1][1] == API_KEY, "its own key reaches it, unchanged by the local attach"
    assert restarted.routing().local.model == "qwen3:8b", "and the local binding came back too"
