"""Composition root: reads configuration and wires adapters to ports (AGENTS.md invariant 6).

The only place in ``ppma`` (besides ``ppma.adapters`` itself) that may import ``ppma.adapters``.
``build(profile)`` wires the fake adapters and in-memory stores into a full Core + Runtime, then
wraps them in the contract API with a lifespan that starts and stops the Runtime.
"""

import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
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
from ppma.epistemic.views import Views
from ppma.runtime.router import Router
from ppma.runtime.service import Runtime

_PROFILES = ("fake",)


def build(profile: str = "fake", *, sandbox_root: Path | None = None) -> FastAPI:
    """Wire the requested profile into a ready-to-serve FastAPI app.

    Only ``fake`` exists in v0: deterministic fake model/harness adapters over in-memory storage
    (docs/plans/2026-10-09-phase2-fake-backend.md). ``sandbox_root`` defaults to a fresh temp
    directory; dispatch workspaces are created under it on demand.
    """
    if profile not in _PROFILES:
        raise ValueError(f"unknown profile {profile!r}; known profiles: {', '.join(_PROFILES)}")

    ledger = InMemoryEventLedger()
    state = InMemoryStateStore()
    committer = Committer(ledger, state)
    gate = Gate(state)
    deliberation = Deliberation(FakeGenerator(), state, gate)
    core = EpistemicCore(deliberation, gate, FixedCalibrator(), committer, expiry=ExpiryPolicy())
    router = Router(FakeDecider())

    if sandbox_root is None:
        sandbox_root = Path(tempfile.mkdtemp(prefix="ppma-sandbox-"))
    sandbox_root.mkdir(parents=True, exist_ok=True)
    runtime = Runtime(core, router, ledger, FakeHarness(), Sandbox(sandbox_root))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await runtime.start()
        try:
            yield
        finally:
            await runtime.stop()

    return create_app(runtime, Views(state), core, auth=DevTokenAuth(), lifespan=lifespan)
