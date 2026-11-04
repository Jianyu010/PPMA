"""Composition root: reads configuration and wires adapters to ports (AGENTS.md invariant 6).

The only place in ``ppma`` that imports an ``adapters`` package (``ppma.hyper_agent.adapters``,
``ppma.storage.adapters``) and hands the implementations to the ports (not a component box).
``build(profile)`` wires the Epistemic Core v0 and the Runtime over the selected agent and
storage, then wraps them in the contract API with a lifespan that starts and stops the Runtime.

Profiles (ADR-0031):

- ``default`` — the real path: SQLite in the data directory (``~/.local/share/ppma``), the wall
  clock, ULIDs, every marked space recovered on start; ``--agent`` picks the agent,
  ``--inference record|replay`` wraps it in a cassette.
- ``fake`` — the same Core on in-memory storage with fresh state per boot, for CI, conformance
  and app developers (docs/plans/2026-10-09-phase2-fake-backend.md).

Both serve the loopback ``/_local`` observation routes (``ppma.api.local``). Every agent is
wrapped in a ``TallyAgent``, so ``/_local/status`` reports live calls against cassette hits;
startup logs the inference mode and the cassette's record count (PPMA#324). A live agent sits
behind the call policy, just inside the tally (``CallPolicyAgent``; ADR-0028 §6).

No agent child process may read the config dir or the data dir. Live inference runs missions
through the dispatch roster (``harnesses.roster.RosterHarness``, #855): one checked-in engine per
dispatch, chosen by the difficulty the Core judged — with live ``--agent claude-code`` that CLI
is checked in implicitly, and its missions run in their own confined Claude Code processes with
file tools (``wiring.mission_harness``, #164). Record and replay keep ``AskHarness`` so the
cassette sees the mission's ask.
"""

import asyncio
import logging
import math
import os
import tempfile
import tomllib
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from ppma.api.app import create_app
from ppma.api.auth import Authenticator, DevTokenAuth, StrictAuth, owner_token
from ppma.api.bridge_proxy import BridgeProxy
from ppma.api.local import LocalState
from ppma.bootstrap.backups import backup_root, refuse_interrupted_restore
from ppma.bootstrap.bridge import BridgeProcess
from ppma.bootstrap.cassettes import check_record_path, default_cassette
from ppma.bootstrap.data_dir import DataDir, default_data_dir
from ppma.bootstrap.engine_runtime import DEFAULT_PATH, EngineManager, SecretStore
from ppma.bootstrap.missions import mission_code as mission_code_enabled
from ppma.bootstrap.missions import mission_repos as approved_repositories
from ppma.bootstrap.missions import mission_seconds, missions_enabled
from ppma.bootstrap.money import LedgerMonetary, money_policy
from ppma.bootstrap.profiling import ProfilingController, provider_observer
from ppma.bootstrap.shadow import with_shadow
from ppma.bootstrap.suite_guide import load_guide
from ppma.bootstrap.trust import engine_trust
from ppma.bootstrap.wiring import (
    AGENT_HIDDEN_PATHS,
    AGENTS,
    CLAUDE_CONFIG_DIR_ENV,
    CheckedInClaude,
    build_agent,
    cache_price_ratio,
    check_mission_sandbox,
    cli_mission_sandbox,
    delivery_promotion,
    engine_reads,
    fast_events_enabled,
    is_live,
    load_plugin_dir,
    mission_agent_for,
    mission_engine_home,
    mission_harness,
    rotation_grace,
    surface_menu_enabled,
    wire_core,
    worker_settings,
    workers_enabled,
)
from ppma.common.mission_protocol import MissionInbox
from ppma.common.profiling import NO_PROFILING, ProfilingWiring, UsageMode, UsageSource
from ppma.core.calibration import Calibrator, FixedCalibrator, LearnedCalibrator, Learning
from ppma.core.commit import Committer
from ppma.core.core import Core
from ppma.core.facade import PluginSeed
from ppma.core.observations import Observation
from ppma.core.views import Views
from ppma.hyper_agent.adapters.agents.call_policy import CallPolicy, CallPolicyAgent
from ppma.hyper_agent.adapters.agents.llm_client import LLMClient, UsageObserver
from ppma.hyper_agent.adapters.agents.local_router import LocalRouterAgent
from ppma.hyper_agent.adapters.agents.money import MoneyAgent
from ppma.hyper_agent.adapters.agents.pool import PooledAgent
from ppma.hyper_agent.adapters.agents.replay import (
    ReplayAgent,
    api_request_key,
    local_request_key,
)
from ppma.hyper_agent.adapters.agents.tally import CallCap, CappedAgent, TallyAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.adapters.harnesses.ask import AskHarness
from ppma.hyper_agent.adapters.harnesses.roster import FallbackEngine, RosterHarness
from ppma.hyper_agent.adapters.local.resources import LocalResources
from ppma.hyper_agent.adapters.replay.cassette import CassetteStore
from ppma.hyper_agent.ports.ask import DEFAULT_ASK_SECONDS, Agent, AskRequest
from ppma.hyper_agent.ports.engine_profiles import EngineProfiles
from ppma.hyper_agent.ports.harness import Harness
from ppma.hyper_agent.ports.money import MonetaryLedger, MoneyPolicy
from ppma.hyper_agent.ports.settings import RoutingView
from ppma.hyper_agent.ports.shadow import OutcomeJoin
from ppma.hyper_agent.ports.trust import EngineTrust, TrustLevel
from ppma.missions.sandbox import Sandbox
from ppma.runtime.lanes import DEFAULT_RETRY, RetryPolicy
from ppma.runtime.observe.activity import ActivityBoard
from ppma.runtime.observe.attention import AttentionMetrics
from ppma.runtime.observe.calibration import CalibrationReport
from ppma.runtime.observe.export import Exporter
from ppma.runtime.observe.flow import FlowHolds
from ppma.runtime.observe.owed import OwedAnswers
from ppma.runtime.observe.surface import SurfaceGrowth
from ppma.runtime.observe.tap import CursorPool, LedgerTap
from ppma.runtime.observe.workers import WorkersReport
from ppma.runtime.outbound_github import GitHubPullRequestTarget
from ppma.runtime.repair_checkout import RepairCheckout
from ppma.runtime.service import Runtime
from ppma.runtime.timers.activation import ParkingSleep, Sleeper, default_sleep
from ppma.runtime.timers.backup import DEFAULT_INTERVAL, BackupTimer
from ppma.storage.adapters.files import DiskFileStore
from ppma.storage.adapters.memory import (
    InMemoryEventLedger,
    InMemoryFileStore,
    InMemoryLedgerBoundary,
    InMemoryStateStore,
    in_memory_storage,
)
from ppma.storage.adapters.monetary_budget import SqliteMonetaryBudget
from ppma.storage.adapters.sqlite import SqliteEventLedger, SqliteStateStore
from ppma_contracts.ids import new_ulid

logger = logging.getLogger(__name__)

PROFILES = ("default", "fake")
"""``--profile``: the real path (default) or the in-memory mock."""
AUTH_MODES = ("dev", "strict")
"""``--auth``: dev accepts any token as the owner and every app; strict is ADR-0030."""
INFERENCE_MODES = ("live", "record", "replay")
"""``--inference``: live agent calls, or a live agent recorded into / replayed from a cassette."""

DEFAULT_LLM_MODEL = "DeepSeek-V4.1-Flash-1017"
"""The default OpenAI-compatible model behind ``--agent openai`` (shared facts §1)."""

DEFAULT_LLM_TIMEOUT = 300.0
"""Seconds before a chat-completions request is abandoned (``PPMA_LLM_TIMEOUT``)."""

LLM_LANE_RETRY = RetryPolicy(max_attempts=2, base_delay=60.0)
"""Lane retry with a live agent: one more try of the whole trigger, 60 s after the first fails.

A short network drop (the ssh tunnel to the model needs 5-30 s to reconnect) is covered by the
call policy around each engine call (``agents.call_policy``: five attempts, 30 s of waits;
ADR-0028 §6). The lane only covers an outage longer than that, so the worst case for one ask is
two lane attempts of five policy attempts each, an attempt being one engine call or two (the one
re-ask), with about 90 s of waiting (PPMA#200, #331).
"""


# Test connection: one retry after 2 s, not the 30 s schedule of a Core ask (#852).
_CONNECTION_TEST = CallPolicy(max_attempts=2)


def build_llm_client(
    agent_timeout: float | None = None, *, on_usage: UsageObserver | None = None
) -> LLMClient:
    """Build the live LLM client from the environment; ``PPMA_LLM_BASE_URL`` is required.

    Config: ``PPMA_LLM_BASE_URL`` (required), ``PPMA_LLM_API_KEY`` (optional),
    ``PPMA_LLM_MODEL`` (default ``DeepSeek-V4.1-Flash-1017``) and ``PPMA_LLM_TIMEOUT`` (seconds).
    ``agent_timeout`` (``--agent-timeout``) raises the client's own transport timeout when the
    configured per-ask limit is longer, so the transport never cuts an ask first (#564).
    ``on_usage`` receives each real call's raw usage block (#1530 §8.2); it is a diagnostics
    observer and never changes what the client returns.
    """
    base_url = os.environ.get("PPMA_LLM_BASE_URL")
    if not base_url:
        raise ValueError("PPMA_LLM_BASE_URL is required for --agent openai")
    return LLMClient(
        base_url=base_url,
        model=os.environ.get("PPMA_LLM_MODEL", DEFAULT_LLM_MODEL),
        api_key=os.environ.get("PPMA_LLM_API_KEY") or None,
        timeout=max(_llm_timeout(), agent_timeout or 0.0),
        on_usage=on_usage,
    )


def _llm_timeout() -> float:
    raw = os.environ.get("PPMA_LLM_TIMEOUT")
    if raw is None:
        return DEFAULT_LLM_TIMEOUT
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"PPMA_LLM_TIMEOUT must be a number of seconds, got {raw!r}") from exc


def load_calibration(path: Path) -> LearnedCalibrator:
    """Load a TOML calibration: ``default = <float>``, ``fast = <float>``, a ``[per_type]`` table
    of priors and an optional ``[learning]`` table
    (``min_labels``, ``strength``, ``raw_weight``, ``enabled``).

    Every prior must lie in [0, 1] or startup fails (``FixedCalibrator`` enforces it).
    ``raw_weight`` is capped at 0.5 and shrinks a normal model-origin command's raw self-rating
    toward the configured prior; judged outcomes then move that effective prior.
    """
    try:
        with path.open("rb") as handle:
            document = tomllib.load(handle)
    except OSError as exc:
        raise ValueError(f"cannot read calibration file {path}: {exc}") from exc
    default = document.get("default", 0.5)
    fast = document.get("fast", 0.25)
    if isinstance(fast, bool) or not isinstance(fast, (int, float)):
        raise ValueError("calibration `fast` must be a number")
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
    prior = FixedCalibrator(default=float(default), per_type=values, fast=float(fast))
    return LearnedCalibrator(prior, _learning(document.get("learning", {})))


def _learning(table: object) -> Learning:
    """The ``[learning]`` table of a calibration TOML (defaults for missing keys)."""
    if not isinstance(table, dict):
        raise ValueError("calibration `learning` must be a table")
    unknown = set(table) - {"min_labels", "strength", "raw_weight", "enabled"}
    if unknown:
        raise ValueError(f"unknown calibration `learning` keys: {sorted(unknown)}")
    base = Learning()
    min_labels = table.get("min_labels", base.min_labels)
    strength = table.get("strength", base.strength)
    raw_weight = table.get("raw_weight", base.raw_weight)
    enabled = table.get("enabled", base.enabled)
    if isinstance(min_labels, bool) or not isinstance(min_labels, int):
        raise ValueError("calibration `learning.min_labels` must be an integer")
    if isinstance(strength, bool) or not isinstance(strength, (int, float)):
        raise ValueError("calibration `learning.strength` must be a number")
    if isinstance(raw_weight, bool) or not isinstance(raw_weight, (int, float)):
        raise ValueError("calibration `learning.raw_weight` must be a number")
    if not isinstance(enabled, bool):
        raise ValueError("calibration `learning.enabled` must be true or false")
    return Learning(
        min_labels=min_labels,
        strength=float(strength),
        raw_weight=float(raw_weight),
        enabled=enabled,
    )


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class Wired:
    """One server's object graph: the Runtime, the Core, its views and the observers."""

    runtime: Runtime
    core: Core
    views: Views
    tap: LedgerTap
    activity: ActivityBoard
    holds: FlowHolds
    exporter: Exporter
    attention: AttentionMetrics
    calibration: CalibrationReport
    surface: SurfaceGrowth
    workers: WorkersReport


def _wire(
    sandbox_root: Path,
    *,
    store: Path | None = None,
    files: InMemoryFileStore | DiskFileStore | None = None,
    clock: Callable[[], datetime] = _utcnow,
    sleep: Sleeper | None = None,
    agent: Agent | None = None,
    calibrator: Calibrator | None = None,
    plugins: Sequence[PluginSeed] = (),
    live: bool = False,
    harness: Harness | None = None,
    backups: BackupTimer | None = None,
    default_zone: str = "UTC",
    engine_ready: Callable[[], bool] | None = None,
    missions_inbox: MissionInbox | None = None,
    mission_repos: Mapping[str, Path] | None = None,
    mission_budget: int | None = None,
    profiling: ProfilingWiring = NO_PROFILING,
    extra_close: tuple[Callable[[], Awaitable[None]], ...] = (),
    join_outcome: OutcomeJoin | None = None,
) -> Wired:
    """Wire one server: the Core, its views and harness, a Runtime over the stores, observers.

    ``store`` is the SQLite file of the default path; ``None`` is the in-memory stores of
    ``fake``. ``sleep`` is the domain sleeper (a ``ParkingSleep`` over wall time unless a test
    passes a fast one); lane retry backoff always waits on wall time (``retry_sleep``).
    ``agent`` answers every model question (plan 2026-10-16 §9.2); a missing one is the fake
    agent. The plug-in seeds are the Core's: it registers them on every start (``Core.start``).
    The tap, the activity board and the owed answers observe every commit and serve the
    loopback ``/_local`` routes. ``harness`` runs missions (default: ``AskHarness`` over the agent).
    ``backups`` is the automatic backup the Runtime runs (default path only; #461).
    ``mission_repos`` is the owner's approved checkout map; ``None`` reads
    ``PPMA_MISSION_REPOS`` (#862). ``PPMA_MISSION_CODE=on`` lets a mission in an approved
    checkout run commands and commit locally (never push); the default reads and edits only.
    ``profiling`` is the internal profiler's injected capability (#1530): the host's collector
    plus how model usage is sourced, or the stateless no-op when nothing was configured.
    """
    managed_missions = missions_enabled(os.environ, injected_peer=missions_inbox is not None)
    menu_reading = surface_menu_enabled(os.environ)
    repositories = approved_repositories(os.environ) if mission_repos is None else mission_repos
    code_missions = mission_code_enabled(os.environ)
    # #2239: a bad value refuses here, before any store is opened (review F2).
    configured_mission_seconds = (
        mission_seconds(os.environ) if mission_budget is None else mission_budget
    )
    ledger: InMemoryEventLedger | SqliteEventLedger
    state: InMemoryStateStore | SqliteStateStore
    # The authorized-boundary capability (§12.3): the SQLite state store reads the ledger's head
    # inside its own write transaction, so both adapters must share ONE file; the in-memory pair
    # shares one per-space ordering instead.
    boundary: InMemoryLedgerBoundary | SqliteStateStore
    close: tuple[Callable[[], Awaitable[None]], ...] = ()
    if store is not None:
        sqlite_ledger = SqliteEventLedger(store, clock=clock)
        sqlite_state = SqliteStateStore(store, clock=clock)
        ledger, state, boundary = sqlite_ledger, sqlite_state, sqlite_state
        close = (sqlite_ledger.close, sqlite_state.close)
    else:
        ledger, state, boundary = in_memory_storage(clock=clock)
    # Anything build() opened beside the stores (the money ledger, #157; the shadow record log,
    # #160) closes with them.
    close = (*close, *extra_close)
    tap = LedgerTap(CursorPool())
    holds = FlowHolds()
    runtime: Runtime | None = None

    def listening() -> frozenset[tuple[str, str]]:
        return runtime.delivery.listening if runtime is not None else frozenset()

    owed = OwedAnswers(clock, listening)

    def observe(observation: Observation) -> None:
        for observer in (tap.observe, owed.observe, holds.observe):
            try:
                observer(observation)
            except Exception:
                logger.warning("a commit observer failed; the commit stands", exc_info=True)

    file_store = files if files is not None else InMemoryFileStore(clock=clock)
    committer = Committer(
        ledger,
        state,
        clock=clock,
        observe=observe,
        ids=new_ulid,
        files=file_store,
        workers=workers_enabled(os.environ),
        worker_settings=worker_settings(os.environ),
        boundary=boundary,
        profiling=profiling,
    )
    wired = wire_core(
        committer,
        state,
        ledger,
        agent if agent is not None else build_agent("fake", clock=clock),
        calibrator=calibrator if calibrator is not None else LearnedCalibrator(FixedCalibrator()),
        clock=clock,
        ids=new_ulid,
        plugins=plugins,
        harness=harness,
        dispatch_capabilities=(
            harness.capabilities if isinstance(harness, RosterHarness) else None
        ),
        # #405: off unless the owner opted in; the durable progress and continuation below are
        # written either way, so turning it on changes no stored shape.
        fast_events=fast_events_enabled(os.environ),
        default_zone=default_zone,
        cache_price_ratio=cache_price_ratio(os.environ),
        rotation_grace=rotation_grace(os.environ),
        # #2239: the mission wall clock is a setting, and difficulty sizes it.
        mission_seconds=configured_mission_seconds,
        missions_enabled=managed_missions,
        # #1767: off unless the owner opted in; off is today's decide ask, slice included.
        menu_reading=menu_reading,
        files=file_store,
        profiling=profiling,
        join_outcome=join_outcome,
    )
    parking = sleep if isinstance(sleep, ParkingSleep) else ParkingSleep(sleep or default_sleep)
    activity = ActivityBoard(clock=clock, state=state)
    repair_checkout = RepairCheckout(repositories, enabled=code_missions, state=state)
    runtime = Runtime(
        wired.core,
        wired.router,
        ledger,
        wired.harness,
        Sandbox(sandbox_root, profiling=profiling),
        clock=clock,
        sleep=parking,
        retry_sleep=default_sleep,
        state=state,
        close=close,
        parked=parking.parked,
        activity=activity,
        owed=owed,
        retry=LLM_LANE_RETRY if live else DEFAULT_RETRY,
        backups=backups,
        engine_ready=engine_ready,
        # The outbox sender is built only when a transport is wired: without a Missions peer
        # every intent stays durable in the outbox until one is supplied (§15, §20 slice 6).
        mission_committer=committer,
        mission_inbox=missions_inbox if managed_missions else None,
        mission_repos=repositories,
        mission_code=code_missions,
        mission_prepare=repair_checkout,
        outbound_targets={"github": GitHubPullRequestTarget()},
        # Activation of a withheld publication is the owner's policy; ``ask`` unless named
        # (#2211). A mistyped setting fails here rather than quietly asking.
        delivery_promotions=delivery_promotion(os.environ),
        files=file_store,
        profiling=profiling,
    )
    if managed_missions and missions_inbox is None:
        from ppma.runtime.mission_host import MissionHost

        runtime.install_missions(
            MissionHost(
                wired.core,
                state,
                runtime.missions,
                wired.harness,
                Sandbox(sandbox_root, profiling=profiling),
                runtime.submit_mission_operation,
                clock=clock,
                mission_repos=repositories,
                mission_code=code_missions,
                mission_prepare=repair_checkout,
                profiling=profiling,
            ),
            committer,
        )
    exporter = Exporter(state, ledger, file_store, wired.views, clock=clock)
    return Wired(
        runtime,
        wired.core,
        wired.views,
        tap,
        activity,
        holds,
        exporter,
        AttentionMetrics(ledger, state, clock=clock),
        CalibrationReport(state),
        SurfaceGrowth(state, clock=clock, base=wired.trim_threshold),
        WorkersReport(state, enabled=committer.workers, clock=clock),
    )


def _app(
    wired: Wired,
    *,
    auth: Authenticator,
    data_dir: DataDir | None = None,
    inference: Callable[[], Any] | None = None,
    engine_settings: EngineManager | None = None,
    engine_profiles: EngineProfiles | None = None,
    engines: Callable[[], list[dict[str, Any]]] | None = None,
    profiling: ProfilingController | None = None,
) -> FastAPI:
    bridge = BridgeProcess(data_dir.path if data_dir else None)
    resources = None
    if engine_settings is not None:
        routing = engine_settings.routing
        performance = engine_settings.local_performance.snapshot
        resources = LocalResources(
            lambda: routing().local,
            performance=lambda: performance() if routing().settings.enabled else {},
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if data_dir is not None:
            try:
                data_dir.acquire()
                try:
                    # Again under the lock: a restore may have started after build() checked.
                    refuse_interrupted_restore(data_dir)
                except BaseException:
                    data_dir.release()
                    raise
            except BaseException:
                await wired.runtime.close_storage()  # refused: release what build() opened
                raise
        try:
            try:
                if profiling is not None:
                    # Before the Runtime: ``Runtime.start`` re-queues owed work and resumes
                    # dispatches, and those recovery runs are exactly what is hard to observe.
                    # A refused writer is a status, never a failed boot.
                    await profiling.start()
                await wired.runtime.start()
            except BaseException:
                await wired.runtime.stop()  # a half-started Runtime: stop it and close the stores
                if profiling is not None:
                    await asyncio.to_thread(profiling.shutdown)
                raise
            if engine_settings is not None:
                # §8.1: a restart restores the saved local choice and, after the ownership check,
                # the runtime PPMA itself started. It cannot fail the server: a local engine that
                # will not come back is a routing fallback, never a reason to not serve the owner.
                try:
                    await engine_settings.restore_local()
                except Exception:
                    # Any failure, not only an unreadable record: the owner must be served even
                    # when the local engine they saved cannot come back. The probe and the card
                    # report that engine's state; the server does not go down over it.
                    logger.warning("engines: could not restore the local runtime", exc_info=True)
            try:
                if resources is not None:
                    resources.start()
                yield
            finally:
                # Each cleanup is guarded: a Bridge whose teardown fails — a child that will not
                # stop, a temporary directory it cannot remove — must not strand the Runtime
                # behind it with its lanes running after the server has gone.
                try:
                    try:
                        if resources is not None:
                            await resources.close()
                    finally:
                        await bridge.close()
                finally:
                    try:
                        if profiling is not None:
                            # Before the Runtime stops: open traces close as incomplete and the
                            # queue drains for at most a second, so shutdown cannot lose silently.
                            await asyncio.to_thread(profiling.shutdown)
                    finally:
                        # Even a profiler that fails to close must not strand the Runtime with
                        # its lanes running after the server has gone (F23).
                        await wired.runtime.stop()
        finally:
            if data_dir is not None:
                data_dir.release()

    return create_app(
        wired.runtime,
        wired.views,
        wired.core,
        auth=auth,
        lifespan=lifespan,
        local=LocalState(
            tap=wired.tap,
            activity=wired.activity,
            inference=inference,
            local_resources=resources.snapshot if resources is not None else None,
            flow=wired.holds,
            exporter=wired.exporter,
            backup=wired.runtime.backups.snapshot if wired.runtime.backups else None,
            attention=wired.attention,
            calibration=wired.calibration,
            surface=wired.surface,
            refusals=wired.core.recent_refusals,
            engines=engines,
            workers=wired.workers,
        ),
        engine_settings=engine_settings,
        engine_profiles=engine_profiles,
        setup_token=engine_settings.setup_token if engine_settings is not None else None,
        apps=BridgeProxy(bridge.endpoint, running=bridge.running),
        dismissed=data_dir.path / "inbox" / "dismissed.json" if data_dir is not None else None,
        profiling=profiling,
    )


def _open_cassette(
    inference: str,
    path: Path | None,
    *,
    reuse: bool,
    synthetic: bool = False,
    in_data_dir: bool = False,
) -> CassetteStore | None:
    """Open the cassette ``inference`` needs: none for ``live``, a fresh one for ``record``.

    A guaranteed-live run is the default (PPMA#324): ``record`` refuses a cassette that already
    holds records unless ``reuse`` says to answer repeated questions from it, and a path inside a
    git work tree unless the run is ``synthetic`` (#463); the data directory's own default
    cassette (``in_data_dir``) sits with the database, so no git check adds anything there.
    ``replay`` refuses a missing cassette, which would only miss.
    """
    if inference == "live":
        return None
    if path is None:
        raise ValueError("record/replay inference requires a cassette path")
    if inference == "replay":
        if not path.is_file():
            raise ValueError(f"replay cassette {path} does not exist")
        return CassetteStore.open(path, mode="replay")
    if not in_data_dir:
        check_record_path(path, synthetic=synthetic)
    store = CassetteStore.open(path, mode="record", synthetic=synthetic)
    if len(store) and not reuse:
        raise ValueError(
            f"record cassette {path} already holds {len(store)} records, which a run would "
            "reuse instead of asking the model; record into a new file, or pass cassette_reuse "
            "(--cassette-reuse) to reuse them (each reuse is reported as a hit)"
        )
    return store


def _profiling(
    engine_settings_path: Path | None,
    directory: DataDir | None,
    profile: str,
) -> ProfilingController:
    """Build the profiler switch with paths that never reach a real install from ``fake`` (#1530).

    The preference sits beside ``engines.json`` (the owner's config), so it survives a data-dir
    reset and is never rewritten by an engine update. ``fake`` never reads or writes that file,
    with or without a data directory: its switch must not depend on — or change — the owner's
    real preference. The log sits in the data directory, or, when a build has none, in a
    throwaway directory of its own, which the controller removes when the app closes. Nothing
    here starts collection: the saved preference decides at lifespan.
    """
    scratch = (
        None if directory is not None else tempfile.TemporaryDirectory(prefix="ppma-profiling-")
    )
    scratch_path = None if scratch is None else Path(scratch.name)
    if profile == "fake":
        # A fake app's switch is as disposable as its store, and never the owner's: an explicit
        # engine-settings path names where the *engines* live, which is not a reason to read or
        # rewrite the owner's real profiling preference from a throwaway run (F6, F22).
        if directory is not None:
            settings_path = directory.path / "profiling.json"
        else:
            assert scratch_path is not None
            settings_path = scratch_path / "profiling.json"
    elif engine_settings_path is not None:
        settings_path = engine_settings_path.with_name("profiling.json")
    else:
        settings_path = DEFAULT_PATH.with_name("profiling.json")
    if directory is not None:
        log_path = directory.logs / "profile.jsonl"
    else:
        assert scratch_path is not None
        log_path = scratch_path / "logs" / "profile.jsonl"
    return ProfilingController(settings_path=settings_path, log_path=log_path, scratch=scratch)


def _clock_sleeper(clock: Callable[[], datetime]) -> Sleeper:
    """A domain sleeper over an injected clock (OpenCode F9 on #2306).

    The scheduler derives a timer's wait from the injected clock (``due_at - clock()``);
    sleeping that many *wall* seconds against a moved clock is wrong in both directions —
    an eternity for a far-future fake due, or a busy re-check storm for a past one. Waiting
    on the clock itself keeps the two consistent: with the wall clock it degenerates to an
    ordinary sleep; with a controlled clock it returns as soon as the clock reaches the
    target (a caller that injects a clock it never moves waits forever, which is the honest
    semantics of a stopped clock).
    """

    async def sleep(seconds: float) -> None:
        if seconds <= 0:
            return
        target = clock() + timedelta(seconds=seconds)
        # A clock that advances with wall time (an offset wall clock is the common
        # override) gets one real sleep — no polling. A clock that stayed still is
        # controlled, so we wait on it in gentle 1 s polls: an external agent moves it,
        # and a frozen clock means an honestly stopped wait (#2306 F10).
        probe = clock()
        await asyncio.sleep(0.001)
        if (clock() - probe).total_seconds() >= 0.0005:
            await asyncio.sleep(max(0.0, (target - clock()).total_seconds()))
            return
        while clock() < target:
            await asyncio.sleep(min(1.0, max(0.0, (target - clock()).total_seconds())))

    return sleep


def build(
    profile: str = "default",
    *,
    data_dir: Path | None = None,
    suite_guide: Path | None = None,
    inference: str = "live",
    cassette: Path | None = None,
    calibration: Path | None = None,
    agent: str = "fake",
    agent_model: str | None = None,
    agent_timeout: float | None = None,
    replay_policy: str = "s2",
    replay_engine_version: str | None = None,
    plugins: Path | None = None,
    agent_instance: Agent | None = None,
    fake_script: Mapping[str, Any] | None = None,
    cassette_reuse: bool = False,
    auth: str = "dev",
    sleep: Sleeper | None = None,
    clock: Callable[[], datetime] | None = None,
    agent_trust: str | None = None,
    agent_clear: Sequence[str] | None = None,
    engine_settings_path: Path | None = None,
    engine_secrets: SecretStore | None = None,
    backup_dir: Path | None = None,
    backup_interval: float = DEFAULT_INTERVAL,
    max_calls: int | None = None,
    synthetic: bool = False,
    default_zone: str = "UTC",
    missions_inbox: MissionInbox | None = None,
) -> FastAPI:
    """Wire the requested profile into a ready-to-serve FastAPI app (ADR-0031).

    ``default`` is the real path: SQLite in ``data_dir`` (``~/.local/share/ppma`` unless a test
    passes another), the wall clock, ULIDs, every marked space recovered on start. ``fake`` is
    the in-memory mock with fresh state per boot (CI, conformance, app development); its
    dispatch workspaces go to a fresh temp directory.

    ``agent`` (``fake``, ``claude-code``, ``openai``; ``agent_model`` for ``claude-code``)
    answers every model question; ``agent_instance`` is an already-built agent (tests).
    ``fake_script`` is the ``fake`` agent's ``FakeAgent`` script (``--fake-script``, #1293):
    the fake profile's own way to make a decision that asks the user something, which the GUI
    lane seeds a feed question with. It is refused on every other profile, agent, inference mode
    and alongside a handed-in ``agent_instance``.
    ``agent_timeout`` is the per-ask wall limit of every ask that sets none (``--agent-timeout``,
    #564): ``DEFAULT_ASK_SECONDS`` when ``None``. It reaches the call policy, not the task
    budgets, so a dispatch envelope still names its own; a slow model can be given longer.
    ``inference`` ``record``/``replay`` wrap the agent in the ``cassette``: ``record`` starts a
    fresh cassette, so every answer is live (a cassette that already holds records is refused
    unless ``cassette_reuse``, whose hits are then marked and counted); ``replay`` needs an
    existing cassette. With no ``cassette``, ``record`` on the default path writes
    ``<data dir>/cassettes/<UTC stamp>.json``; a cassette inside a git work tree is refused
    unless ``synthetic`` (made-up data, recorded in the cassette's header; #463). ``plugins`` is a
    directory of suite plug-ins registered at startup and ``suite_guide`` seeds the guide
    plug-in. ``calibration`` loads a per-command-type calibrated confidence TOML. ``auth`` is
    ``dev`` (any token) or ``strict`` (ADR-0030: the owner token from
    ``ppma.api.auth.owner_token`` and minted app tokens). ``sleep`` replaces the wall-clock
    sleeper (tests); ``clock`` replaces the wall clock the stores, the Core and the scheduler
    read (tests; the scenario reservoir's plans/time row, #2043). An injected ``clock``
    without an explicit ``sleep`` gets a sleeper that waits on the clock itself, so a
    controlled clock never leaves the scheduler sleeping wall-time delays (#2306 F9).
    ``agent_trust`` and ``agent_clear`` are the engine's trust level and the
    sensitive labels it may see (ADR-0033; defaults per agent kind, ``bootstrap.trust``); a
    handed-in agent is ``local`` unless told otherwise. With ``agent="configured"`` they are the
    default of each engine slot the owner has not pinned in the app (#433). ``max_calls`` caps the
    engine calls of this process, every attempt counted (the nightly soak, #442; ``CallCap``).
    ``backup_dir`` turns on the automatic backup of the default path every ``backup_interval``
    seconds (``None``: off; the command line defaults it to ``<data dir>-backup``,
    ``bootstrap.backups``). ``default_zone`` is the user's timezone until the PPMA app reports
    one (the command line passes the host's, ``bootstrap.host_zone``; #668).
    """
    if auth not in AUTH_MODES:
        raise ValueError(f"unknown auth {auth!r}; known: {', '.join(AUTH_MODES)}")
    token_path = engine_settings_path.with_name("setup-token") if engine_settings_path else None
    authenticator: Authenticator = (
        StrictAuth(owner_token(token_path)) if auth == "strict" else DevTokenAuth()
    )
    if auth == "strict" and profile == "fake":
        logger.warning(
            "--auth strict over the fake profile's in-memory store: manifests and app tokens "
            "are lost when PPMA stops; re-register and re-mint every app after a restart"
        )
    if agent not in (*AGENTS, "configured"):
        raise ValueError(f"unknown agent {agent!r}; known: {', '.join(AGENTS)}")
    if profile not in PROFILES:
        raise ValueError(f"unknown profile {profile!r}; known profiles: {', '.join(PROFILES)}")
    if inference not in INFERENCE_MODES:
        raise ValueError(f"unknown inference {inference!r}; known: {', '.join(INFERENCE_MODES)}")
    if agent_timeout is not None and not (math.isfinite(agent_timeout) and agent_timeout > 0):
        raise ValueError("agent_timeout must be a positive, finite number of seconds")
    if replay_policy not in {"s1", "s2"}:
        raise ValueError("replay_policy must be s1 or s2")
    if replay_policy == "s1":
        if inference == "live":
            raise ValueError("S1 replay policy requires record or replay inference")
        if agent == "configured" or agent_instance is not None:
            # The configured engine can change between asks. A handed-in agent has
            # no immutable engine identity owned by this composition root.
            raise ValueError("S1 replay policy requires a statically selected agent")
        if not isinstance(replay_engine_version, str) or not replay_engine_version.strip():
            raise ValueError("S1 replay requires a pinned replay_engine_version")
    if profile == "fake" and data_dir is not None:
        raise ValueError("the fake profile keeps nothing; data_dir applies to the default path")
    if inference == "replay" and cassette is None:
        raise ValueError("replay inference requires a cassette path")
    defaulted = inference == "record" and cassette is None
    if defaulted:
        if profile == "fake":
            raise ValueError(
                "the fake profile keeps nothing; record inference there requires a cassette path"
            )
        cassette = default_cassette((data_dir or default_data_dir()).expanduser())
    if profile == "fake" and backup_dir is not None:
        raise ValueError("the fake profile keeps nothing to back up")
    if agent == "configured" and (profile != "default" or agent_instance is not None):
        raise ValueError("Configured engines require the default profile and no agent_instance")
    if fake_script is not None:
        # Only the fake profile's fake agent is scripted: a real engine answers from the model,
        # a handed-in one is the caller's own, and replay asks no engine at all (#1293).
        if profile != "fake" or agent != "fake" or agent_instance is not None:
            raise ValueError("fake_script applies to the fake profile's fake agent only")
        if inference == "replay":
            raise ValueError("replay inference never asks the fake agent; no fake_script applies")
    # #2239: read the mission wall clock with the other settings, before the cassette, the
    # data directory or any store is opened (review F2).
    mission_budget = mission_seconds(os.environ)
    live = agent == "configured" or is_live(agent, inference)

    plugin_files = list(load_plugin_dir(plugins)) if plugins is not None else []
    # Explicit CLI guide takes precedence over PPMA_SUITE_GUIDE.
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
    store = _open_cassette(
        inference, cassette, reuse=cassette_reuse, synthetic=synthetic, in_data_dir=defaulted
    )
    logger.info(
        "inference: mode=%s agent=%s cassette=%s records=%s",
        inference,
        "handed-in" if agent_instance is not None else agent,
        store.path if store is not None else "-",
        len(store) if store is not None else "-",
    )
    directory: DataDir | None = None
    files: InMemoryFileStore | DiskFileStore
    if profile == "fake":
        files = InMemoryFileStore()
    else:
        directory = DataDir((data_dir or default_data_dir()).expanduser())
        refuse_interrupted_restore(directory)
        directory.prepare()
        files = DiskFileStore(directory.files)
    backups = (
        BackupTimer(
            backup_root(backup_dir, directory), interval=backup_interval, location=backup_dir
        )
        if backup_dir is not None and directory is not None
        else None
    )
    profiling = _profiling(engine_settings_path, directory, profile)
    wiring = ProfilingWiring(
        profiler=profiling.profiler,
        # The transport observer below records one atom per real call. Every other engine path (a
        # configured slot, a CLI harness) can only report a finished answer's total (#1530 §8.2).
        usage_source=(
            UsageSource.PROVIDER
            if agent == "openai" and inference != "replay"
            else UsageSource.ADAPTER_AGGREGATE
        ),
        usage_mode=UsageMode.REPLAY if inference == "replay" else UsageMode.LIVE,
        engine_kind=agent,
    )
    client = (
        build_llm_client(agent_timeout, on_usage=provider_observer(wiring))
        if wiring.usage_source is UsageSource.PROVIDER
        else None
    )
    manager = (
        EngineManager(
            path=engine_settings_path,
            secrets=engine_secrets,
            clock=_utcnow,
            files=files.resolve,
            # Each slot's engine has its own trust check (#433); the flags are the default of a
            # slot the owner has not pinned. An engine configured in the app may be any vendor,
            # so it is cloud until the owner says otherwise (ADR-0033 decision 6).
            default_trust=engine_trust(agent, level=agent_trust or "cloud", cleared=agent_clear),
        )
        if agent == "configured"
        else None
    )
    if manager is not None:
        agent_instance = manager.agent
    # No agent process reads PPMA's config dir (the owner token) or its data dir (the database).
    # The backup holds the same data, so it is hidden too.
    hidden = (
        AGENT_HIDDEN_PATHS
        + ((directory.path,) if directory is not None else ())
        + ((backup_dir.expanduser(),) if backup_dir is not None else ())
    )
    inner = (
        _with_cassette(
            # The configured engines are checked per slot inside the manager (#433).
            manager.agent
            if manager is not None
            # A test's handed-in agent is local unless told otherwise.
            else ClearedAgent(
                agent_instance,
                engine_trust("handed-in", level=agent_trust or "local", cleared=agent_clear),
            ),
            store,
            inference,
        )
        if agent_instance
        else build_agent(
            agent,
            clock=_utcnow,
            model=agent_model,
            client=client,
            cassette=store,
            inference_mode=inference,
            replay_policy=replay_policy,
            replay_engine_version=replay_engine_version,
            files=files.resolve,
            hidden=hidden,
            trust=(
                engine_trust(
                    agent,
                    level=agent_trust,
                    cleared=agent_clear,
                )
                if agent_trust is not None or agent_clear is not None
                else None
            ),
            profiling=wiring,
            fake_script=fake_script,
        )
    )
    sandbox_root = (
        directory.sandbox if directory is not None else Path(tempfile.mkdtemp(prefix="ppma-"))
    )
    # Owner-approved checkouts (#862): a dispatch whose Worker key names one of these
    # repositories gets its tracked revision staged at ``repo/`` in the mission workspace.
    repositories = approved_repositories(os.environ)
    code_missions = mission_code_enabled(os.environ)
    cap = CallCap(max_calls) if max_calls is not None else None
    # S2 money (#157 B2/B4): the owner's ceilings, and the durable ledger that holds them. Only a
    # live run with a data directory admits paid attempts — a fake, replay or in-memory run sends
    # nothing to a provider, so reserving for it would charge the owner for no egress.
    money = money_policy(os.environ)
    budget: SqliteMonetaryBudget | None = None
    if money is not None and live:
        if directory is None:
            logger.warning(
                "money: %s is configured but this run has no data directory, so there is no "
                "ledger to admit against; a capped ask is still refused before egress (#157)",
                "PPMA_MONEY_DAILY_CEILING_USD",
            )
        else:
            budget = SqliteMonetaryBudget(directory.store)
    monetary: MonetaryLedger | None = LedgerMonetary(budget) if budget is not None else None
    admission: MoneyPolicy | None = money if monetary is not None else None

    def reserved(agent: Agent, max_calls_per_attempt: int | None = None) -> Agent:
        # Under the call policy, so a retry is another physical attempt and reserves again.
        if admission is None or monetary is None:
            return agent
        return MoneyAgent(
            agent,
            monetary,
            attempt_ceiling_micro_usd=admission.attempt_ceiling_micro_usd,
            clock=_utcnow,
            max_calls_per_attempt=max_calls_per_attempt,
        )

    def retry(engine: Agent) -> Agent:
        # One retry level per engine call (ADR-0028 §6): the call policy, never the adapter.
        # It also applies the deployment's per-ask limit where a task sets none (#564).
        return (
            CallPolicyAgent(
                engine,
                clock=_utcnow,
                ask_seconds=agent_timeout if agent_timeout is not None else DEFAULT_ASK_SECONDS,
                profiling=wiring,
            )
            if live
            else engine
        )

    def per_call(engine: Agent) -> Agent:
        # Under the call policy, so every attempt counts, a failed one or a retry included, and
        # under the money reservation, so every attempt is admitted before it is sent (#157).
        wrapped = CappedAgent(engine, cap) if cap is not None else engine
        return retry(
            reserved(
                wrapped,
                max_calls_per_attempt=getattr(engine, "max_calls_per_attempt", None),
            )
        )

    def test_retry(engine: Agent) -> Agent:
        # The owner's connection test rides out one blip (a 429), then answers within seconds.
        return (
            CallPolicyAgent(engine, clock=_utcnow, policy=_CONNECTION_TEST, profiling=wiring)
            if live
            else engine
        )

    if manager is not None:
        # Configured engines retry inside the runtime agent, so only a failure that outlasts the
        # retries makes the engine unavailable and its slot failing (#852). The connection test
        # retries too but is not counted against the call cap.
        manager.agent.wrap_calls(per_call, retry=test_retry)
    else:
        # Outermost but the tally, so every other live agent goes through it.
        inner = per_call(inner)
    if manager is not None:
        # The local-first switch and the one optional local engine sit between the tally and the
        # engines, so a switched ask is still one counted reply (#773 §11). With the switch off, or
        # with no local model, the router delegates straight to the runtime agent.
        inner = LocalRouterAgent(
            inner,
            _local_leg(manager, store, inference),
            state=manager.routing,
            clock=_utcnow,
            stats=manager.switch_stats,
            sends=manager.local_sends,
            # No comparison store is wired in either state: §8.3.4 cancels the local/API parallel
            # run, so there is no pair to draw and nothing for the router to feed (§18 amended).
            # While routing is on, the API peer is the main engine's own binding, so a routed ask
            # has two direct peers and no Options-to-S1 hop or CLI in between (§20 R11). Routing
            # off still asks the chain below, S1 included, exactly as before #773 (§17.1).
            api_peer=_api_leg(manager, store, inference),
        )
    built_agent = TallyAgent(
        inner,
        mode=inference,
        cassette=store,
        cap=cap,
        local_savings=manager.switch_stats.savings if manager is not None else None,
    )
    if manager is not None:
        # Only the runtime knows a System-1 ask fell back to the main engine; the tally above it
        # sees one answer. Bind it so ``/_local/status`` can report the rate per class (#161).
        manager.agent.bind_fallback_observer(built_agent.note_fallback)
        # The rate is measurable only while the runtime is in the ask path: reply answers from
        # the cassette and never reaches it (``_with_cassette``). The runtime reports whether
        # both slots exist, so a deployment with no System-1 engine reports null, not zero.
        if store is None or inference != "replay":
            manager.agent.bind_fallback_route(built_agent.observe_fallbacks)
    # The Core's asks share one class-aware pool (#154): a System-2 flood — an extraction or
    # dispatch burst — cannot take the slots a System-1 decision needs, so triage never waits
    # behind work that has no deadline to miss. Missions stay on the tally below, unpooled (the
    # AskHarness at the end of this block, or the roster): their lane already bounds them, and no
    # mission ask is a closed choice.
    # Shadow runs (#160): a sampled gate or exit-check question is asked again of an S2 purpose,
    # off the live path, and both answers are recorded under one question id. Opt-in only: with
    # no policy (CI's case) nothing is wrapped and no store is opened.
    shadowing = with_shadow(
        # Same wall bound the call policy gives an ask that names none (#564): the pool stamps
        # it as a deadline, so a queued ask cannot outwait the time the deployment allowed it.
        PooledAgent(
            built_agent,
            ask_seconds=agent_timeout if agent_timeout is not None else DEFAULT_ASK_SECONDS,
        ),
        fallback=built_agent,
        runtime=manager.agent if manager is not None else None,
        store=directory.store if directory is not None else None,
        environ=os.environ,
        clock=_utcnow,
    )
    core_agent: Agent = shadowing.agent
    missions: Harness | None = None
    if inference == "live":
        # The dispatch roster (#855): one checked-in engine per dispatch, chosen by the
        # difficulty the Core judged. Record and replay keep AskHarness, so the cassette sees
        # the mission's ask. A mission's own agent is counted in the same tally as every other
        # ask, behind the call policy (ADR-0028 §6) like the main one — and behind the same
        # profiling wiring, so a mission engine call reports ``engine.attempt`` and its retry
        # waits like every other real call (#1667 F33).
        def mission_wrap(agent: Agent) -> Agent:
            return built_agent.over(
                CallPolicyAgent(
                    reserved(
                        agent,
                        max_calls_per_attempt=getattr(agent, "max_calls_per_attempt", None),
                    ),
                    clock=_utcnow,
                    profiling=wiring,
                )
            )

        engine_home = mission_engine_home(sandbox_root)
        roster_claude = mission_agent_for(
            clock=_utcnow,
            hidden=hidden,
            files=files.resolve,
            reads=engine_reads(),
            engine_home=engine_home,
        )
        if manager is not None:
            # Probe the mission sandbox once now, as ``--agent claude-code`` does (#164): on a
            # host where it does not run, every CLI is unavailable for dispatch with the reason,
            # instead of each mission failing late. Not fatal: URL engines need no sandbox.
            try:
                check_mission_sandbox(sandbox_root, hidden, engine_home, CLAUDE_CONFIG_DIR_ENV)
            except ValueError as exc:
                logger.warning("dispatch: workspace missions unavailable: %s", exc)
                manager.set_mission_sandbox_problem("The mission sandbox does not run on this host")

            def main_fallback_engine() -> FallbackEngine:
                # The configured main engine is the fallback, and its model or trust can change
                # at runtime (the proxy updates without a restart). Read it per run so a Worker
                # records the engine it actually ran, not the one it was built with (#1054 F2).
                return _fallback_engine_from(manager)

            missions = RosterHarness(
                manager,
                fallback=AskHarness(built_agent, clock=_utcnow, money=admission),
                fallback_engine=main_fallback_engine,
                clock=_utcnow,
                claude=roster_claude,
                cli_sandbox=cli_mission_sandbox,
                hidden=hidden,
                files=files.resolve,
                wrap=mission_wrap,
                repos=tuple(sorted(repositories)),
                code=code_missions,
                money=admission,
                # #279: a dispatch that lands on Claude Code takes an input while it runs; one on
                # codex or opencode refuses it, and Core keeps the input for the next turn.
                live=True,
            )
        elif agent == "claude-code" and agent_instance is None:
            # ``--agent claude-code``: the CLI is the one dispatch agent, checked in implicitly
            # and never persisted; the fallback is the harness today's flag built (#164).
            claude_trust = engine_trust(agent, level=agent_trust, cleared=agent_clear)
            missions = RosterHarness(
                CheckedInClaude(claude_trust, model=agent_model),
                fallback=mission_harness(
                    clock=_utcnow,
                    hidden=hidden,
                    workspace_root=sandbox_root,
                    model=agent_model,
                    files=files.resolve,
                    # The tally over the call policy, the reservation under it: every retry is
                    # another physical attempt and reserves again (#157, #1793 F1).
                    wrap=built_agent.over,
                    admit=reserved,
                    trust=claude_trust,
                    money=admission,
                ),
                # The fallback runs this same CLI, so a run it answers names that engine and a
                # Worker that switches between it and the roster keeps one partition (#1054).
                fallback_engine=FallbackEngine(
                    kind="claude-code",
                    model=agent_model,
                    trust_generation=claude_trust.generation,
                ),
                clock=_utcnow,
                claude=roster_claude,
                cli_sandbox=cli_mission_sandbox,
                hidden=hidden,
                files=files.resolve,
                wrap=mission_wrap,
                repos=tuple(sorted(repositories)),
                code=code_missions,
                money=admission,
                # #279: this roster is Claude Code (``CheckedInClaude``) or the CLI fallback, so
                # every dispatch can take an input while it runs.
                live=True,
            )
    if missions is None:
        # No roster: a mission is one ask over the tally, still outside the Core's pool (#154).
        missions = AskHarness(built_agent, clock=_utcnow, money=admission)
    calibrator = load_calibration(calibration) if calibration is not None else None
    wired = _wire(
        sandbox_root,
        store=directory.store if directory is not None else None,
        files=files,
        clock=clock or _utcnow,
        sleep=sleep if sleep is not None else (_clock_sleeper(clock) if clock else None),
        agent=core_agent,
        calibrator=calibrator,
        plugins=plugin_files,
        live=live,
        harness=missions,
        backups=backups,
        default_zone=default_zone,
        engine_ready=(lambda: _engine_ready(manager)) if manager else None,
        missions_inbox=missions_inbox,
        mission_repos=repositories,
        mission_budget=mission_budget,
        profiling=wiring,
        # The money ledger (#157) and the shadow record log (#160) close with the stores.
        extra_close=(
            (*shadowing.closers, budget.close) if budget is not None else shadowing.closers
        ),
        join_outcome=shadowing.join,
    )
    return _app(
        wired,
        auth=authenticator,
        data_dir=directory,
        inference=_tally(built_agent),
        engine_settings=manager,
        engine_profiles=manager,
        engines=_refusal_engines(
            manager, agent_instance, built_agent, agent, agent_trust, agent_clear
        ),
        profiling=profiling,
    )


def _with_cassette(
    agent: Agent,
    store: CassetteStore | None,
    inference: str,
    *,
    key: Callable[[AskRequest], str] | None = None,
) -> Agent:
    """A handed-in agent (tests) behind the same cassette ``build_agent`` would give a built one:
    ``record`` records its answers, ``replay`` answers from the cassette and never calls it.

    ``key`` is the cassette namespace of the leg being wrapped (#773 A01). Without one the store
    files the take under the plain request key, which is what the legacy S1 leg has always done and
    what a handed-in test engine still gets.
    """
    if store is None:
        return agent
    if inference == "replay":
        return ReplayAgent(store, clock=_utcnow, key=key)
    return ReplayAgent(store, inner=agent, clock=_utcnow, key=key)


def _local_leg(
    manager: EngineManager, store: CassetteStore | None, inference: str
) -> Callable[[], Agent | None]:
    """The optional local engine as the router asks for it, behind the cassette (#773 A02).

    Replay is the mode that promises no real network, and a bound local engine is a real network
    peer however local it is: ``127.0.0.1`` is a socket, not a recording. So in ``replay`` the leg
    is a cassette wrapper with **no inner agent at all** — a local answer that was never recorded
    is a ``ReplayMiss``, and there is no live engine underneath it for a fallback to reach. In
    ``record`` the bound engine is the inner agent, so a local answer is taken like any other and a
    take made with the local leg in use can be replayed in both directions afterwards.

    The wrapper is built per ask, around the engine that is bound at that moment: the binding can
    change between two asks (attach, re-point, detach), and a wrapper holding yesterday's agent
    would record against an engine that is no longer the one answering.

    ``None`` still means "nothing is attached". The router's no-local branch and the shadow
    store's "no engine" skip read the manager rather than this wrapper, so an install that never
    added a local model behaves exactly as it did before #773.
    """
    if store is None or inference == "live":
        return lambda: manager.local_agent

    def local() -> Agent | None:
        agent = manager.local_agent
        if agent is None:
            return None
        # One ask freezes policy, binding and deadline (§8.1), and the router asks for this leg
        # once per ask, so reading the view here names the engine that ask is about to use rather
        # than one that merely happened to be bound when the process was wired.
        key = _local_key(manager.routing())
        if inference == "replay":
            return ReplayAgent(store, clock=_utcnow, key=key)
        return ReplayAgent(store, inner=agent, clock=_utcnow, key=key)

    return local


def _local_key(view: RoutingView) -> Callable[[AskRequest], str]:
    """The local leg's key, frozen from the view of the ask it belongs to (#773 A01, A02).

    The binding moves under a running process, so an identity captured at build time would name
    yesterday's model. The view the router froze for this ask is the right moment: a re-point that
    lands mid-ask cannot file an answer under an engine that did not give it, and the next ask
    reads the view again and starts a new namespace.
    """
    provider = view.local.provider
    model = view.local.model or ""
    base_url = view.local.base_url or ""
    policy_version = view.settings.policy_version

    def key(request: AskRequest) -> str:
        return local_request_key(
            request,
            provider=provider,
            model=model,
            base_url=base_url,
            policy_version=policy_version,
        )

    return key


def _api_leg(
    manager: EngineManager, store: CassetteStore | None, inference: str
) -> Callable[[], Agent | None]:
    """The API peer as the router asks for it: the main slot's own binding (#773 R11).

    With routing on, the router must not reach the API peer through the runtime agent's ask: that
    dispatches an Options shape to S1 and even lets a failed S1 be answered by main inside one leg,
    so a routed ask would have a hidden third engine and the counts would name an engine that did
    not answer. This peer asks the main slot only, and keeps the same cassette wrap the chain below
    has, so record and replay still file the answer under the API leg (A02): routing decides which
    binding answers, never how the answer is kept.

    The wrap names the engine as well (#773 A01): a take is filed under the main slot's adapter,
    model and endpoint, the same treatment the local leg got, so an ``openai`` recording cannot be
    replayed as a ``claude-code`` main's answer. An install that hands no store in gets the plain
    agent, exactly as before.

    ``None`` is the honest absence of a peer: an install with no main engine has nothing for the
    local model to fall back to, so the router is not offered a target that cannot answer.
    """

    def api() -> Agent | None:
        main = manager.agent.main_peer()
        if main is None:
            return None
        if store is None:
            return main
        return _with_cassette(main, store, inference, key=_api_key(manager, main.name))

    return api


def _api_key(manager: EngineManager, adapter: str) -> Callable[[AskRequest], str]:
    """The API leg's key, frozen from the main slot's binding at the moment of the ask (#773 A01).

    Read per ask, for the reason the local key gives: the owner re-points the main slot without a
    restart, and an identity captured at build time would file a new engine's answer under the old
    engine's namespace. ``views()`` is the reading the settings surface itself shows the owner, so
    what a take names is what the owner sees configured rather than a private copy of it.

    A CLI or the gateway may name no model and no endpoint; the key then carries the adapter alone
    and the empty strings say so instead of being filled in from a guess.
    """
    main = next((view for view in manager.views() if view.slot == "main"), None)
    model = (main.model or "") if main is not None else ""
    base_url = (main.base_url or "") if main is not None else ""
    policy_version = manager.routing().settings.policy_version

    def key(request: AskRequest) -> str:
        return api_request_key(
            request,
            adapter=adapter,
            model=model,
            base_url=base_url,
            policy_version=policy_version,
        )

    return key


def _tally(agent: Agent) -> Callable[[], Any] | None:
    """The agent's call tally for ``/_local/status`` (PPMA#324)."""
    return agent.snapshot if isinstance(agent, TallyAgent) else None


def _engine_ready(manager: EngineManager) -> bool:
    """Whether at least one engine could answer now (#773 §9).

    A local model is optional, so readiness is "either target is usable": an install with only
    the API configured is ready, and so is one with only a working local model. Emptiness is the
    only not-ready answer, which keeps the connection light honest when the owner drops the API.

    "API" here is ``RoutingView.api_ready``, which means the ``main`` slot is configured — and the
    main slot may be a CLI or the JiuwenSwarm gateway as well as an HTTP API. Readiness therefore
    never claims an HTTP peer answers, and the local engine is never the candidate it names
    (#773 E03).
    """
    view = manager.routing()
    return view.api_ready or (view.settings.enabled and manager.local_agent is not None)


def _fallback_engine_from(manager: EngineManager) -> FallbackEngine:
    """The configured main engine as a fallback identity (#1054).

    A manager with no ``main`` view -- before the slot is materialised, or a state that keys
    slots otherwise -- reads like an unconfigured slot: the fallback run goes on and records the
    bare identity, never a ``StopIteration`` that fails the mission on an identity lookup (F5).
    """
    view = next((item for item in manager.views() if item.slot == "main"), None)
    if view is None or view.kind is None:
        return FallbackEngine()
    trust = EngineTrust.of(TrustLevel(view.trust), view.cleared)
    return FallbackEngine(
        kind=view.kind,
        slot="main" if view.kind in {"openai", "jiuwenswarm-a2a"} else None,
        model=view.model,
        trust_generation=trust.generation,
    )


def _refusal_engines(
    manager: EngineManager | None,
    agent_instance: Agent | None,
    built_agent: Agent,
    kind: str,
    trust: str | None,
    clear: Sequence[str] | None,
) -> Callable[[], list[dict[str, Any]]]:
    """What the durable refusal list is marked against (#559): each engine's cleared labels.

    The configured slots when the app manages engines; otherwise the one handed-in or built
    engine's pinned trust, the same value its ``ClearedAgent`` refuses with.
    """
    if manager is not None:

        def configured() -> list[dict[str, Any]]:
            return [
                {"engine": view.kind, "cleared": list(view.cleared)}
                for view in manager.views()
                if view.kind
            ]

        return configured
    if agent_instance is not None:
        resolved = engine_trust("handed-in", level=trust or "local", cleared=clear)
        name = agent_instance.name
    else:
        resolved = engine_trust(kind, level=trust, cleared=clear)
        name = built_agent.name
    cleared = sorted(resolved.cleared)

    def single() -> list[dict[str, Any]]:
        return [{"engine": name, "cleared": list(cleared)}]

    return single
