"""Composition root: reads configuration and wires adapters to ports (AGENTS.md invariant 6).

The only place in ``ppma`` that imports an ``adapters`` package (``ppma.hyper_agent.adapters``,
``ppma.storage.adapters``) and hands the implementations to the ports (not a component box).
``build(profile)`` wires the selected adapters into a full Core + Runtime, then wraps
them in the contract API with a lifespan that starts and stops the Runtime.

Profiles:

- ``fake`` — deterministic fake inference over in-memory storage (docs/plans/2026-10-09-phase2-
  fake-backend.md); no ``/_demo`` routes.
- ``demo`` — typed memory intake and surface action over SQLite, with declared hand-written
  inference fixtures, optional suite-authored replay, a shared director-controlled clock,
  bounded proposal-only dispatches, and demo operational routes (PPMA#54).
"""

import asyncio
import itertools
import os
import tempfile
import tomllib
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from ppma.api.app import create_app
from ppma.api.auth import DevTokenAuth
from ppma.bootstrap.demo_config import SuiteGuide, load_guide
from ppma.core.calibration import FixedCalibrator
from ppma.core.commit import Committer
from ppma.core.core import EpistemicCore
from ppma.core.deliberation import Deliberation
from ppma.core.expiry import ExpiryPolicy
from ppma.core.gate import Gate
from ppma.core.observations import Observation, Observer, StateObserved
from ppma.core.pipeline import Pipeline
from ppma.core.views import Views
from ppma.hyper_agent.adapters.harnesses.demo import DemoHarness
from ppma.hyper_agent.adapters.harnesses.fake import FakeHarness
from ppma.hyper_agent.adapters.harnesses.llm import LLMHarness
from ppma.hyper_agent.adapters.harnesses.replay import ReplayHarness
from ppma.hyper_agent.adapters.models.demo import DemoInference
from ppma.hyper_agent.adapters.models.demo.fixtures import semantic_key
from ppma.hyper_agent.adapters.models.fake import FakeDecider, FakeGenerator
from ppma.hyper_agent.adapters.models.gate import AttendGate
from ppma.hyper_agent.adapters.models.llm import LLMClient, LLMInference
from ppma.hyper_agent.adapters.models.replay import ReplayDecider, ReplayExtractor, ReplayGenerator
from ppma.hyper_agent.adapters.replay.cassette import CassetteStore
from ppma.hyper_agent.adapters.replay.fixtures import FixtureStore, fixture_request
from ppma.hyper_agent.ports import (
    Decider,
    Extractor,
    Generator,
    Harness,
)
from ppma.missions.sandbox import Sandbox
from ppma.runtime.demo.activity import DemoActivity
from ppma.runtime.demo.clock import LIVE_SETTLE_TIMEOUT_S, SETTLE_TIMEOUT_S, DemoClock
from ppma.runtime.demo.controller import DemoController, Generation
from ppma.runtime.demo.ids import SequentialIds
from ppma.runtime.demo.owed import OwedAnswers
from ppma.runtime.demo.tap import DemoTap
from ppma.runtime.ingress.router import Router
from ppma.runtime.lanes import RetryPolicy
from ppma.runtime.service import Runtime
from ppma.runtime.take import TakeDirectory
from ppma.runtime.timers.activation import Sleeper, default_sleep
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.adapters.sqlite import SqliteEventLedger, SqliteStateStore, max_ulid
from ppma_contracts.ids import new_ulid

_PROFILES = ("fake", "demo")
_INFERENCE_MODES = ("builtin", "llm", "record", "replay")

_LLM_MODES = frozenset({"llm", "record", "replay"})
"""Inference modes answered by the LLM adapter, live or replayed from its cassette."""


def demo_bounded_context(inference_mode: str) -> bool:
    """Whether the demo profile sends bounded per-task context (PPMA#112) for ``inference_mode``.

    The built-in health inference and hand-written fixture packs scan the whole event history, so
    ``builtin`` keeps the full context. The LLM modes send the bounded context; ``replay`` must
    match the recording, whose request keys hash the exact (bounded) context.
    """
    return inference_mode in _LLM_MODES


DEFAULT_LLM_MODEL = "DeepSeek-V4.1-Flash"
"""The default OpenAI-compatible model used at the south ports (shared facts §1)."""

DEFAULT_LLM_TIMEOUT = 300.0
"""Seconds before a chat-completions request is abandoned (``PPMA_LLM_TIMEOUT``)."""

LLM_LANE_RETRY = RetryPolicy(max_attempts=6, base_delay=4.0)
"""Lane backoff for the live LLM demo modes: waits of 4, 8, 16, 32 and 64 s (about two minutes).

A short network drop (the ssh tunnel to the model needs 5-30 s to reconnect) must not exhaust a
lane's retries, so the live modes retry well past the default three attempts (PPMA#200).
"""

DEMO_INBOUND_QUIET = 0.1
"""Wall seconds of inbound silence that close a demo batch and precede a clock move (plan §9)."""


def build_llm_client() -> LLMClient:
    """Build the live LLM client from the environment; ``PPMA_LLM_BASE_URL`` is required.

    Config: ``PPMA_LLM_BASE_URL`` (required), ``PPMA_LLM_API_KEY`` (optional),
    ``PPMA_LLM_MODEL`` (default ``DeepSeek-V4.1-Flash``) and ``PPMA_LLM_TIMEOUT`` (seconds).
    """
    base_url = os.environ.get("PPMA_LLM_BASE_URL")
    if not base_url:
        raise ValueError("PPMA_LLM_BASE_URL is required for --inference llm/record")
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
    guide: SuiteGuide | None = None,
    inference_fixtures: Path | None = None,
    epoch: datetime | None = None,
    generation: int = 0,
    inference_mode: str = "builtin",
    client: LLMClient | None = None,
    cassette: CassetteStore | None = None,
    calibrator: FixedCalibrator | None = None,
    bounded_context: bool = True,
    intake_batch_size: int = 1,
    after_id: str | None = None,
) -> tuple[Runtime, EpistemicCore, Views]:
    """Wire one generation: real Core + Runtime over profile-specific ports and storage.

    ``clock``/``sleep`` are the shared time source (the demo clock for the demo profile); lane
    retry backoff instead uses real wall time (``retry_sleep=default_sleep``), so a transient
    inference failure is never parked on the frozen demo clock. ``observer`` receives commit
    observations (the demo ledger tap) and is ``None`` for fake.
    ``bounded_context`` enables the per-task context selector (PPMA#112); the hand-written demo
    inference scans the whole history, so the demo profile turns it off unless the LLM adapter
    answers (``demo_bounded_context``).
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
    gate = Gate(state)
    inference = DemoInference(clock=clock)
    decider: Decider = inference
    extractor: Extractor = inference
    generator: Generator = inference
    harness: Harness = DemoHarness(clock=clock) if demo else FakeHarness(clock=clock)
    if demo and inference_mode in _LLM_MODES:
        decider, extractor, generator, harness = _llm_ports(clock, inference_mode, client, cassette)
    elif demo and inference_mode == "builtin" and inference_fixtures is not None:
        fixtures = FixtureStore.open(inference_fixtures)
        decider = ReplayDecider(
            fixtures,
            key=lambda request: semantic_key(
                request.task,
                request.state,
                epoch=epoch,
                options=list(request.options),
                question=request.question,
            ),
        )
        extractor = ReplayExtractor(
            fixtures,
            key=lambda content, schema, task: semantic_key(
                task, content, epoch=epoch, schema_name=schema.__name__
            ),
        )
        generator = ReplayGenerator(
            fixtures,
            key=lambda request, method: semantic_key(
                request.task, request.messages[-1].content, epoch=epoch, method=method
            ),
        )
        harness = ReplayHarness(
            fixtures,
            key=lambda envelope: fixture_request(
                task="dispatch.run",
                epoch=epoch,
                trigger={"kind": "dispatch"},
                inputs={
                    "goal": envelope.goal,
                    "context": {item.ref: item.content for item in envelope.context},
                    "tool_scope": list(envelope.tool_scope),
                },
            ),
            clock=clock,
        )
    pipeline = (
        Pipeline(
            state,
            extractor,
            generator,
            decider,
            clock=clock,
            ids=ids,
            suite_guide=guide.content if guide else "",
            guide_path=str(guide.path) if guide else "config",
            bounded_context=bounded_context,
        )
        if demo
        else None
    )
    deliberation_generator: Generator = (
        generator if demo and inference_mode in _LLM_MODES else FakeGenerator(clock=clock)
    )
    deliberation = Deliberation(deliberation_generator, state, gate, ids=ids, pipeline=pipeline)
    core = EpistemicCore(
        deliberation,
        gate,
        calibrator if calibrator is not None else FixedCalibrator(),
        committer,
        ids=ids,
        expiry=ExpiryPolicy(),
        clock=clock,
        horizon=horizon,
    )
    if demo and inference_mode in _LLM_MODES:
        # Until a System-1 model exists (PPMA#91), triage in the LLM modes is a domain-free gate:
        # every app event is attended with no model call (owner decision, PPMA#167). Command
        # scoring stays on the model; `builtin` keeps its own calibrated decider.
        router = Router(AttendGate(clock=clock))
    else:
        router = Router(decider if demo else FakeDecider(clock=clock))
    activity = DemoActivity(sim_clock=clock, wall_clock=_utcnow, state=state) if demo else None
    retry_kwargs: dict[str, Any] = (
        {"retry": LLM_LANE_RETRY} if demo and inference_mode in _LLM_MODES else {}
    )
    runtime = Runtime(
        core,
        router,
        ledger,
        harness,
        Sandbox(sandbox_root),
        clock=clock,
        sleep=sleep,
        retry_sleep=default_sleep,
        state=state if demo else None,
        close=close,
        inbound_quiet=DEMO_INBOUND_QUIET if demo else None,
        intake_batch_size=intake_batch_size if demo else 1,
        parked=parked or (lambda task: False),
        activity=activity,
        **retry_kwargs,
    )
    return runtime, core, Views(state)


def _llm_ports(
    clock: Callable[[], datetime],
    inference_mode: str,
    client: LLMClient | None,
    cassette: CassetteStore | None,
) -> tuple[Decider, Extractor, Generator, Harness]:
    """Wire the LLM ports for the ``llm``/``record``/``replay`` demo inference modes.

    Recordings are keyed by the exact request content: the replay wrappers' default request keys
    hash the port's semantic request fields (including the harness's completion criteria and stop
    conditions) and exclude per-take runtime bindings. A take therefore replays when its inputs
    (epoch, presenter inputs) match the recording. In ``replay`` mode no LLM client is constructed
    and the cassette is the only source.
    """
    if inference_mode == "llm":
        assert client is not None
        inference = LLMInference(client, clock=clock)
        return inference, inference, inference, LLMHarness(client, clock=clock)
    if inference_mode == "record":
        assert client is not None
        assert cassette is not None
        inference = LLMInference(client, clock=clock)
        return (
            ReplayDecider(cassette, inner=inference),
            ReplayExtractor(cassette, inner=inference),
            ReplayGenerator(cassette, inner=inference, source="llm", clock=clock),
            ReplayHarness(cassette, inner=LLMHarness(client, clock=clock), clock=clock),
        )
    assert cassette is not None
    return (
        ReplayDecider(cassette),
        ReplayExtractor(cassette),
        ReplayGenerator(cassette),
        ReplayHarness(cassette, clock=clock),
    )


def _build_fake(sandbox_root: Path) -> FastAPI:
    runtime, core, views = _wire(sandbox_root)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await runtime.start()
        try:
            yield
        finally:
            await runtime.stop()

    return create_app(runtime, views, core, auth=DevTokenAuth(), lifespan=lifespan)


def _build_demo(
    sandbox_root: Path | None,
    guide: SuiteGuide | None,
    inference_fixtures: Path | None,
    fixture_epoch: datetime,
    inference_mode: str = "builtin",
    client: LLMClient | None = None,
    cassette: CassetteStore | None = None,
    calibrator: FixedCalibrator | None = None,
    settle_timeout: float = SETTLE_TIMEOUT_S,
    intake_batch_size: int = 1,
    take: TakeDirectory | None = None,
    resume_start: datetime | None = None,
) -> FastAPI:
    # The first take of a process is generation 0; each reset builds the next (ids stay unique).
    generations = itertools.count()
    first = True
    high_water: str | None = None

    def factory(epoch: str, clock: DemoClock, tap: DemoTap) -> Generation:
        nonlocal first, high_water
        if take is None:
            assert sandbox_root is not None
            root, after_id = sandbox_root / epoch, None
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
        runtime, core, views = _wire(
            root,
            clock=clock.now,
            horizon=clock.horizon,
            parked=clock.parked,
            sleep=clock.sleep,
            observer=observe,
            demo=True,
            guide=guide,
            inference_fixtures=inference_fixtures,
            epoch=fixture_epoch,
            generation=next(generations),
            inference_mode=inference_mode,
            client=client,
            cassette=cassette,
            calibrator=calibrator,
            bounded_context=demo_bounded_context(inference_mode),
            intake_batch_size=intake_batch_size,
            after_id=after_id,
        )

        runtime.attach_owed(owed)
        clock.bind(runtime.busy, lead_in=DEMO_INBOUND_QUIET, drain_scope=runtime.draining)
        activity = runtime.activity
        assert activity is not None
        first = False
        return Generation(
            epoch=epoch,
            clock=clock,
            runtime=runtime,
            core=core,
            views=views,
            tap=tap,
            activity=activity,
        )

    controller = DemoController(
        factory,
        start=fixture_epoch + timedelta(hours=6),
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
        auth=DevTokenAuth(),
        lifespan=lifespan,
        demo=controller,
    )


def build(
    profile: str = "fake",
    *,
    sandbox_root: Path | None = None,
    suite_guide: Path | None = None,
    inference_fixtures: Path | None = None,
    demo_epoch: date | None = None,
    inference: str = "builtin",
    cassette: Path | None = None,
    calibration: Path | None = None,
    settle_timeout: float | None = None,
    intake_batch_size: int | None = None,
    take_dir: Path | None = None,
    resume: bool = False,
) -> FastAPI:
    """Wire the requested profile into a ready-to-serve FastAPI app.

    ``sandbox_root`` defaults to a fresh temp directory; dispatch workspaces are created under it
    on demand. ``inference``/``cassette``/``calibration`` apply to the ``demo`` profile only;
    ``fake`` is unchanged. ``settle_timeout`` (demo only) bounds a clock move's settle wait; the
    default is 5 s for ``builtin``/``replay`` and 600 s for ``llm``/``record``.
    ``intake_batch_size`` (demo only) groups held events into one ``memory.interpret`` call; it
    defaults to 1 for the built-in fixtures and 25 for ``llm``/``record``/``replay`` (PPMA#168).
    ``take_dir``/``resume`` (demo only) put the take in a fixed directory that survives a restart
    and can be reopened with ``resume`` (PPMA#227).
    """
    if profile not in _PROFILES:
        raise ValueError(f"unknown profile {profile!r}; known profiles: {', '.join(_PROFILES)}")
    if inference not in _INFERENCE_MODES:
        raise ValueError(f"unknown inference {inference!r}; known: {', '.join(_INFERENCE_MODES)}")
    if inference != "builtin" and inference_fixtures is not None:
        raise ValueError(
            "hand-written inference fixtures cannot be combined with a live/replay mode"
        )
    if (take_dir is not None or resume) and profile != "demo":
        raise ValueError("take_dir and resume apply to the demo profile only")
    if resume and take_dir is None:
        raise ValueError("resume requires a take_dir")
    if inference in {"record", "replay"} and cassette is None:
        raise ValueError("record/replay inference requires a cassette path")
    if settle_timeout is None:
        settle_timeout = (
            LIVE_SETTLE_TIMEOUT_S if inference in {"llm", "record"} else SETTLE_TIMEOUT_S
        )
    if settle_timeout <= 0:
        raise ValueError(f"settle_timeout must be greater than 0 seconds, got {settle_timeout!r}")
    if intake_batch_size is None:
        # The LLM path makes one memory.interpret call per batch (PPMA#168); the built-in
        # fixtures scan the whole history and stay one event at a time.
        intake_batch_size = 25 if inference in _LLM_MODES else 1
    if intake_batch_size < 1:
        raise ValueError(f"intake_batch_size must be at least 1, got {intake_batch_size!r}")

    if profile != "demo":
        sandbox_root = sandbox_root or Path(tempfile.mkdtemp(prefix="ppma-sandbox-"))
        sandbox_root.mkdir(parents=True, exist_ok=True)
        return _build_fake(sandbox_root)

    take = TakeDirectory(take_dir) if take_dir is not None else None
    resume_start = take.prepare(resume=resume) if take is not None else None
    if sandbox_root is None and take is None:
        sandbox_root = Path(tempfile.mkdtemp(prefix="ppma-sandbox-"))
    if sandbox_root is not None:
        sandbox_root.mkdir(parents=True, exist_ok=True)

    client = build_llm_client() if inference in {"llm", "record"} else None
    store: CassetteStore | None = None
    if inference == "record":
        assert cassette is not None
        store = CassetteStore.open(cassette, mode="record")
    elif inference == "replay":
        assert cassette is not None
        store = CassetteStore.open(cassette, mode="replay")
    calibrator = load_calibration(calibration) if calibration is not None else None
    return _build_demo(
        sandbox_root,
        load_guide(suite_guide),
        inference_fixtures,
        datetime.combine(demo_epoch or date(2026, 10, 13), time(), UTC),
        inference,
        client,
        store,
        calibrator,
        settle_timeout,
        intake_batch_size,
        take=take,
        resume_start=resume_start,
    )
