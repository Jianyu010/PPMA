"""Composition root: reads configuration and wires adapters to ports (AGENTS.md invariant 6).

The only place in ``ppma`` that imports an ``adapters`` package (``ppma.hyper_agent.adapters``,
``ppma.storage.adapters``) and hands the implementations to the ports (not a component box).
``build(profile)`` wires the Epistemic Core v0 and the Runtime over the selected agent and
storage, then wraps them in the contract API with a lifespan that starts and stops the Runtime.

Profiles:

- ``fake`` — the Core on the fake agent over in-memory storage
  (docs/plans/2026-10-09-phase2-fake-backend.md); no ``/_demo`` routes.
- ``demo`` — the same Core over SQLite with a shared director-controlled clock, bounded
  proposal-only dispatches, the suite guide as a plug-in and demo operational routes (PPMA#54);
  ``--agent`` picks the agent, ``--inference record|replay`` wraps it in a cassette.

Every agent is wrapped in a ``TallyAgent``, so ``/_demo/status`` reports the take's live calls
against its cassette hits; startup logs the inference mode and the cassette's record count.
"""

import asyncio
import itertools
import logging
import os
import tempfile
import tomllib
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from ppma.api.app import create_app
from ppma.api.auth import Authenticator, DevTokenAuth, StrictAuth, owner_token
from ppma.bootstrap.demo_config import load_guide
from ppma.bootstrap.wiring import (
    AGENTS,
    build_agent,
    is_live,
    load_plugin_dir,
    wire_core,
)
from ppma.core.calibration import FixedCalibrator
from ppma.core.commit import Committer
from ppma.core.core import Core
from ppma.core.facade import PluginSeed
from ppma.core.observations import Observation, Observer, StateObserved
from ppma.core.views import Views
from ppma.hyper_agent.adapters.agents.llm_client import LLMClient
from ppma.hyper_agent.adapters.agents.tally import TallyAgent
from ppma.hyper_agent.adapters.replay.cassette import CassetteStore
from ppma.hyper_agent.ports.ask import Agent
from ppma.missions.sandbox import Sandbox
from ppma.runtime.demo.activity import DemoActivity
from ppma.runtime.demo.clock import SETTLE_TIMEOUT_S, DemoClock
from ppma.runtime.demo.controller import DemoController, Generation
from ppma.runtime.demo.ids import SequentialIds
from ppma.runtime.demo.owed import OwedAnswers
from ppma.runtime.demo.tap import DemoTap
from ppma.runtime.lanes import DEFAULT_RETRY, RetryPolicy
from ppma.runtime.service import Runtime
from ppma.runtime.take import TakeDirectory
from ppma.runtime.timers.activation import Sleeper, default_sleep
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.adapters.sqlite import SqliteEventLedger, SqliteStateStore, max_ulid
from ppma_contracts.ids import new_ulid

logger = logging.getLogger(__name__)

_PROFILES = ("fake", "demo")
AUTH_MODES = ("dev", "strict")
"""``--auth``: dev accepts any token as the owner and every app; strict is ADR-0030."""
INFERENCE_MODES = ("live", "record", "replay")
"""``--inference``: live agent calls, or a live agent recorded into / replayed from a cassette."""

DEFAULT_LLM_MODEL = "DeepSeek-V4.1-Flash"
"""The default OpenAI-compatible model behind ``--agent openai`` (shared facts §1)."""

DEFAULT_LLM_TIMEOUT = 300.0
"""Seconds before a chat-completions request is abandoned (``PPMA_LLM_TIMEOUT``)."""

LLM_LANE_RETRY = RetryPolicy(max_attempts=6, base_delay=4.0)
"""Lane backoff with a live agent: waits of 4, 8, 16, 32 and 64 s (about two minutes).

A short network drop (the ssh tunnel to the model needs 5-30 s to reconnect) must not exhaust a
lane's retries, so the live modes retry well past the default three attempts (PPMA#200).
"""

V0_LIVE_SETTLE_TIMEOUT_S = 1800.0
"""Settle bound of a demo clock move with a live agent (plan §9.2)."""

V0_LIVE_MAX_HOLD_S = 600.0
"""How long the demo sequencer may hold a message under a live agent before forcing it."""

DEFAULT_MAX_HOLD_S = 60.0
"""How long the demo sequencer may hold a message under the fake or a replayed agent."""

DEMO_INBOUND_QUIET = 0.1
"""Wall seconds of inbound silence that close a demo batch and precede a clock move (plan §9)."""


def build_llm_client() -> LLMClient:
    """Build the live LLM client from the environment; ``PPMA_LLM_BASE_URL`` is required.

    Config: ``PPMA_LLM_BASE_URL`` (required), ``PPMA_LLM_API_KEY`` (optional),
    ``PPMA_LLM_MODEL`` (default ``DeepSeek-V4.1-Flash``) and ``PPMA_LLM_TIMEOUT`` (seconds).
    """
    base_url = os.environ.get("PPMA_LLM_BASE_URL")
    if not base_url:
        raise ValueError("PPMA_LLM_BASE_URL is required for --agent openai")
    return LLMClient(
        base_url=base_url,
        model=os.environ.get("PPMA_LLM_MODEL", DEFAULT_LLM_MODEL),
        api_key=os.environ.get("PPMA_LLM_API_KEY") or None,
        timeout=_llm_timeout(),
    )


def _llm_timeout() -> float:
    raw = os.environ.get("PPMA_LLM_TIMEOUT")
    if raw is None:
        return DEFAULT_LLM_TIMEOUT
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"PPMA_LLM_TIMEOUT must be a number of seconds, got {raw!r}") from exc


def load_calibration(path: Path) -> FixedCalibrator:
    """Load a TOML calibration: ``default = <float>`` and a ``[per_type]`` table (demo only).

    Every value must lie in [0, 1] or startup fails (``FixedCalibrator`` enforces it).
    """
    try:
        with path.open("rb") as handle:
            document = tomllib.load(handle)
    except OSError as exc:
        raise ValueError(f"cannot read calibration file {path}: {exc}") from exc
    default = document.get("default", 0.5)
    per_type = document.get("per_type", {})
    if isinstance(default, bool) or not isinstance(default, (int, float)):
        raise ValueError("calibration `default` must be a number")
    if not isinstance(per_type, dict):
        raise ValueError("calibration `per_type` must be a table of numbers")
    values: dict[str, float] = {}
    for key, value in per_type.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"calibration value for {key!r} must be a number")
        values[str(key)] = float(value)
    return FixedCalibrator(default=float(default), per_type=values)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _wire(
    sandbox_root: Path,
    *,
    clock: Callable[[], datetime] = _utcnow,
    horizon: Callable[[], datetime] | None = None,
    parked: Callable[[asyncio.Task[Any]], bool] | None = None,
    sleep: Sleeper = default_sleep,
    observer: Observer | None = None,
    demo: bool = False,
    generation: int = 0,
    after_id: str | None = None,
    agent: Agent | None = None,
    calibrator: FixedCalibrator | None = None,
    plugins: Sequence[PluginSeed] = (),
    live: bool = False,
    inbound_max_hold: float = DEFAULT_MAX_HOLD_S,
) -> tuple[Runtime, Core, Views]:
    """Wire one generation: the Core, its views and harness, and a Runtime over the stores.

    ``clock``/``sleep`` are the shared time source (the demo clock for the demo profile); lane
    retry backoff instead uses real wall time (``retry_sleep=default_sleep``), so a transient
    inference failure is never parked on the frozen demo clock. ``observer`` receives commit
    observations (the demo ledger tap) and is ``None`` for fake. ``agent`` answers every model
    question (plan 2026-10-16 §9.2); a missing one is the fake agent. The plug-in seeds are the
    Core's: it registers them on every start (``Core.start``). The scheduler is on in every
    profile (plans, ``until`` checks and command expiries are committed timers).
    """
    ledger: InMemoryEventLedger | SqliteEventLedger
    state: InMemoryStateStore | SqliteStateStore
    close: tuple[Callable[[], Awaitable[None]], ...] = ()
    if demo:
        sqlite_ledger = SqliteEventLedger(sandbox_root / "take.sqlite", clock=clock)
        sqlite_state = SqliteStateStore(sandbox_root / "take.sqlite", clock=clock)
        ledger, state = sqlite_ledger, sqlite_state
        close = (sqlite_ledger.close, sqlite_state.close)
    else:
        ledger = InMemoryEventLedger(clock=clock)
        state = InMemoryStateStore(clock=clock)
    ids: Callable[[], str] = (
        SequentialIds(clock, generation=generation, after=after_id) if demo else new_ulid
    )
    committer = Committer(ledger, state, clock=clock, observe=observer, ids=ids)
    wired = wire_core(
        committer,
        state,
        ledger,
        agent if agent is not None else build_agent("fake", clock=clock),
        calibrator=calibrator if calibrator is not None else FixedCalibrator(),
        clock=clock,
        ids=ids,
        horizon=horizon,
        plugins=plugins,
    )
    activity = (
        DemoActivity(
            sim_clock=clock,
            wall_clock=_utcnow,
            state=state,
            inference=agent.snapshot if isinstance(agent, TallyAgent) else None,
        )
        if demo
        else None
    )
    runtime = Runtime(
        wired.core,
        wired.router,
        ledger,
        wired.harness,
        Sandbox(sandbox_root),
        clock=clock,
        sleep=sleep,
        retry_sleep=default_sleep,
        state=state,
        recovery_spaces=("demo",) if demo else (),
        close=close,
        inbound_quiet=DEMO_INBOUND_QUIET if demo else None,
        inbound_max_hold=inbound_max_hold,
        parked=parked or (lambda task: False),
        activity=activity,
        retry=LLM_LANE_RETRY if live else DEFAULT_RETRY,
    )
    return runtime, wired.core, wired.views


def _build_fake(
    sandbox_root: Path,
    *,
    agent: Agent | None = None,
    plugins: Sequence[PluginSeed] = (),
    auth: Authenticator | None = None,
) -> FastAPI:
    runtime, built_core, views = _wire(sandbox_root, agent=agent, plugins=plugins)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await runtime.start()
        try:
            yield
        finally:
            await runtime.stop()

    return create_app(runtime, views, built_core, auth=auth or DevTokenAuth(), lifespan=lifespan)


def _build_demo(
    sandbox_root: Path | None,
    epoch: datetime,
    *,
    calibrator: FixedCalibrator | None = None,
    settle_timeout: float = SETTLE_TIMEOUT_S,
    take: TakeDirectory | None = None,
    resume_start: datetime | None = None,
    agent_factory: Callable[[Callable[[], datetime]], Agent] | None = None,
    plugins: Sequence[PluginSeed] = (),
    live: bool = False,
    inbound_max_hold: float = DEFAULT_MAX_HOLD_S,
    auth: Authenticator | None = None,
) -> FastAPI:
    # The first take of a process is generation 0; each reset builds the next (ids stay unique).
    # ``agent_factory`` builds the agent per generation on that generation's clock: the
    # Commander's deadlines are simulated time, so the agent must measure them with the same clock.
    generations = itertools.count()
    first = True
    high_water: str | None = None

    def factory(epoch_id: str, clock: DemoClock, tap: DemoTap) -> Generation:
        nonlocal first, high_water
        if take is None:
            assert sandbox_root is not None
            root, after_id = sandbox_root / epoch_id, None
        else:
            # Read the store's high-water mark *before* clearing: every generation over the take
            # dir (resume or reset) must issue ids that sort after every id an earlier take — in
            # this or a previous process — already issued, so an app's at-most-once command dedupe
            # never discards a new command (PPMA#227).
            stored = max_ulid(take.store)
            if not first:
                take.clear()
            if stored is not None and (high_water is None or stored > high_water):
                high_water = stored
            root, after_id = take.path, high_water
        root.mkdir(parents=True, exist_ok=True)

        def observe(observation: Observation) -> None:
            if not isinstance(observation, StateObserved) or observation.space != "_ppma":
                clock.seal()
            owed.observe(observation)
            tap.observe(observation)

        owed = OwedAnswers(clock.answer_horizon, lambda: runtime.delivery.listening)
        runtime, built_core, views = _wire(
            root,
            clock=clock.now,
            horizon=clock.horizon,
            parked=clock.parked,
            sleep=clock.sleep,
            observer=observe,
            demo=True,
            generation=next(generations),
            after_id=after_id,
            agent=agent_factory(clock.now) if agent_factory is not None else None,
            calibrator=calibrator,
            plugins=plugins,
            live=live,
            inbound_max_hold=inbound_max_hold,
        )

        runtime.attach_owed(owed)
        clock.bind(runtime.busy, lead_in=DEMO_INBOUND_QUIET, drain_scope=runtime.draining)
        activity = runtime.activity
        assert activity is not None
        first = False
        return Generation(
            epoch=epoch_id,
            clock=clock,
            runtime=runtime,
            core=built_core,
            views=views,
            tap=tap,
            activity=activity,
        )

    controller = DemoController(
        factory,
        start=epoch + timedelta(hours=6),
        settle_timeout=settle_timeout,
        resume_start=resume_start,
        write_clock=take.write_clock if take is not None else None,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await controller.start()
        try:
            yield
        finally:
            await controller.stop()

    built = controller.current
    return create_app(
        built.runtime,
        built.views,
        built.core,
        auth=auth or DevTokenAuth(),
        lifespan=lifespan,
        demo=controller,
    )


def _open_cassette(inference: str, path: Path | None, *, reuse: bool) -> CassetteStore | None:
    """Open the cassette ``inference`` needs: none for ``live``, a fresh one for ``record``.

    A guaranteed-live take is the default (PPMA#324): ``record`` refuses a cassette that already
    holds records unless ``reuse`` says to answer repeated questions from it. ``replay`` refuses a
    missing cassette, which would only miss.
    """
    if inference == "live":
        return None
    if path is None:
        raise ValueError("record/replay inference requires a cassette path")
    if inference == "replay":
        if not path.is_file():
            raise ValueError(f"replay cassette {path} does not exist")
        return CassetteStore.open(path, mode="replay")
    store = CassetteStore.open(path, mode="record")
    if len(store) and not reuse:
        raise ValueError(
            f"record cassette {path} already holds {len(store)} records, which a take would "
            "reuse instead of asking the model; record into a new file, or pass cassette_reuse "
            "(--cassette-reuse) to reuse them (each reuse is reported as a hit)"
        )
    return store


def build(
    profile: str = "fake",
    *,
    sandbox_root: Path | None = None,
    suite_guide: Path | None = None,
    demo_epoch: date | None = None,
    inference: str = "live",
    cassette: Path | None = None,
    calibration: Path | None = None,
    settle_timeout: float | None = None,
    take_dir: Path | None = None,
    resume: bool = False,
    agent: str = "fake",
    agent_model: str | None = None,
    plugins: Path | None = None,
    agent_instance: Agent | None = None,
    cassette_reuse: bool = False,
    auth: str = "dev",
) -> FastAPI:
    """Wire the requested profile into a ready-to-serve FastAPI app.

    ``agent`` (``fake``, ``claude-code``, ``openai``; ``agent_model`` for ``claude-code``)
    answers every model question; ``agent_instance`` is an already-built agent (tests).
    ``inference`` ``record``/``replay`` wrap the agent in the ``cassette``: ``record`` starts a
    fresh cassette, so every answer of the first take is live (a cassette that already holds
    records is refused unless ``cassette_reuse``, whose hits are then marked and counted). The
    cassette spans every take of the run, so after ``/_demo/reset`` a question recorded earlier is
    a marked, counted hit. ``replay`` needs an existing cassette. ``plugins`` is a
    directory of suite plug-ins registered at startup and ``suite_guide`` (demo only) seeds the
    guide plug-in. ``sandbox_root`` defaults to a fresh temp directory; dispatch workspaces are
    created under it on demand. ``calibration`` (demo only) loads the suite's calibrated
    confidence TOML. ``settle_timeout`` (demo only) bounds a clock move's settle wait: 5 s by
    default, 1800 s with a live agent; a value given explicitly is kept as it is.
    ``take_dir``/``resume`` (demo only) put the take in a fixed directory that survives a restart
    and can be reopened with ``resume`` (PPMA#227). ``auth`` is ``dev`` (any token) or ``strict``
    (ADR-0030: the owner token from ``ppma.api.auth.owner_token`` and minted app tokens).
    """
    if auth not in AUTH_MODES:
        raise ValueError(f"unknown auth {auth!r}; known: {', '.join(AUTH_MODES)}")
    authenticator: Authenticator = StrictAuth(owner_token()) if auth == "strict" else DevTokenAuth()
    if auth == "strict" and profile == "fake":
        logger.warning(
            "--auth strict over the fake profile's in-memory store: manifests and app tokens "
            "are lost when PPMA stops; re-register and re-mint every app after a restart"
        )
    if agent not in AGENTS:
        raise ValueError(f"unknown agent {agent!r}; known: {', '.join(AGENTS)}")
    if profile not in _PROFILES:
        raise ValueError(f"unknown profile {profile!r}; known profiles: {', '.join(_PROFILES)}")
    if inference not in INFERENCE_MODES:
        raise ValueError(f"unknown inference {inference!r}; known: {', '.join(INFERENCE_MODES)}")
    if (take_dir is not None or resume) and profile != "demo":
        raise ValueError("take_dir and resume apply to the demo profile only")
    if resume and take_dir is None:
        raise ValueError("resume requires a take_dir")
    if inference in {"record", "replay"} and cassette is None:
        raise ValueError("record/replay inference requires a cassette path")
    live = is_live(agent, inference)
    if settle_timeout is None:
        settle_timeout = V0_LIVE_SETTLE_TIMEOUT_S if live else SETTLE_TIMEOUT_S
    if settle_timeout <= 0:
        raise ValueError(f"settle_timeout must be greater than 0 seconds, got {settle_timeout!r}")

    plugin_files = list(load_plugin_dir(plugins)) if plugins is not None else []
    if suite_guide is not None:
        # The suite guide is plug-in text (spec §12): the same flag seeds it.
        loaded_guide = load_guide(suite_guide)
        if loaded_guide is not None:
            plugin_files.append(
                PluginSeed(
                    kind="guide",
                    name="guide",
                    body={"text": loaded_guide.content},
                    registered_by="config",
                )
            )
    store = _open_cassette(inference, cassette, reuse=cassette_reuse)
    logger.info(
        "inference: mode=%s agent=%s cassette=%s records=%s",
        inference,
        "handed-in" if agent_instance is not None else agent,
        store.path if store is not None else "-",
        len(store) if store is not None else "-",
    )
    client = build_llm_client() if agent == "openai" and inference != "replay" else None

    def agent_factory(clock: Callable[[], datetime]) -> Agent:
        # An agent handed in (tests) brings its own clock; a built one takes the caller's.
        inner = agent_instance or build_agent(
            agent,
            clock=clock,
            model=agent_model,
            client=client,
            cassette=store,
            inference_mode=inference,
        )
        return TallyAgent(inner, mode=inference, cassette=store)

    if profile != "demo":
        sandbox_root = sandbox_root or Path(tempfile.mkdtemp(prefix="ppma-sandbox-"))
        sandbox_root.mkdir(parents=True, exist_ok=True)
        return _build_fake(
            sandbox_root, agent=agent_factory(_utcnow), plugins=plugin_files, auth=authenticator
        )

    take = TakeDirectory(take_dir) if take_dir is not None else None
    resume_start = take.prepare(resume=resume) if take is not None else None
    if sandbox_root is None and take is None:
        sandbox_root = Path(tempfile.mkdtemp(prefix="ppma-sandbox-"))
    if sandbox_root is not None:
        sandbox_root.mkdir(parents=True, exist_ok=True)
    return _build_demo(
        sandbox_root,
        datetime.combine(demo_epoch or date(2026, 10, 13), time(), UTC),
        calibrator=load_calibration(calibration) if calibration is not None else None,
        settle_timeout=settle_timeout,
        take=take,
        resume_start=resume_start,
        agent_factory=agent_factory,
        plugins=plugin_files,
        live=live,
        inbound_max_hold=V0_LIVE_MAX_HOLD_S if live else DEFAULT_MAX_HOLD_S,
        auth=authenticator,
    )
