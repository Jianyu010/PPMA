"""Composition root: reads configuration and wires adapters to ports (AGENTS.md invariant 6).

The only place in ``ppma`` (besides ``ppma.adapters`` itself) that may import ``ppma.adapters``.
``build(profile)`` wires fake adapters and in-memory stores into a full Core + Runtime, then wraps
them in the contract API with a lifespan that starts and stops the Runtime.

Profiles:

- ``fake`` — deterministic fake inference over in-memory storage (docs/plans/2026-10-09-phase2-
  fake-backend.md); no ``/_demo`` routes.
- ``demo`` — the same real pipeline on fake inference, but with a shared, director-controlled
  :class:`~ppma.runtime.demo_clock.DemoClock`, a ledger tap and demo-only operational routes
  (PPMA#54). Scenario reasoning is still the fake rule set.
"""

import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI

from ppma.adapters.harnesses.fake import FakeHarness
from ppma.adapters.models.fake import FakeDecider, FakeGenerator
from ppma.adapters.storage.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.agents.sandbox import Sandbox
from ppma.api.app import create_app
from ppma.api.auth import DevTokenAuth
from ppma.epistemic.calibration import FixedCalibrator
from ppma.epistemic.commit import Committer
from ppma.epistemic.core import EpistemicCore
from ppma.epistemic.deliberation import Deliberation
from ppma.epistemic.expiry import ExpiryPolicy
from ppma.epistemic.gate import Gate
from ppma.epistemic.observations import Observation, Observer
from ppma.epistemic.views import Views
from ppma.runtime.activation import Sleeper, default_sleep
from ppma.runtime.demo import DemoController, Generation
from ppma.runtime.demo_clock import DemoClock
from ppma.runtime.demo_tap import DemoTap
from ppma.runtime.router import Router
from ppma.runtime.service import Runtime

_PROFILES = ("fake", "demo")


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _wire(
    sandbox_root: Path,
    *,
    clock: Callable[[], datetime] = _utcnow,
    sleep: Sleeper = default_sleep,
    observer: Observer | None = None,
) -> tuple[Runtime, EpistemicCore, Views]:
    """Wire one generation: real Core + Runtime over fresh in-memory stores and fake adapters.

    ``clock``/``sleep`` are the shared time source (the demo clock for the demo profile);
    ``observer`` receives commit observations (the demo ledger tap) and is ``None`` for fake.
    """
    ledger = InMemoryEventLedger(clock=clock)
    state = InMemoryStateStore(clock=clock)
    committer = Committer(ledger, state, clock=clock, observe=observer)
    gate = Gate(state)
    deliberation = Deliberation(FakeGenerator(clock=clock), state, gate)
    core = EpistemicCore(
        deliberation, gate, FixedCalibrator(), committer, expiry=ExpiryPolicy(), clock=clock
    )
    router = Router(FakeDecider(clock=clock))
    runtime = Runtime(
        core,
        router,
        ledger,
        FakeHarness(clock=clock),
        Sandbox(sandbox_root),
        clock=clock,
        sleep=sleep,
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


def _build_demo(sandbox_root: Path) -> FastAPI:
    def factory(epoch: str, clock: DemoClock, tap: DemoTap) -> Generation:
        def observe(observation: Observation) -> None:
            clock.seal()
            tap.observe(observation)

        (sandbox_root / epoch).mkdir(parents=True, exist_ok=True)
        runtime, core, views = _wire(
            sandbox_root / epoch, clock=clock.now, sleep=clock.sleep, observer=observe
        )
        return Generation(
            epoch=epoch, clock=clock, runtime=runtime, core=core, views=views, tap=tap
        )

    controller = DemoController(factory)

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


def build(profile: str = "fake", *, sandbox_root: Path | None = None) -> FastAPI:
    """Wire the requested profile into a ready-to-serve FastAPI app.

    ``sandbox_root`` defaults to a fresh temp directory; dispatch workspaces are created under it
    on demand.
    """
    if profile not in _PROFILES:
        raise ValueError(f"unknown profile {profile!r}; known profiles: {', '.join(_PROFILES)}")

    if sandbox_root is None:
        sandbox_root = Path(tempfile.mkdtemp(prefix="ppma-sandbox-"))
    sandbox_root.mkdir(parents=True, exist_ok=True)

    return _build_demo(sandbox_root) if profile == "demo" else _build_fake(sandbox_root)
