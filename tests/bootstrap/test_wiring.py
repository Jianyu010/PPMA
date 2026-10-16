"""``build()`` wiring: plug-in seeds across restarts, live retry, the agent, the defaults."""

from pathlib import Path
from typing import Any

import pytest

import ppma.bootstrap as bootstrap
from ppma.bootstrap import build
from ppma.core.plugins.records import PluginKind, plugin_key
from ppma.core.records import SYSTEM_SPACE
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.runtime.lanes import DEFAULT_RETRY, RetryPolicy

GUIDE_KEY = plugin_key(PluginKind("guide"), "guide")


def _plugins(tmp_path: Path) -> Path:
    directory = tmp_path / "plugins"
    directory.mkdir()
    (directory / "guide.md").write_text("Reply in one sentence.\n", encoding="utf-8")
    return directory


async def _guide(app: Any) -> dict[str, Any] | None:
    record = await app.state.views._state.get(SYSTEM_SPACE, GUIDE_KEY)
    return None if record is None else dict(record.value)


@pytest.mark.anyio
async def test_plugins_are_seeded_once_across_restarts(tmp_path: Path) -> None:
    """The seeds are registered on start; a restart over the same data does not grow a version."""
    plugins = _plugins(tmp_path)
    for _ in range(2):
        app = build("default", data_dir=tmp_path / "data", plugins=plugins)
        async with app.router.lifespan_context(app):
            guide = await _guide(app)
            assert guide is not None
            assert guide["version"] == 1, "an unchanged seed is left alone"
            assert guide["body"] == {"text": "Reply in one sentence.\n"}


def test_a_live_agent_gets_the_long_lane_retry(tmp_path: Path) -> None:
    fake = build("fake", agent="fake")
    live = build("fake", agent="claude-code")
    replayed = build(
        "fake",
        agent="claude-code",
        inference="replay",
        cassette=_cassette(tmp_path),
    )

    def retry(app: Any) -> RetryPolicy:
        policy: RetryPolicy = app.state.runtime._lanes["background"]._retry
        return policy

    assert retry(fake) == DEFAULT_RETRY
    assert retry(live) == bootstrap.LLM_LANE_RETRY
    assert retry(replayed) == DEFAULT_RETRY


def _cassette(tmp_path: Path) -> Path:
    path = tmp_path / "take.json"
    path.write_text('{"version": 1, "records": []}', encoding="utf-8")
    return path


def test_a_handed_in_agent_answers_every_question(tmp_path: Path) -> None:
    agent = FakeAgent()
    app = build("default", data_dir=tmp_path / "data", agent_instance=agent)
    assert app.state.core._events._asks._agent is agent


def test_build_wires_the_core_on_the_fake_agent(tmp_path: Path) -> None:
    from ppma.bootstrap import _wire
    from ppma.core.facade import EpistemicCore
    from ppma.hyper_agent.adapters.agents.routing import RoutingAgent

    app = build("fake")
    assert isinstance(app.state.core, EpistemicCore)
    core = _wire(tmp_path / "wired").core
    assert isinstance(core, EpistemicCore)
    agent = core._events._asks._agent
    assert isinstance(agent, RoutingAgent)
    assert isinstance(agent._default, FakeAgent)


def test_cli_serve_defaults_to_the_default_path_on_the_fake_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uvicorn

    import ppma.cli as cli

    seen: dict[str, Any] = {}

    def fake_build(profile: str, **kwargs: Any) -> Any:
        seen.update(kwargs, profile=profile)
        return object()

    monkeypatch.setattr(cli, "build", fake_build)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    assert cli.main(["serve"]) == 0
    assert seen["profile"] == "default"
    assert seen["agent"] == "fake"
    assert seen["inference"] == "live"
    assert "core" not in seen
