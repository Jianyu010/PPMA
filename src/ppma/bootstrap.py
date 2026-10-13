"""Composition root: reads configuration and wires adapters to ports (AGENTS.md invariant 6).

The only place in ``ppma`` (besides ``ppma.adapters`` itself) that may import ``ppma.adapters``.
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
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from ppma.adapters.fixtures import FixtureStore, fixture_request
from ppma.adapters.harnesses.demo import DemoHarness
from ppma.adapters.harnesses.fake import FakeHarness
from ppma.adapters.harnesses.replay import ReplayHarness
from ppma.adapters.models._demo_fixtures import semantic_key
from ppma.adapters.models.demo import DemoInference
from ppma.adapters.models.fake import FakeDecider, FakeGenerator
from ppma.adapters.models.replay import ReplayDecider, ReplayExtractor, ReplayGenerator
from ppma.adapters.storage.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.adapters.storage.sqlite import SqliteEventLedger, SqliteStateStore
from ppma.agents.sandbox import Sandbox
from ppma.api.app import create_app
from ppma.api.auth import DevTokenAuth
from ppma.demo_config import SuiteGuide, load_guide
from ppma.epistemic.calibration import FixedCalibrator
from ppma.epistemic.commit import Committer
from ppma.epistemic.core import EpistemicCore
from ppma.epistemic.deliberation import Deliberation
from ppma.epistemic.expiry import ExpiryPolicy
from ppma.epistemic.gate import Gate
from ppma.epistemic.observations import Observation, Observer, StateObserved
from ppma.epistemic.pipeline import Pipeline
from ppma.epistemic.views import Views
from ppma.gateway import Decider, Extractor, Generator, Harness
from ppma.runtime.activation import Sleeper, default_sleep
from ppma.runtime.demo import DemoController, Generation
from ppma.runtime.demo_activity import DemoActivity
from ppma.runtime.demo_clock import DemoClock
from ppma.runtime.demo_ids import SequentialIds
from ppma.runtime.demo_tap import DemoTap
from ppma.runtime.router import Router
from ppma.runtime.service import Runtime
from ppma_contracts.ids import new_ulid

_PROFILES = ("fake", "demo")

DEMO_INBOUND_QUIET = 0.1
"""Wall seconds of inbound silence that close a demo batch and precede a clock move (plan §9)."""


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
    bounded_context: bool = True,
) -> tuple[Runtime, EpistemicCore, Views]:
    """Wire one generation: real Core + Runtime over profile-specific ports and storage.

    ``clock``/``sleep`` are the shared time source (the demo clock for the demo profile);
    ``observer`` receives commit observations (the demo ledger tap) and is ``None`` for fake.
    ``bounded_context`` enables the per-task context selector (PPMA#112); the hand-written demo
    inference scans the whole history, so the demo profile turns it off (see its factory).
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
    ids: Callable[[], str] = SequentialIds(clock, generation=generation) if demo else new_ulid
    committer = Committer(ledger, state, clock=clock, observe=observer, ids=ids)
    gate = Gate(state)
    inference = DemoInference(clock=clock)
    decider: Decider = inference
    extractor: Extractor = inference
    generator: Generator = inference
    harness: Harness = DemoHarness(clock=clock) if demo else FakeHarness(clock=clock)
    if demo and inference_fixtures is not None:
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
    deliberation = Deliberation(FakeGenerator(clock=clock), state, gate, ids=ids, pipeline=pipeline)
    core = EpistemicCore(
        deliberation,
        gate,
        FixedCalibrator(),
        committer,
        ids=ids,
        expiry=ExpiryPolicy(),
        clock=clock,
        horizon=horizon,
    )
    router = Router(decider if demo else FakeDecider(clock=clock))
    activity = DemoActivity(sim_clock=clock, wall_clock=_utcnow, state=state) if demo else None
    runtime = Runtime(
        core,
        router,
        ledger,
        harness,
        Sandbox(sandbox_root),
        clock=clock,
        sleep=sleep,
        state=state if demo else None,
        close=close,
        inbound_quiet=DEMO_INBOUND_QUIET if demo else None,
        parked=parked or (lambda task: False),
        activity=activity,
    )
    return runtime, core, Views(state)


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
    sandbox_root: Path,
    guide: SuiteGuide | None,
    inference_fixtures: Path | None,
    fixture_epoch: datetime,
) -> FastAPI:
    # The first take of a process is generation 0; each reset builds the next (ids stay unique).
    generations = itertools.count()

    def factory(epoch: str, clock: DemoClock, tap: DemoTap) -> Generation:
        def observe(observation: Observation) -> None:
            if not isinstance(observation, StateObserved) or observation.space != "_ppma":
                clock.seal()
            tap.observe(observation)

        (sandbox_root / epoch).mkdir(parents=True, exist_ok=True)
        runtime, core, views = _wire(
            sandbox_root / epoch,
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
            # The built-in (and replay) health inference scans the whole event history, so it
            # needs the full context; a real-inference wiring keeps the bounded default.
            bounded_context=False,
        )
        clock.bind(runtime.busy, lead_in=DEMO_INBOUND_QUIET)
        activity = runtime.activity
        assert activity is not None
        return Generation(
            epoch=epoch,
            clock=clock,
            runtime=runtime,
            core=core,
            views=views,
            tap=tap,
            activity=activity,
        )

    controller = DemoController(factory, start=fixture_epoch + timedelta(hours=6))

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
) -> FastAPI:
    """Wire the requested profile into a ready-to-serve FastAPI app.

    ``sandbox_root`` defaults to a fresh temp directory; dispatch workspaces are created under it
    on demand.
    """
    if profile not in _PROFILES:
        raise ValueError(f"unknown profile {profile!r}; known profiles: {', '.join(_PROFILES)}")

    if sandbox_root is None:
        sandbox_root = Path(tempfile.mkdtemp(prefix="ppma-sandbox-"))
    sandbox_root.mkdir(parents=True, exist_ok=True)

    return (
        _build_demo(
            sandbox_root,
            load_guide(suite_guide),
            inference_fixtures,
            datetime.combine(demo_epoch or date(2026, 10, 13), time(), UTC),
        )
        if profile == "demo"
        else _build_fake(sandbox_root)
    )
