"""``build()`` wiring: plug-in seeds across restarts, live retry, the agent, the defaults."""

import asyncio
import json
import os
import stat
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import ppma.bootstrap as bootstrap
from ppma.bootstrap import build
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.core.plugins.records import PluginKind, plugin_key
from ppma.core.records import SYSTEM_SPACE
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.local_router import LocalRouterAgent
from ppma.hyper_agent.adapters.agents.pool import PooledAgent
from ppma.hyper_agent.adapters.agents.tally import TallyAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports.ask import AskAnswer, AskBudget, AskRequest, TextShape
from ppma.hyper_agent.ports.settings import EngineUpdate
from ppma.hyper_agent.ports.trust import TrustLevel
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from ppma.runtime.lanes import DEFAULT_RETRY, RetryPolicy
from tests.hyper_agent.test_engine_runtime import MemorySecrets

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


class _BridgeThatWillNotClose:
    """A Bridge host whose teardown raises, as one whose child refuses to stop leaves it."""

    def __init__(self, data_dir: Path | None) -> None:
        self.data_dir = data_dir

    async def endpoint(self) -> tuple[str, str]:
        raise AssertionError("no management call is made here")

    async def running(self) -> tuple[str, str] | None:
        return None  # never started

    async def close(self) -> None:
        raise RuntimeError("the Bridge child did not stop")


@pytest.mark.anyio
async def test_a_bridge_that_will_not_close_still_stops_the_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Shutdown runs both of its cleanups: the Bridge failing must not strand a running Runtime."""
    monkeypatch.setattr(bootstrap, "BridgeProcess", _BridgeThatWillNotClose)
    app = build("default", data_dir=tmp_path / "data")
    runtime = app.state.runtime
    stop = runtime.stop
    stops: list[int] = []

    async def recording_stop() -> None:
        stops.append(1)
        await stop()

    monkeypatch.setattr(runtime, "stop", recording_stop)
    with pytest.raises(RuntimeError, match="did not stop"):
        async with app.router.lifespan_context(app):
            pass
    assert stops == [1], "the Runtime is stopped even though the Bridge could not be closed"


@pytest.mark.anyio
async def test_environment_only_suite_guide_is_seeded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "suite-guide.md"
    path.write_text("For diet.meal_logged, send ui.notify.\n", encoding="utf-8")
    monkeypatch.setenv("PPMA_SUITE_GUIDE", str(path))
    app = build("default", data_dir=tmp_path / "data")
    async with app.router.lifespan_context(app):
        guide = await _guide(app)
        assert guide is not None
        assert guide["body"] == {"text": path.read_text(encoding="utf-8")}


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
    # Two lane attempts: the call policy retries each engine call (ADR-0028 §6).
    assert bootstrap.LLM_LANE_RETRY.max_attempts == 2
    assert retry(replayed) == DEFAULT_RETRY


def _cassette(tmp_path: Path) -> Path:
    path = tmp_path / "take.json"
    path.write_text('{"version": 1, "records": []}', encoding="utf-8")
    return path


def test_a_handed_in_agent_answers_every_question(tmp_path: Path) -> None:
    agent = FakeAgent()
    app = build("default", data_dir=tmp_path / "data", agent_instance=agent)
    pooled = app.state.core._events._asks._agent
    assert isinstance(pooled, PooledAgent), "the Core's asks share the class-aware pool (#154)"
    tally = pooled._inner
    assert isinstance(tally, TallyAgent), "the call tally sits inside the pool (PPMA#324)"
    cleared = tally._inner
    assert isinstance(cleared, ClearedAgent), "behind the engine trust check (ADR-0033)"
    assert cleared.inner is agent, "the handed-in agent, behind the call tally (PPMA#324)"
    assert cleared.trust.level is TrustLevel.LOCAL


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
    assert isinstance(agent._default, ClearedAgent)
    assert isinstance(agent._default.inner, FakeAgent)
    assert agent._default.trust.cleared == {"health", "financial", "personal"}


def test_cli_serve_defaults_to_the_default_path_on_configured_engines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ppma.cli as cli

    seen: dict[str, Any] = {}

    def fake_build(profile: str, **kwargs: Any) -> Any:
        seen.update(kwargs, profile=profile)
        return object()

    monkeypatch.setattr(cli, "build", fake_build)
    monkeypatch.setattr(cli, "_run_server", lambda *a, **k: None)
    assert cli.main(["serve"]) == 0
    assert seen["profile"] == "default"
    assert seen["agent"] == "configured"
    assert seen["inference"] == "live"
    assert "core" not in seen


def test_a_mission_asks_the_tally_outside_the_core_pool(tmp_path: Path) -> None:
    """#154 F2: a mission is one ask over the tally; the class-aware pool is the Core's."""
    from ppma.hyper_agent.adapters.harnesses import AskHarness

    app = build("fake")
    harness = app.state.runtime._harness
    assert isinstance(harness, AskHarness)
    assert isinstance(harness._agent, TallyAgent), "counted in the shared tally"
    assert not isinstance(harness._agent, PooledAgent), "a mission never holds a pooled slot"


def test_the_claude_code_agent_hides_ppmas_config_dir() -> None:
    from datetime import UTC, datetime

    from ppma.api.auth import OWNER_TOKEN_PATH
    from ppma.bootstrap.wiring import build_agent
    from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent

    agent = build_agent("claude-code", clock=lambda: datetime.now(UTC))
    cleared = agent._default  # type: ignore[attr-defined]
    assert isinstance(cleared, ClearedAgent)
    assert (cleared.trust.level, cleared.trust.cleared) == (TrustLevel.CLOUD, frozenset())
    inner = cleared.inner
    assert isinstance(inner, ClaudeCodeAgent)
    assert OWNER_TOKEN_PATH.expanduser().parent in inner.hidden


def test_live_claude_code_runs_each_mission_in_a_confined_process(tmp_path: Path) -> None:
    """#164, #855: no agent process reads the data dir; a mission gets file tools in its
    workspace, on the CLI that ``--agent claude-code`` checks in implicitly."""
    import asyncio

    from ppma.api.auth import OWNER_TOKEN_PATH
    from ppma.bootstrap.wiring import MISSION_TOOLS
    from ppma.hyper_agent.adapters.agents.call_policy import CallPolicyAgent
    from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent
    from ppma.hyper_agent.adapters.harnesses import AskHarness, RosterHarness, WorkspaceHarness
    from ppma.hyper_agent.adapters.harnesses.roster import Choice

    data = tmp_path / "data"
    app = build("default", data_dir=data, agent="claude-code")
    hidden = {OWNER_TOKEN_PATH.expanduser().parent, data}
    cleared = app.state.local.inference.__self__._inner._inner._default
    assert isinstance(cleared, ClearedAgent)
    assert cleared.trust.level is TrustLevel.CLOUD
    asker = cleared.inner
    assert isinstance(asker, ClaudeCodeAgent)
    assert set(asker.hidden) == hidden

    harness = app.state.runtime._harness
    assert isinstance(harness, RosterHarness)
    assert isinstance(harness._fallback, WorkspaceHarness), "today's mission harness stays"
    candidates = asyncio.run(harness._source.dispatch_candidates())
    (candidate,) = candidates
    assert (candidate.id, candidate.checked_in, candidate.workspace) == (
        "claude-code",
        True,
        True,
    ), "the CLI flag checks the engine in implicitly, never persisted"
    workspace = data / "sandbox" / "d-1"
    envelope = type("Envelope", (), {"workspace": workspace})()
    choice = Choice(id="claude-code", kind="claude-code", model="sonnet", effort="medium")
    counted: Any = harness._agent_for(choice, candidate, envelope)
    assert counted._tally is app.state.local.inference.__self__, "counted in the shared tally"
    mission = counted._inner
    assert isinstance(mission, CallPolicyAgent)
    effort: Any = mission._inner
    gate = effort._inner
    assert isinstance(gate, ClearedAgent), "the mission's engine is behind the trust check"
    assert gate.trust.level is TrustLevel.CLOUD
    inner = gate.inner
    assert isinstance(inner, ClaudeCodeAgent)
    assert set(inner.hidden) == hidden
    assert inner._cwd == workspace
    assert inner._tools == MISSION_TOOLS
    assert inner._model == "sonnet", "the roster picks the model by difficulty"
    assert MISSION_TOOLS == ("default",)

    # Record and replay keep the one-ask harness, so the cassette sees the mission's ask.
    recorded = build("fake", agent="claude-code", inference="record", cassette=tmp_path / "c.json")
    assert isinstance(recorded.state.runtime._harness, AskHarness)
    assert isinstance(build("fake", agent="fake").state.runtime._harness, AskHarness)


def test_the_claude_code_fallback_reserves_each_attempt_under_the_call_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1793 F1: one hold per physical attempt, never one hold for every retry of a dispatch.

    ``MoneyAgent`` outside ``CallPolicyAgent`` would reserve once and let the policy's retries —
    and each retry's shape re-ask — ride on that single hold, so five attempts could be billed
    against two attempt ceilings. The reservation belongs under the call policy.
    """
    from ppma.bootstrap.money import ATTEMPT_ENV, DAILY_ENV
    from ppma.hyper_agent.adapters.agents.call_policy import CallPolicyAgent
    from ppma.hyper_agent.adapters.agents.money import MoneyAgent
    from ppma.hyper_agent.adapters.harnesses import WorkspaceHarness

    monkeypatch.setenv(DAILY_ENV, "1")
    monkeypatch.setenv(ATTEMPT_ENV, "0.02")
    data = tmp_path / "data"
    app = build("default", data_dir=data, agent="claude-code")
    fallback = app.state.runtime._harness._fallback
    assert isinstance(fallback, WorkspaceHarness)
    counted: Any = fallback._make(data / "sandbox" / "d-1")
    assert counted._tally is app.state.local.inference.__self__, "counted in the shared tally"
    mission: Any = counted._inner
    assert isinstance(mission, CallPolicyAgent), "the call policy is outside the reservation"
    gate: Any = mission._inner
    assert isinstance(gate, MoneyAgent), "every attempt the policy makes is admitted again"
    assert isinstance(gate._inner, ClearedAgent), "still behind the trust check"


def test_a_roster_mission_engine_sits_behind_the_same_call_policy_and_profiling(
    tmp_path: Path,
) -> None:
    """#1667 F33: the wrap closure carries the profiling wiring, so a mission reports its calls.

    ``RosterHarness`` wraps each dispatch's agent with this closure. Without the wiring a mission's
    engine attempts — the longest and most retried calls there are — emitted no ``engine.attempt``
    and no ``engine.retry_wait`` at all.
    """
    from datetime import UTC, datetime

    from ppma.bootstrap.wiring import build_agent
    from ppma.hyper_agent.adapters.agents.call_policy import CallPolicyAgent
    from ppma.hyper_agent.adapters.harnesses import RosterHarness
    from tests.hyper_agent.test_engine_runtime import MemorySecrets

    app = build(
        "default",
        data_dir=tmp_path / "data",
        agent="configured",
        # Keep the engine settings inside the test: the default location is the owner's
        # ``~/.config/ppma``, which a CI runner's home cannot write (#1758).
        engine_settings_path=tmp_path / "config" / "engines.json",
        engine_secrets=MemorySecrets(),
    )
    harness = app.state.runtime._harness
    assert isinstance(harness, RosterHarness)
    wrap: Any = harness._wrap
    counted: Any = wrap(build_agent("fake", clock=lambda: datetime.now(UTC)))
    mission = counted._inner
    assert isinstance(mission, CallPolicyAgent)
    assert mission._profiling.profiler is app.state.profiling.profiler


def test_only_a_live_agent_sits_behind_the_call_policy(tmp_path: Path) -> None:
    from ppma.hyper_agent.adapters.agents.call_policy import CallPolicyAgent
    from ppma.hyper_agent.adapters.agents.tally import TallyAgent

    def agent_under_tally(app: Any) -> object:
        tally = app.state.local.inference.__self__
        assert isinstance(tally, TallyAgent)
        return tally._inner

    live = agent_under_tally(build("fake", agent="claude-code"))
    assert isinstance(live, CallPolicyAgent)
    assert not isinstance(agent_under_tally(build("fake", agent="fake")), CallPolicyAgent)
    replayed = build("fake", agent="claude-code", inference="replay", cassette=_cassette(tmp_path))
    assert not isinstance(agent_under_tally(replayed), CallPolicyAgent)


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


def test_claude_engine_state_windows_import_requires_no_unix_uid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Windows host can import the configured OpenAI API server without os.getuid."""
    import ppma.bootstrap.wiring as wiring

    def forbid_uid() -> int:
        raise AssertionError("os.getuid must not be called for Windows")

    monkeypatch.setattr(os, "getuid", forbid_uid, raising=False)
    assert wiring._claude_engine_state("nt") == (Path.home() / ".claude",)


def test_claude_engine_state_keeps_original_posix_temp_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ppma.bootstrap.wiring as wiring

    monkeypatch.setattr(os, "getuid", lambda: 1234, raising=False)
    assert wiring._claude_engine_state("posix") == (
        Path.home() / ".claude",
        Path("/tmp") / "claude-1234",
    )


def test_the_engine_home_is_seeded_from_the_owner_global_config(tmp_path: Path) -> None:
    """A mission's child gets a home of PPMA's own with a copy of the CLI's global config, so the
    CLI can save it by a sibling and a rename: bubblewrap cannot bind a file as a prefix (#450)."""
    import ppma.bootstrap.wiring as wiring

    config = tmp_path / "owner" / ".claude.json"
    config.parent.mkdir()
    config.write_text('{"hasCompletedOnboarding": true}', encoding="utf-8")
    home = tmp_path / "engine-home"

    wiring.seed_engine_home(home, config)
    seeded = home / ".claude.json"
    assert seeded.read_text(encoding="utf-8") == config.read_text(encoding="utf-8")

    # The owner's newer config wins; the seeded copy is not written back over it.
    config.write_text('{"hasCompletedOnboarding": true, "theme": "dark"}', encoding="utf-8")
    later = config.stat().st_mtime_ns + 1_000_000
    os.utime(config, ns=(later, later))
    wiring.seed_engine_home(home, config)
    assert "dark" in seeded.read_text(encoding="utf-8")

    seeded.write_text("mission's own", encoding="utf-8")
    earlier = config.stat().st_mtime_ns - 1_000_000
    os.utime(config, ns=(earlier, earlier))
    wiring.seed_engine_home(home, config)
    assert seeded.read_text(encoding="utf-8") == "mission's own"
    assert not list(home.glob("*.seed")), "the copy is renamed into place, never left behind"


def test_a_seed_that_fails_keeps_the_copy_and_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy that dies midway must not leave a truncated config that its newer mtime would keep
    from ever being seeded again — and the failure is the sandbox's own, not a raw OSError (#450
    review)."""
    import ppma.bootstrap.wiring as wiring
    from ppma.hyper_agent.adapters.agents._sandbox import SandboxUnavailable

    config = tmp_path / ".claude.json"
    config.write_text("new", encoding="utf-8")
    home = tmp_path / "engine-home"
    home.mkdir()
    seeded = home / ".claude.json"
    seeded.write_text("old", encoding="utf-8")
    os.utime(seeded, ns=(1, 1))  # the owner's copy is unambiguously the newer one

    def half_copy(source: object, target: Any, length: int = 0) -> None:
        target.write(b"half")
        raise OSError("disk full")

    monkeypatch.setattr("ppma.bootstrap.wiring.shutil.copyfileobj", half_copy)
    with pytest.raises(SandboxUnavailable, match="could not seed"):
        wiring.seed_engine_home(home, config)
    assert (home / ".claude.json").read_text(encoding="utf-8") == "old"
    assert not list(home.glob("*.seed")), "the failed copy is removed"


def test_a_seed_never_writes_through_a_link_planted_in_the_engine_home(
    tmp_path: Path,
) -> None:
    """The engine home is the mission's own writable ``$HOME``. A link planted there under the
    temporary name must not redirect PPMA's copy, which runs outside the sandbox; ``mkstemp``
    makes a fresh file under a random name instead (#450 review)."""
    import ppma.bootstrap.wiring as wiring

    victim = tmp_path / "victim"
    victim.write_text("untouched", encoding="utf-8")
    home = tmp_path / "engine-home"
    home.mkdir()
    planted = home / ".claude.json.seed"
    try:
        planted.symlink_to(victim)
    except OSError as exc:
        pytest.skip(f"no symlinks here: {exc}")
    config = tmp_path / "owner.json"
    config.write_text('{"hasCompletedOnboarding": true}', encoding="utf-8")

    wiring.seed_engine_home(home, config)

    assert victim.read_text(encoding="utf-8") == "untouched"
    assert (home / ".claude.json").read_text(encoding="utf-8") == config.read_text(encoding="utf-8")
    assert planted.is_symlink(), "the mission's file is left where it left it"


def test_a_mission_sandbox_binds_the_seeded_home_only_on_linux(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Linux binds PPMA's engine home in place of the private home; macOS keeps the prefix rule
    (Seatbelt has no mounts, and its rule already allows the sibling write) (#450)."""
    from collections.abc import Sequence

    import ppma.bootstrap.wiring as wiring

    seen: list[dict[str, object]] = []

    def spy(argv: Sequence[str], hidden: Sequence[Path], **kwargs: object) -> tuple[str, ...]:
        seen.append(kwargs)
        return tuple(argv)

    monkeypatch.setattr(wiring, "confined", spy)
    home = tmp_path / ".engine-home"

    wiring.mission_sandbox(tmp_path / "ws", (), engine_home=home, platform="linux")(
        ("true",), (), environ={}
    )
    wiring.mission_sandbox(tmp_path / "ws", (), engine_home=home, platform="darwin")(
        ("true",), (), environ={}
    )

    assert seen[0]["home"] == (Path.home(), home)
    assert seen[0]["platform"] == "linux"
    assert seen[1]["home"] is None
    assert seen[1]["platform"] == "darwin"


def test_a_configured_config_dir_is_the_engines_own_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The child inherits ``CLAUDE_CONFIG_DIR``: the CLI reads and saves its config there, not in
    the home, so that directory is bound writable and nothing is seeded (#450 review)."""
    from collections.abc import Sequence

    import ppma.bootstrap.wiring as wiring

    seen: list[dict[str, Any]] = []

    def spy(argv: Sequence[str], hidden: Sequence[Path], **kwargs: Any) -> tuple[str, ...]:
        seen.append(kwargs)
        return tuple(argv)

    monkeypatch.setattr(wiring, "confined", spy)
    home = tmp_path / ".engine-home"
    config_dir = tmp_path / "claude-config"

    wiring.mission_sandbox(
        tmp_path / "ws", (), engine_home=home, config_dir_env="CLAUDE_CONFIG_DIR", platform="linux"
    )(("true",), (), environ={"CLAUDE_CONFIG_DIR": str(config_dir)})

    assert seen[0]["home"] is None, "the seeded home is not where the CLI looks"
    assert config_dir in seen[0]["writable"]
    assert config_dir.is_dir(), "the CLI's config dir is made for it"
    if os.name == "posix":
        # The CLI keeps its config, and possibly its credentials, there (#450 review).
        assert stat.S_IMODE(config_dir.stat().st_mode) == 0o700
    assert not home.exists(), "nothing is seeded into a home the CLI never reads"


def test_the_mission_probe_runs_in_the_real_sandbox_with_the_home_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The probe must run inside the mission's own sandbox, where the home is closed: PPMA's own
    interpreter (under the home) cannot be the probe (found by a live run, 2026-10-17).

    A host whose sandbox cannot run at all (no tool, or bubblewrap without user namespaces) is
    skipped by running a plain system command through the same sandbox first; after that, any
    failure of the probe is the bug this test is for.
    """
    import shutil
    import subprocess

    from ppma.bootstrap.wiring import (
        check_mission_sandbox,
        engine_reads,
        mission_sandbox,
        probe_shell,
    )
    from ppma.hyper_agent.adapters.agents._sandbox import SANDBOX_ENV, SandboxUnavailable

    monkeypatch.delenv(SANDBOX_ENV, raising=False)  # the conftest turns it off for offline tests
    monkeypatch.delenv("PPMA_OWNER_TOKEN", raising=False)
    data = Path.home() / f".ppma-test-{os.getpid()}"
    try:
        workspace = data / "sandbox"
        workspace.mkdir(parents=True)
        try:
            plain = mission_sandbox(workspace, engine_reads())(
                (probe_shell(), "-c", "exit 0"), (data,), environ=os.environ
            )
        except SandboxUnavailable as exc:
            pytest.skip(str(exc))
        ran = subprocess.run(plain, capture_output=True, check=False, timeout=30)
        if ran.returncode != 0:
            pytest.skip(f"the sandbox does not run here: {ran.stderr.decode(errors='replace')}")
        check_mission_sandbox(workspace, (data,))
        assert not (workspace / ".ppma-sandbox-probe").exists()
    finally:
        shutil.rmtree(data, ignore_errors=True)


# --- a CLI or an A2A main is untouched while the feature is off (§20 I03) ------------------
#
# A configured deployment is the only place the router exists at all, and it wraps the runtime
# agent. "Off" therefore does not mean the router is absent; it means the router is present and
# must be transparent: the ask reaches the main engine once and as the caller made it
# (delegation), the replay cassette still answers it (cache), and the slot keeps what identifies
# it — a codex session mode and JiuwenSwarm's deployment attestation (#807). "Session" here is the
# slot's saved mode: a conversation session belongs to the Core above this layer, and the tests
# for it are the Core's own.

_MAINS: tuple[tuple[str, EngineUpdate], ...] = (
    ("claude-code", EngineUpdate(kind="claude-code")),
    ("codex", EngineUpdate(kind="codex")),
    (
        "jiuwenswarm-a2a",
        EngineUpdate(
            kind="jiuwenswarm-a2a",
            base_url="https://gateway.example.test",
            a2a_attested=True,
        ),
    ),
)


class _CountingEngine:
    """A stand-in engine for one slot: it answers, and it remembers what it was handed."""

    def __init__(self, label: str) -> None:
        self.label = label
        self.seen: list[AskRequest] = []

    @property
    def name(self) -> str:
        return self.label

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.seen.append(request)
        return AskAnswer(
            text="from the main engine",
            json=None,
            options=None,
            calibrated=False,
            provenance=ModelProvenance(adapter=self.label, model=self.label, at=datetime.now(UTC)),
            usage=Usage(input_tokens=2, output_tokens=1),
        )


def _configured_main(tmp_path: Path, update: EngineUpdate) -> Path:
    """Save ``update`` as the main slot the way the app does, and return the settings path."""
    path = tmp_path / "engine-settings.json"
    EngineManager(path=path, secrets=MemorySecrets()).update("main", update)
    return path


def _stand_in_for(monkeypatch: pytest.MonkeyPatch, engine: _CountingEngine) -> None:
    """Every slot builds the stand-in, as a configured app builds the adapter it saved."""
    monkeypatch.setattr(
        EngineManager,
        "_build",
        lambda self, value, secret: engine if value["kind"] else None,
    )


def _asked() -> AskRequest:
    """One interactive ask, stamped so that no clearance is what this tests."""
    return AskRequest(
        task="converse.reply@media",
        instructions="Answer in one word.",
        question="Which city is the capital of France?",
        shape=TextShape(),
        budget=AskBudget(max_seconds=30),
        sensitivity=frozenset(),
    )


@pytest.mark.parametrize(("kind", "update"), _MAINS)
def test_a_cli_or_a2a_main_answers_unchanged_with_the_feature_off(
    kind: str, update: EngineUpdate, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """I03: the ask is delegated once, as made, and the slot keeps its identity and attestation."""
    settings = _configured_main(tmp_path, update)
    engine = _CountingEngine(kind)
    _stand_in_for(monkeypatch, engine)
    app = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "data",
        engine_secrets=MemorySecrets(),
        engine_settings_path=settings,
    )

    pooled = app.state.core._events._asks._agent
    assert isinstance(pooled, PooledAgent), "the Core's asks share the class-aware pool (#154)"
    tally = pooled._inner
    assert isinstance(tally, TallyAgent)
    assert isinstance(tally._inner, LocalRouterAgent), "the router is in the chain, switched off"

    request = _asked()
    answer = asyncio.run(pooled.ask(request))

    assert len(engine.seen) == 1, "one ask, one engine call: no shadow run and no second leg"
    assert replace(engine.seen[0], budget=request.budget) == request, (
        "routing reworded nothing; only the retry level below it narrows the remaining budget"
    )
    assert (answer.text, answer.provenance.adapter) == ("from the main engine", kind)

    token = (tmp_path / "setup-token").read_text(encoding="ascii").strip()
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1)) as client:
        headers = {"X-PPMA-Setup-Token": token}
        routing = client.get("/_local/routing", headers=headers).json()
        assert routing["settings"]["enabled"] is False, "the shipped default: the feature is off"
        assert routing["local"]["status"] == "not_installed", "and nothing local to route to"
        slot = next(
            view
            for view in client.get("/_local/engines", headers=headers).json()
            if view["slot"] == "main"
        )

    assert slot["kind"] == kind, "the backend the owner chose is still the backend in the slot"
    assert slot["session"] == ("same" if kind == "codex" else None)
    assert slot["a2a_attested"] is (kind == "jiuwenswarm-a2a")
    if kind == "jiuwenswarm-a2a":
        # #807: a delegated agent names its own model, and the feature must not invent one.
        assert slot["model"] is None


@pytest.mark.parametrize(("kind", "update"), _MAINS)
def test_the_replay_cache_still_answers_with_the_feature_off(
    kind: str, update: EngineUpdate, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """I03: the chain records one ask and replays it, so the cache survives the router."""
    settings = _configured_main(tmp_path, update)
    engine = _CountingEngine(kind)
    _stand_in_for(monkeypatch, engine)
    cassette = _cassette(tmp_path)
    request = _asked()

    recorded = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "recorded",
        engine_secrets=MemorySecrets(),
        engine_settings_path=settings,
        inference="record",
        cassette=cassette,
    )
    first = asyncio.run(recorded.state.core._events._asks._agent.ask(request))
    assert (first.text, first.provenance.adapter) == ("from the main engine", f"record:{kind}")
    assert len(engine.seen) == 1
    assert len(json.loads(cassette.read_text(encoding="utf-8"))["records"]) == 1, (
        "one ask in, one record out: the router did not add a call of its own"
    )

    replayed = build(
        "default",
        agent="configured",
        data_dir=tmp_path / "replayed",
        engine_secrets=MemorySecrets(),
        engine_settings_path=settings,
        inference="replay",
        cassette=cassette,
    )
    replaying = replayed.state.core._events._asks._agent
    assert isinstance(replaying, PooledAgent), "the Core's asks share the class-aware pool (#154)"
    tally = replaying._inner
    assert isinstance(tally, TallyAgent)
    assert isinstance(tally._inner, LocalRouterAgent), "the router is in the replay chain too"
    second = asyncio.run(replaying.ask(request))
    assert second.text == first.text
    assert second.provenance.adapter == f"replay:{kind}"
    assert len(engine.seen) == 1, "a replay is answered from the cassette, never from the engine"


def test_the_probe_refuses_a_config_dir_that_reopens_the_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The probe builds the mission's own ``confined`` arguments, an owner-set config dir
    included: one the wall refuses fails at startup, not at every mission (#450 review)."""
    from ppma.bootstrap.wiring import CLAUDE_CONFIG_DIR_ENV, check_mission_sandbox
    from ppma.hyper_agent.adapters.agents._sandbox import SANDBOX_ENV

    monkeypatch.delenv(SANDBOX_ENV, raising=False)  # the conftest turns it off for offline tests
    monkeypatch.setenv(CLAUDE_CONFIG_DIR_ENV, str(Path.home()))

    with pytest.raises(ValueError, match="reopen a private tree"):
        check_mission_sandbox(tmp_path, (), None, CLAUDE_CONFIG_DIR_ENV)


def test_the_rotation_grace_comes_from_the_environment() -> None:
    from datetime import timedelta

    from ppma.bootstrap.wiring import ROTATION_GRACE_ENV, rotation_grace
    from ppma.core.credentials import ROTATION_GRACE

    assert rotation_grace({}) == ROTATION_GRACE == timedelta(minutes=5)
    assert rotation_grace({ROTATION_GRACE_ENV: " 2 "}) == timedelta(seconds=2)
    assert rotation_grace({ROTATION_GRACE_ENV: "0.5"}) == timedelta(milliseconds=500)
    for bad in ("", "soon", "0", "-3", "nan", "inf"):
        assert rotation_grace({ROTATION_GRACE_ENV: bad}) == ROTATION_GRACE


@pytest.mark.anyio
async def test_the_mission_budget_comes_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2239: an owner changes a mission's wall clock without editing source."""
    from ppma.bootstrap.missions import MISSION_SECONDS_ENV

    monkeypatch.setenv(MISSION_SECONDS_ENV, "1200")
    app = build("default", data_dir=tmp_path / "data")
    async with app.router.lifespan_context(app):
        assert app.state.core._wake._commander._mission_seconds == 1200


@pytest.mark.anyio
async def test_a_short_rotation_grace_reaches_the_core(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The conformance runner shortens the grace so the suite can watch it end (#1503)."""
    from datetime import timedelta

    from ppma.bootstrap.wiring import ROTATION_GRACE_ENV
    from ppma_contracts.manifest import AppManifest

    monkeypatch.setenv(ROTATION_GRACE_ENV, "2")
    app = build("default", data_dir=tmp_path / "data")
    async with app.router.lifespan_context(app):
        core = app.state.core
        await core.register_manifest(
            AppManifest(app="notes", version="1.0.0", display_name="Notes")
        )
        await core.issue_app_token("notes", revoke_previous=False)
        issued = await core.issue_app_token("notes", revoke_previous=False)
        assert issued.previous_valid_until is not None
        assert issued.previous_valid_until - issued.issued_at == timedelta(seconds=2)


def test_native_mission_tools_do_not_depend_on_a_code_checkout(tmp_path: Path) -> None:
    """#1466: artifact and repository work use the same native CLI capabilities."""
    from ppma.bootstrap.wiring import mission_agent_for

    factory = mission_agent_for(clock=lambda: datetime.now(UTC), hidden=(), reads=())
    plain = tmp_path / "plain"
    plain.mkdir()
    code = tmp_path / "code"
    (code / "repo" / ".git").mkdir(parents=True)
    for workspace in (plain, code):
        agent: Any = factory(workspace, "sonnet")
        assert agent._tools == ("default",)
        assert agent._cwd == workspace


@pytest.mark.parametrize(("setting", "expected"), [(None, False), ("off", False), ("on", True)])
def test_the_surface_menu_flag_is_off_unless_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setting: str | None, expected: bool
) -> None:
    """#1767: menu-first reading is wired into ``command.decide``, off unless the owner opts in."""
    from ppma.bootstrap import _wire
    from ppma.bootstrap.wiring import SURFACE_MENU_ENV

    if setting is None:
        monkeypatch.delenv(SURFACE_MENU_ENV, raising=False)
    else:
        monkeypatch.setenv(SURFACE_MENU_ENV, setting)
    # ``Wired.core`` is the ``Core`` protocol, which says nothing about the Commander under it.
    core: Any = _wire(tmp_path / "wired").core
    assert core._wake._commander._menu_reading is expected


def test_a_bad_surface_menu_setting_fails_before_serving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mistyped flag must not leave an operator believing the menu reading is on (#1767)."""
    from ppma.bootstrap import _wire
    from ppma.bootstrap.wiring import surface_menu_enabled

    assert surface_menu_enabled({}) is False
    with pytest.raises(ValueError, match="PPMA_SURFACE_MENU must be on or off"):
        surface_menu_enabled({"PPMA_SURFACE_MENU": "yes"})
    monkeypatch.setenv("PPMA_SURFACE_MENU", "yes")
    with pytest.raises(ValueError, match="PPMA_SURFACE_MENU must be on or off"):
        _wire(tmp_path / "wired")


def test_delivery_promotion_reads_one_policy_per_selector(tmp_path: Path) -> None:
    """Activation is per target; an unnamed or mistyped setting never activates (#2211, #2227)."""
    from ppma.bootstrap.wiring import delivery_promotion
    from ppma.common.delivery import PromotionPolicy

    absent = tmp_path / "promotion.json"
    assert delivery_promotion({}, absent) == {}, "nothing activates on its own by default"
    assert delivery_promotion({"PPMA_DELIVERY_PROMOTION": "github=auto, mail=never"}, absent) == {
        "github": PromotionPolicy.AUTO,
        "mail": PromotionPolicy.NEVER,
    }
    with pytest.raises(ValueError, match="must be auto, ask or never"):
        delivery_promotion({"PPMA_DELIVERY_PROMOTION": "github=always"}, absent)
    with pytest.raises(ValueError, match=r"<selector>=<auto\|ask\|never>"):
        delivery_promotion({"PPMA_DELIVERY_PROMOTION": "github"}, absent)


def _saved_promotion(tmp_path: Path, saved: object) -> Path:
    """A ``promotion.json`` holding ``saved`` as its ``promotion`` map, or verbatim text."""
    path = tmp_path / "promotion.json"
    if isinstance(saved, str):
        text = saved
    else:
        text = json.dumps({"schema_version": 1, "promotion": saved})
    path.write_text(text, encoding="utf-8")
    return path


def test_a_saved_promotion_file_names_a_scheme_or_a_whole_target(tmp_path: Path) -> None:
    """The owner can save a coarse rule and a per-target exception beside it (#2227)."""
    from ppma.bootstrap.wiring import delivery_promotion
    from ppma.common.delivery import PromotionPolicy

    saved = _saved_promotion(
        tmp_path, {"github": "ask", "github://Owner/Repo": "auto", "mail": "never"}
    )

    assert delivery_promotion({}, saved) == {
        "github": PromotionPolicy.ASK,
        "github://owner/repo": PromotionPolicy.AUTO,
        "mail": PromotionPolicy.NEVER,
    }


def test_the_environment_wins_for_the_selector_it_names_and_no_more(tmp_path: Path) -> None:
    """An operator's act decides its own selector; a target's rule still beats a scheme's."""
    from ppma.bootstrap.wiring import delivery_promotion
    from ppma.common.delivery import PromotionPolicy

    saved = _saved_promotion(tmp_path, {"github": "never", "github://owner/repo": "auto"})
    environ = {"PPMA_DELIVERY_PROMOTION": "github=ask"}

    assert delivery_promotion(environ, saved) == {
        "github": PromotionPolicy.ASK,
        "github://owner/repo": PromotionPolicy.AUTO,
    }


def test_a_missing_promotion_file_is_nothing_configured(tmp_path: Path) -> None:
    from ppma.bootstrap.wiring import delivery_promotion

    assert delivery_promotion({}, tmp_path / "absent.json") == {}


def test_the_environment_refuses_a_selector_it_names_twice(tmp_path: Path) -> None:
    """An appended entry must not silently decide activation by its position (F3)."""
    from ppma.bootstrap.wiring import delivery_promotion

    with pytest.raises(ValueError, match="names github twice"):
        delivery_promotion(
            {"PPMA_DELIVERY_PROMOTION": "github=ask,github=auto"}, tmp_path / "promotion.json"
        )


def test_an_environment_target_whose_base_reads_as_a_policy_stops_serving(tmp_path: Path) -> None:
    """`?base=auto` is a base, not a policy: the entry names no target, so it fails (F7)."""
    from ppma.bootstrap.wiring import delivery_promotion

    with pytest.raises(ValueError, match="query is name=value"):
        delivery_promotion(
            {"PPMA_DELIVERY_PROMOTION": "github://owner/repo?base=auto"},
            tmp_path / "promotion.json",
        )


def test_a_policy_reads_in_any_case_wherever_it_is_written(tmp_path: Path) -> None:
    """The file and the variable are one setting, so neither may be stricter (F4)."""
    from ppma.bootstrap.wiring import delivery_promotion
    from ppma.common.delivery import PromotionPolicy

    saved = _saved_promotion(tmp_path, {"github": "AUTO", "mail": "Never"})

    assert delivery_promotion({"PPMA_DELIVERY_PROMOTION": "github=ASK"}, saved) == {
        "github": PromotionPolicy.ASK,
        "mail": PromotionPolicy.NEVER,
    }


def test_a_promotion_file_that_is_not_utf8_names_the_file(tmp_path: Path) -> None:
    """A decoding failure is reported like every other unreadable file (F2)."""
    from ppma.bootstrap.wiring import delivery_promotion

    saved = tmp_path / "promotion.json"
    saved.write_bytes(b"\xff\xfe{\x00}\x00")

    with pytest.raises(ValueError, match="cannot be read") as raised:
        delivery_promotion({}, saved)
    assert str(saved) in str(raised.value)


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ('{"schema_version": 1, "promotion": ', "is not a readable promotion file"),
        ('["github"]', "must hold a JSON object"),
        ('{"schema_version": 2, "promotion": {}}', "schema_version must be 1"),
        ('{"schema_version": true, "promotion": {}}', "schema_version must be 1"),
        ('{"schema_version": 1.0, "promotion": {}}', "schema_version must be 1"),
        ('{"promotions": {"github": "auto"}}', "does not know promotions"),
        ('{"schema_version": 1, "promotion": {"github": "alway"}}', "auto, ask or never"),
        ('{"schema_version": 1, "promotion": {"github": true}}', "auto, ask or never"),
        ('{"schema_version": 1, "promotion": {"not a selector!": "auto"}}', "scheme or a target"),
        ('{"schema_version": 1, "promotion": {"github://": "auto"}}', "names no target"),
        (
            '{"schema_version": 1, "promotion": {"github://?base=main": "auto"}}',
            "names no target",
        ),
        (
            '{"schema_version": 1, "promotion": {"://owner/repo": "auto"}}',
            "scheme or a target",
        ),
        (
            '{"schema_version": 1, "promotion": {"two words://owner/repo": "auto"}}',
            "scheme or a target",
        ),
        (
            '{"schema_version": 1, "promotion": {"github:// owner/repo": "auto"}}',
            "holds no space",
        ),
        (
            '{"schema_version": 1, "promotion": {"github://owner/repo?base": "auto"}}',
            "query is name=value",
        ),
        (
            '{"schema_version": 1, "promotion": {"github": "ask", "github": "auto"}}',
            "the same key is written twice",
        ),
        (
            '{"schema_version": 1, "promotion": {"github": "ask", "GitHub": "auto"}}',
            "two promotion rules name one selector",
        ),
        (
            '{"schema_version": 1, "promotion": '
            '{"github://owner/repo": "ask", "GitHub://Owner/Repo": "auto"}}',
            "two promotion rules name one selector",
        ),
    ],
)
def test_a_promotion_file_this_version_cannot_read_stops_serving(
    tmp_path: Path, text: str, match: str
) -> None:
    """A mistyped file must never read as ``ask``: the owner would believe it is automatic."""
    from ppma.bootstrap.wiring import delivery_promotion

    saved = _saved_promotion(tmp_path, text)

    with pytest.raises(ValueError, match=match) as raised:
        delivery_promotion({}, saved)
    assert str(saved) in str(raised.value), "the owner is told which file to fix"


@pytest.mark.anyio
async def test_an_injected_clock_gets_a_clock_waiting_sleeper() -> None:
    """#2306 F9: build(clock=...) without sleep must not leave the scheduler sleeping wall
    time against fake-time delays — the sleeper waits on the injected clock itself."""
    from ppma.bootstrap import _clock_sleeper

    now = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)
    frozen = False

    def clock() -> datetime:
        return now

    sleeper = _clock_sleeper(clock)

    async def wait() -> None:
        await sleeper(60.0)

    waited = asyncio.create_task(wait())
    await asyncio.sleep(0.05)
    assert not waited.done(), "a frozen clock must not let the wait elapse"
    assert frozen is False
    now += timedelta(seconds=61)
    await asyncio.wait_for(waited, timeout=5.0)


def test_the_clock_sleeper_degenerates_to_a_wall_sleep() -> None:
    """With the wall clock the clock sleeper is an ordinary short sleep, so the default
    path (no injected clock) is untouched and a real-clock override keeps wall semantics."""
    from ppma.bootstrap import _clock_sleeper

    async def wait() -> None:
        await _clock_sleeper(lambda: datetime.now(UTC))(0.15)

    started = time.monotonic()
    asyncio.run(wait())
    assert time.monotonic() - started >= 0.15
