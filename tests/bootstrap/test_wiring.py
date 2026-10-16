"""``build()`` wiring: plug-in seeds per generation, settle defaults, the agent clock, defaults."""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

import ppma.bootstrap as bootstrap
from ppma.bootstrap import build
from ppma.bootstrap.wiring import build_agent
from ppma.core.plugins.records import PluginKind, plugin_key
from ppma.core.records import SYSTEM_SPACE
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from tests.api import helpers

JSON = {"content-type": "application/json"}
GUIDE_KEY = plugin_key(PluginKind("guide"), "guide")


def _plugins(tmp_path: Path) -> Path:
    directory = tmp_path / "plugins"
    directory.mkdir()
    (directory / "guide.md").write_text("Reply in one sentence.\n", encoding="utf-8")
    return directory


async def _guide(app: Any) -> dict[str, Any] | None:
    record = await app.state.demo.current.views._state.get(SYSTEM_SPACE, GUIDE_KEY)
    return None if record is None else dict(record.value)


@pytest.mark.anyio
async def test_plugins_are_seeded_in_every_demo_generation(tmp_path: Path) -> None:
    """``/_demo/reset`` builds a new Core over a fresh store: the seeds are registered again
    there, and a second ``start`` over the same store does not grow a version."""
    app = build(
        "demo",
        sandbox_root=tmp_path / "sandbox",
        agent="fake",
        plugins=_plugins(tmp_path),
    )
    async with app.router.lifespan_context(app):
        first = await _guide(app)
        assert first is not None
        assert first["version"] == 1
        assert first["body"] == {"text": "Reply in one sentence.\n"}

        await app.state.demo.current.core.start()
        again = await _guide(app)
        assert again is not None
        assert again["version"] == 1, "an unchanged seed is left alone"

        response = await helpers.request(app, "POST", "/_demo/reset", headers=JSON, body=b"")
        assert response.status == 200, response.body
        fresh = await _guide(app)
        assert fresh is not None, "the new generation has the plug-in too"
        assert fresh["version"] == 1


def _settle_timeout(app: Any) -> float:
    return float(app.state.demo.current.clock.settle_timeout)


def test_settle_default_follows_the_live_agent_not_the_inference_flag(tmp_path: Path) -> None:
    fake = build("demo", sandbox_root=tmp_path / "fake", agent="fake")
    assert _settle_timeout(fake) == 5.0
    live = build("demo", sandbox_root=tmp_path / "live", agent="claude-code")
    assert _settle_timeout(live) == bootstrap.V0_LIVE_SETTLE_TIMEOUT_S
    recorded = build(
        "demo",
        sandbox_root=tmp_path / "record",
        agent="claude-code",
        inference="record",
        cassette=tmp_path / "record.json",
    )
    assert _settle_timeout(recorded) == bootstrap.V0_LIVE_SETTLE_TIMEOUT_S
    explicit = build(
        "demo",
        sandbox_root=tmp_path / "explicit",
        agent="claude-code",
        settle_timeout=5.0,
    )
    assert _settle_timeout(explicit) == 5.0, "an explicit value is kept, live or not"


def test_the_demo_agent_measures_deadlines_on_the_demo_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Commander's deadlines are simulated time; the agent built for a generation reads the
    same clock, not the wall clock (a mission would otherwise look expired at once)."""
    clocks: list[Callable[[], datetime]] = []

    def spy(kind: str, *, clock: Callable[[], datetime], **kwargs: Any) -> Any:
        clocks.append(clock)
        return build_agent(kind, clock=clock, **kwargs)

    monkeypatch.setattr(bootstrap, "build_agent", spy)
    app = build("demo", sandbox_root=tmp_path / "sandbox", agent="fake")
    assert len(clocks) == 1
    demo_clock = app.state.demo.current.clock
    assert clocks[0]() == demo_clock.now()


def test_a_handed_in_agent_keeps_its_own_clock(tmp_path: Path) -> None:
    agent = FakeAgent()
    app = build("demo", sandbox_root=tmp_path / "sandbox", agent_instance=agent)
    assert app.state.demo.current.core._events._asks._agent is agent


# ----------------------------------------------------------------- the defaults (#305)


def test_build_wires_the_core_on_the_fake_agent(tmp_path: Path) -> None:
    from ppma.bootstrap import _wire
    from ppma.core.facade import EpistemicCore
    from ppma.hyper_agent.adapters.agents.fake import FakeAgent
    from ppma.hyper_agent.adapters.agents.routing import RoutingAgent

    app = build("fake", sandbox_root=tmp_path / "fake")
    assert isinstance(app.state.core, EpistemicCore)
    _, core, _ = _wire(tmp_path / "wired")
    assert isinstance(core, EpistemicCore)
    agent = core._events._asks._agent
    assert isinstance(agent, RoutingAgent)
    assert isinstance(agent._default, FakeAgent)


def test_cli_serve_defaults_to_the_fake_agent_live(monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    import ppma.cli as cli

    seen: dict[str, Any] = {}

    def fake_build(profile: str, **kwargs: Any) -> Any:
        seen.update(kwargs, profile=profile)
        return object()

    monkeypatch.setattr(cli, "build", fake_build)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    assert cli.main(["serve"]) == 0
    assert seen["profile"] == "fake"
    assert seen["agent"] == "fake"
    assert seen["inference"] == "live"
    assert "core" not in seen


def test_the_claude_code_agent_hides_ppmas_config_dir() -> None:
    from datetime import UTC, datetime

    from ppma.api.auth import OWNER_TOKEN_PATH
    from ppma.bootstrap.wiring import build_agent
    from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent

    agent = build_agent("claude-code", clock=lambda: datetime.now(UTC))
    inner = agent._default  # type: ignore[attr-defined]
    assert isinstance(inner, ClaudeCodeAgent)
    assert OWNER_TOKEN_PATH.expanduser().parent in inner.hidden


def test_a_missing_sandbox_stops_the_claude_code_agent_at_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    import ppma.bootstrap.wiring as wiring
    from ppma.hyper_agent.adapters.agents._sandbox import SandboxUnavailable

    def unavailable(*args: object, **kwargs: object) -> tuple[str, ...]:
        raise SandboxUnavailable("no sandbox here")

    monkeypatch.delenv("PPMA_AGENT_SANDBOX", raising=False)
    monkeypatch.setattr(wiring, "sandboxed", unavailable)
    with pytest.raises(ValueError, match="no sandbox here"):
        wiring.build_agent("claude-code", clock=lambda: datetime.now(UTC))


def test_a_sandbox_that_does_not_run_stops_the_agent_at_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    import ppma.bootstrap.wiring as wiring

    # Installed but unusable (no user namespaces, an old bwrap): the probe runs and fails.
    monkeypatch.delenv("PPMA_AGENT_SANDBOX", raising=False)
    monkeypatch.setattr(wiring, "sandboxed", lambda argv, hidden, *, environ: ("false",))
    with pytest.raises(ValueError, match="does not run"):
        wiring.build_agent("claude-code", clock=lambda: datetime.now(UTC))


def test_the_opt_out_skips_the_startup_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    import ppma.bootstrap.wiring as wiring

    def no_process(*args: object, **kwargs: object) -> object:
        raise AssertionError("the probe ran although the sandbox is off")

    monkeypatch.setenv("PPMA_AGENT_SANDBOX", "off")
    monkeypatch.setattr(subprocess, "run", no_process)
    wiring.check_agent_sandbox()
