#!/usr/bin/env python
"""A/B/C overhead benchmark for the internal profiler (#1530 §14.1).

The design doc's §14 gate is a measurement, not a claim: this script reproduces the comparison
it names over the same final code and the same offline fake workload.

Three arms differ only in the ``Profiler`` port the composition root injects:

``A``
    ``NO_PROFILING``: the stateless :data:`ppma.common.profiling.NULL_PROFILER` handed in directly.
``B``
    a real :class:`ppma.bootstrap.profile_collector.ProfileCollector` that is present (every call
    site resolves it) but disabled: no writer was ever started, ``set_enabled(False)``.
``C``
    the same collector enabled behind a real :class:`ppma.bootstrap.profile_writer.ProfileWriter`
    writing to a temporary file, so records are serialized, queued and written.

One measured sample is one *finite root*: the wall time between the start of the work that opens
a root trace and the moment that root's work has finished. Timing is always outside the profiler,
so the same sample exists in all three arms, and it never uses ``Runtime.settle`` (which sleeps
between polls and would swamp a sub-millisecond delta). How a root is driven depends on where its
root trace is really opened:

* ``noop``, ``ingest``, ``wake`` are submitted through the Runtime's lane queue (the same
  ``Lane.submit`` the API path uses) and timed until that item's lane future settles — the lane
  worker is what opens ``runtime.accept`` and adopts the trace.
* ``mission`` is timed around ``run_dispatch`` inside the detached ``missions.execution`` root that
  the Missions executor itself opens; no lane is involved in a dispatch that already ran.
* ``repair`` is timed around one direct agent ask inside the ``runtime.accept`` + ``model.ask``
  scopes ``Asks`` would open; the shape failure, the re-ask and its ``engine.repair`` span all
  happen inside the real adapter, which the harness cannot reach through a fake agent.

Workload kinds (fixed by the doc, cycled in this order):

``noop``
    a model-free timer the Core has no rule for (``Core._timer`` -> ``_noop``): 0 model calls.
``ingest``
    one event through the real ingest pipeline with a ``noise`` gate verdict, so it commits
    nothing and queues no wake: 1 model call (the gate).
``wake``
    one Commander wake (``SurfaceChangedTrigger``) over a pending ``surface/wake`` record and the
    space's real version — the trigger ``Runtime.wake_due`` builds — so the Commander really
    decides and really asks the model: 1 model call.
``mission``
    one ``run_dispatch`` (harness -> artifact check -> stage) under the detached
    ``missions.execution`` root the Missions executor opens: 1 harness run.
``repair``
    one ``OpenAIAgent`` ask whose first answer breaks its shape, so the adapter's one re-ask and
    its ``engine.repair`` span run against a fake chat-completions transport (no network):
    2 POSTs.

Every kind's model calls are counted per root and checked against those expectations, so the
summary shows the workload hit the paths it claims rather than asserting it.

Two graph limitations are disclosed in ``docs/specs/internal-profiling-benchmark.md`` and repeated
in the summary: this graph wires no plug-ins, so no rule ever issues a command and the one pending
wake record is written directly (same store ``commit`` call and same record shape as
``core/commander/wakes.py``); and the fake agent never re-asks, so ``repair`` opens the two scopes
a real ``Asks`` call would open around its model call.

The fake model sleeps a fixed 20 ms and reports fixed, checkable usage (input 100 / output 20 /
cache-read 60). Every number this script prints came from its own run; nothing is copied from the
design doc. The app graph is wired by hand over in-memory stores and a throwaway temp directory
(it mirrors ``bootstrap``'s ``fake`` profile) so that a temp file is the only thing this script
ever writes outside ``--out``.

Run::

    uv run --locked python scripts/profile_benchmark.py --out /tmp/ppma-profile-bench
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ppma.bootstrap.profile_collector import ProfileCollector
from ppma.bootstrap.profile_writer import ProfileWriter
from ppma.bootstrap.profiling import provider_observer
from ppma.bootstrap.wiring import wire_core
from ppma.common.profiling import (
    NO_PROFILING,
    Component,
    Profiler,
    ProfilingWiring,
    UsageSource,
)
from ppma.core.calibration import FixedCalibrator
from ppma.core.commander.wakes import WAKE_PREFIX, wake_key
from ppma.core.commit import Committer
from ppma.core.triggers import (
    BACKGROUND,
    EventTrigger,
    SurfaceChangedTrigger,
    TimerTrigger,
)
from ppma.hyper_agent.adapters.agents.call_policy import CallPolicyAgent
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.llm_client import LLMClient
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from ppma.hyper_agent.ports import AskRequest, JsonShape
from ppma.hyper_agent.ports.harness import (
    Budget,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
)
from ppma.hyper_agent.ports.types import Usage
from ppma.missions.roots import detached_root
from ppma.missions.sandbox import Sandbox
from ppma.missions.worker import run_dispatch
from ppma.runtime.lanes import Lane, LaneItem
from ppma.runtime.service import Runtime
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid

NOT_MEASURED: tuple[str, ...] = (
    "real provider network jitter: the model is a fixed 20 ms fake, so no HTTP, DNS, TLS or "
    "provider latency is in any arm",
    "provider streaming, retries and rate limiting: one completion per ask, no 429/5xx path",
    "the API/HTTP layer: this repository has no api-component span, so no ASGI request is "
    "measured; the measured surface is Runtime, lanes, Core, Ingestor, Commander, agents and "
    "Missions",
    "a rule-driven wake: this graph wires no plug-ins, so no rule issues a command; the pending "
    "surface/wake record a wake root consumes is written directly, with the same store commit "
    "call and record shape core/commander/wakes.py reads",
    "the profiler's own writer flush timer under a full disk, rotation and backup pruning: only "
    "a healthy temp filesystem is measured",
    "long-run memory growth: queue depth and active traces are sampled, RSS is not",
)
"""What this benchmark deliberately does not measure, kept in the summary next to the numbers."""

REPO_ROOT = Path(__file__).resolve().parent.parent
"""The checkout this script belongs to, used only for the OFF-path source check."""

ARMS: tuple[str, ...] = ("A", "B", "C")
"""The three configurations, in the order the doc names them."""

KINDS: tuple[str, ...] = ("noop", "ingest", "wake", "mission", "repair")
"""The workload kinds, cycled one per root so every batch has the doc's fixed mix."""

SPACE = "bench"
"""The space most items run in; a wake item gets its own so its surface change is unreviewed."""

MODEL_DELAY_S = 0.020
"""The fixed fake-model latency the doc asks for (20 ms)."""

MODEL_USAGE = Usage(
    input_tokens=100,
    output_tokens=20,
    cache_read_tokens=60,
    cache_write_tokens=0,
    cost_usd=0.0,
    cost_known=False,
)
"""The fixed, checkable usage every fake model call reports (#1530 §8, T08)."""

MISSION_USAGE = Usage(
    input_tokens=100,
    output_tokens=20,
    cache_read_tokens=60,
    cache_write_tokens=0,
    cost_usd=0.0,
    cost_known=False,
)
"""The fixed usage of one fake mission worker."""

_REPAIR_QUESTION = re.compile(r"benchmark repair \d+")
"""The per-ask identity ``RepairTransport`` uses to tell a first answer from a repair."""

REPAIR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}


# --------------------------------------------------------------------------- environment


def _command(*argv: str) -> str | None:
    """The first line of a command's stdout, or ``None`` when it cannot run here."""
    output = _command_all(*argv)
    if output is None:
        return None
    lines = output.splitlines()
    return lines[0].strip() if lines else None


def _command_all(*argv: str) -> str | None:
    """A command's whole stdout, or ``None`` when it cannot run here."""
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done else None


def _cpu_brand() -> str:
    if sys.platform == "darwin":
        found = _command("sysctl", "-n", "machdep.cpu.brand_string")
        return found or platform.processor() or "unknown"
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.is_file():
        for line in cpuinfo.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    return platform.processor() or "unknown"


def _filesystem(path: Path) -> dict[str, str]:
    """The mount point and filesystem type holding ``path``, best effort and portable."""
    resolved = path.resolve()
    info = {"path": str(resolved), "mount": "unknown", "fstype": "unknown", "device": "unknown"}
    try:
        stats = os.statvfs(resolved)
        info["block_size"] = str(stats.f_frsize)
    except OSError:
        pass
    df = _command_all("df", "-P", str(resolved))
    rows = [line for line in df.splitlines() if line.strip()] if df else []
    if len(rows) >= 2:
        # The last row is this path's; the first is the header. A mount point may hold spaces.
        parts = rows[-1].split(None, 5)
        if len(parts) >= 6:
            info["device"] = parts[0]
            info["size_1k_blocks"] = parts[1]
            info["available_1k_blocks"] = parts[3]
            info["mount"] = parts[5]
    mounts = _command_all("mount")
    if mounts and info["mount"] != "unknown":
        best = ""
        for line in mounts.splitlines():
            if " on " not in line:
                continue
            _, _, right = line.partition(" on ")
            target = right.rsplit(" (", 1)[0]
            # ``mount`` prints ``<device> on <target> (<fstype>, local, ...)``.
            kind = right.partition("(")[2].partition(",")[0].strip()
            if resolved.is_relative_to(Path(target)) and len(target) >= len(best):
                best = target
                info["fstype"] = kind or "unknown"
    return info


def _sha() -> dict[str, Any]:
    head = _command("git", "rev-parse", "HEAD")
    status = _command_all("git", "status", "--porcelain")
    return {
        "head": head or "unknown",
        "dirty": bool(status),
        "dirty_files": len(status.splitlines()) if status else 0,
    }


def environment(out: Path) -> dict[str, Any]:
    return {
        "machine": platform.machine(),
        "chip": _cpu_brand(),
        "cpu_count": os.cpu_count(),
        "os": platform.platform(),
        "python": sys.version.split()[0],
        "python_implementation": platform.python_implementation(),
        "build": _sha(),
        "output_filesystem": _filesystem(out),
        "temp_filesystem": _filesystem(Path(tempfile.gettempdir())),
        "load_average": list(os.getloadavg()) if hasattr(os, "getloadavg") else None,
        "run_started_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


# --------------------------------------------------------------------------- the fake workload


class FixedLatencyAgent:
    """A ``FakeAgent`` behind a fixed sleep that reports fixed, checkable usage.

    The doc fixes a ~20 ms fake-model latency so the comparison is not dominated by a random
    provider; the sleep is the model stand-in and is identical in every arm.
    """

    def __init__(self, inner: FakeAgent, delay_s: float, usage: Usage) -> None:
        self._inner = inner
        self._delay_s = delay_s
        self._usage = usage
        self.asks = 0

    @property
    def name(self) -> str:
        return f"{self._inner.name}+fixed-latency"

    @property
    def requests(self) -> list[AskRequest]:
        return self._inner.requests

    async def ask(self, request: AskRequest) -> Any:
        await asyncio.sleep(self._delay_s)
        self.asks += 1
        answer = await self._inner.ask(request)
        return replace(answer, usage=self._usage, calls=1)


class FixedHarness:
    """A fake mission worker: a fixed sleep plus a fixed, checkable staged result."""

    def __init__(self, workspace: Path, delay_s: float, usage: Usage) -> None:
        self._workspace = workspace
        self._delay_s = delay_s
        self._usage = usage
        self.runs = 0

    @property
    def name(self) -> str:
        return "bench-fixed-harness"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        await asyncio.sleep(self._delay_s)
        self.runs += 1
        note = self._workspace / "report.txt"
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text("benchmark mission report\n", encoding="utf-8")
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=DispatchOutcome.COMPLETED,
            report="benchmark mission report",
            evidence=("benchmark: one fixed stage result",),
            artifacts=(),
            log="benchmark mission log",
            proposed_delta=None,
            usage=self._usage,
            provenance=_provenance(),
        )


def _provenance() -> Any:
    from ppma.hyper_agent.ports import ModelProvenance

    return ModelProvenance(adapter="bench", model=None, at=_utcnow())


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _event(index: int) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="notes.page_saved",
        space=f"b{index}",
        source=Source(app="notes", app_version="0.1.0"),
        occurred_at=_utcnow(),
        payload={"title": f"bench {index}"},
    )


def _noise_gate(_: AskRequest) -> dict[str, Any]:
    """A gate answer that commits nothing, so an ingest root queues no wake behind it."""
    return {"verdict": "noise", "categories": [], "reason": "benchmark noise"}


def _ask_key(body: dict[str, Any]) -> str:
    """The benchmark question a chat-completions body carries, as the per-ask identity."""
    messages = body.get("messages")
    if not isinstance(messages, list):
        return ""
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, str) and "benchmark repair" in content:
            match = _REPAIR_QUESTION.search(content)
            if match is not None:
                return match.group(0)
    return ""


class RepairTransport:
    """A fake chat-completions transport: every first answer breaks the requested shape.

    ``LLMClient.post`` is a *blocking* callable run in a worker thread, so the fixed model
    latency is a ``time.sleep`` and the return value is the raw JSON body a provider would send.
    Answers alternate invalid/valid so every ``ask`` costs exactly two POSTs: one failing shape
    check and one successful repair.
    """

    def __init__(self, delay_s: float, usage: Usage) -> None:
        self._delay_s = delay_s
        self._usage = usage
        self.posts = 0
        self._seen: set[str] = set()
        self._lock = threading.Lock()

    def __call__(
        self,
        url: str,
        headers: dict[str, str],
        body: dict[str, Any],
        timeout: float,
    ) -> dict[str, Any]:
        del url, headers, timeout
        time.sleep(self._delay_s)
        # Concurrent asks interleave, so the first/repair answer is chosen per ask, keyed by the
        # question the body carries; a global counter would hand two asks the same phase.
        key = _ask_key(body)
        with self._lock:
            first = key not in self._seen
            self._seen.add(key)
            self.posts += 1
        text = '{"nope": 1}' if first else '{"ok": true}'
        return {
            "id": f"chatcmpl-{self.posts}",
            "model": "bench-fixed",
            "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": self._usage.input_tokens,
                "completion_tokens": self._usage.output_tokens,
                "prompt_tokens_details": {"cached_tokens": self._usage.cache_read_tokens or 0},
            },
        }


# --------------------------------------------------------------------------- one arm's app


@dataclass
class Arm:
    """One configuration: its profiler wiring plus the app wired over it."""

    name: str
    root: Path
    wiring: ProfilingWiring
    collector: ProfileCollector | None = None
    writer: ProfileWriter | None = None
    log_path: Path | None = None
    runtime: Runtime | None = None
    core: Any = None
    router: Any = None
    agent: FixedLatencyAgent | None = None
    lanes: dict[str, Lane] = field(default_factory=dict)
    state: Any = None
    repair_agent: Any = None
    harness: FixedHarness | None = None
    transport: RepairTransport | None = None
    started: threading.Thread | None = None
    baseline_tasks: int = 0
    asks_seen: int = 0


def _profiling_for(
    name: str, root: Path
) -> tuple[ProfilingWiring, ProfileCollector | None, ProfileWriter | None, Path | None]:
    """The only difference between the arms: which ``Profiler`` the wiring carries."""
    if name == "A":
        return NO_PROFILING, None, None, None
    if name == "B":
        collector = ProfileCollector(run_id=new_ulid())
        collector.set_enabled(False)
        return (
            ProfilingWiring(
                profiler=collector,
                usage_source=UsageSource.ADAPTER_AGGREGATE,
                engine_kind="fake",
            ),
            collector,
            None,
            None,
        )
    collector = ProfileCollector(run_id=new_ulid())
    log_path = root / "profile.jsonl"
    writer = ProfileWriter(log_path)
    writer.start()
    collector.set_writer(writer)
    collector.set_enabled(True)
    return (
        ProfilingWiring(
            profiler=collector,
            usage_source=UsageSource.ADAPTER_AGGREGATE,
            engine_kind="fake",
        ),
        collector,
        writer,
        log_path,
    )


def build_arm(name: str, root: Path, delay_s: float) -> Arm:
    """Wire the real Core + Runtime over in-memory stores, exactly as ``bootstrap`` does."""
    wiring, collector, writer, log_path = _profiling_for(name, root)
    ledger = InMemoryEventLedger()
    state = InMemoryStateStore()
    committer = Committer(ledger, state, clock=_utcnow)
    fake = FakeAgent({"ingest.gate": _noise_gate}, clock=_utcnow)
    agent = FixedLatencyAgent(fake, delay_s, MODEL_USAGE)
    wired = wire_core(
        committer,
        state,
        ledger,
        agent,
        calibrator=FixedCalibrator(),
        clock=_utcnow,
        ids=new_ulid,
        profiling=wiring,
    )
    runtime = Runtime(
        wired.core,
        wired.router,
        ledger,
        wired.harness,
        Sandbox(root / "sandbox"),
        clock=_utcnow,
        state=state,
        profiling=wiring,
    )
    lanes = getattr(runtime, "_lanes", None)
    if not isinstance(lanes, dict) or "background" not in lanes:
        raise RuntimeError("Runtime._lanes changed shape; the benchmark needs its lane queue")
    transport = RepairTransport(delay_s, MODEL_USAGE)
    client = LLMClient(
        base_url="http://127.0.0.1:1/v1",
        model="bench-fixed",
        post=transport,
        timeout=5.0,
        on_usage=provider_observer(wiring),
    )
    repair = CallPolicyAgent(
        OpenAIAgent(client, clock=_utcnow, profiling=wiring),
        clock=_utcnow,
        profiling=wiring,
    )
    workspace = root / "space"
    return Arm(
        name=name,
        root=root,
        wiring=wiring,
        collector=collector,
        writer=writer,
        log_path=log_path,
        runtime=runtime,
        core=wired.core,
        router=wired.router,
        agent=agent,
        lanes=lanes,
        repair_agent=repair,
        harness=FixedHarness(workspace, delay_s, MISSION_USAGE),
        transport=transport,
        state=state,
    )


# --------------------------------------------------------------------------- the workload items


async def item_noop(arm: Arm, index: int) -> None:
    """A model-free root: the Core has no rule for this timer, so it asks nothing."""
    trigger = TimerTrigger(
        space=SPACE,
        timer_id=f"bench-noop-{index}",
        fired_at=_utcnow(),
        payload={"kind": "benchmark.no_such_timer"},
    )
    await arm.lanes[BACKGROUND.name].submit(LaneItem(trigger=trigger))


async def item_ingest(arm: Arm, index: int) -> None:
    """One event through the real ingest pipeline, recorded the way the doorbell records it."""
    message = _event(index)
    ingested = await arm.core.ingest(message)
    lane_name = await arm.router.route(message)
    if lane_name is None:
        raise RuntimeError("the router sent the benchmark event nowhere")
    trigger = EventTrigger(space=message.space, seq=ingested.entry.seq, message=message)
    await arm.lanes[lane_name].submit(LaneItem(trigger=trigger))


async def setup_wake(arm: Arm, index: int) -> None:
    """Ingest one event and leave one ``surface/wake/*`` record pending (unmeasured).

    A wake in a real deployment appears because a rule-driven commit changed a reviewed surface.
    This graph wires no plug-ins, so no rule ever issues a command and nothing would ever be
    pending; the record below is therefore written directly, with the same state-store ``commit``
    call and the same record shape ``core/commander/wakes.py`` reads (``kinds``/``refs``/``at``).
    The event is ingested first so the wake's refs resolve to a real entry.

    This is the one place the benchmark writes storage outside the Committer. It is preparation,
    never measured, and it is the same in all three arms.
    """
    message = _event(index)
    await arm.core.ingest(message)
    await arm.state.commit(
        message.space,
        [
            StateChange(
                key=wake_key(f"bench-{index}"),
                value={
                    "kinds": ["surface_change"],
                    "refs": [message.id],
                    "at": _utcnow().isoformat(),
                },
            )
        ],
        CommitProvenance(
            actor="benchmark",
            trigger=message.id,
            decision_id=None,
            basis=(message.id,),
            at=_utcnow(),
        ),
    )


async def item_wake(arm: Arm, index: int) -> None:
    """One Commander wake over the pending surface change ``setup_wake`` left behind.

    The trigger is built exactly as ``Runtime.wake_due`` builds it — the real pending record keys
    and the space's real version — so the Commander really decides on an unreviewed change.
    """
    space = f"b{index}"
    pending = await arm.state.list(space, prefix=WAKE_PREFIX)
    if not pending:
        raise RuntimeError("the benchmark event left no pending wake record")
    trigger = SurfaceChangedTrigger(
        space=space,
        diff=tuple(record.key for record in pending),
        at=_utcnow(),
        version=await arm.state.version(space),
    )
    await arm.lanes[BACKGROUND.name].submit(LaneItem(trigger=trigger))


async def item_mission(arm: Arm, index: int) -> None:
    """One multi-stage mission: harness -> artifact check -> stage, under the real root shape."""
    assert arm.harness is not None
    envelope = DispatchEnvelope(
        dispatch_id=f"bench-dispatch-{index}",
        goal="stage a benchmark report",
        completion_criteria=("a report is staged",),
        context=(),
        tool_scope=(),
        budget=Budget(max_wall_seconds=30),
        deadline=None,
        stop_conditions=(),
        workspace=arm.root / "space",
    )
    with detached_root(arm.wiring.profiler, "missions.execution", None):
        await run_dispatch(arm.harness, envelope, clock=_utcnow, profiling=arm.wiring)


async def item_repair(arm: Arm, index: int) -> None:
    """One ask whose first answer breaks its shape: the adapter's one re-ask really runs.

    The two scopes opened here are the ones ``Asks`` opens around a model call
    (``model.ask``); the shape failure, the re-ask and its ``engine.repair`` span are all inside
    the real adapter, which the harness cannot reach through the fake agent (it never re-asks).
    """
    assert arm.repair_agent is not None
    request = AskRequest(
        task="benchmark.repair",
        instructions="answer with JSON",
        question=f"benchmark repair {index}",
        shape=JsonShape(schema=REPAIR_SCHEMA),
    )
    profiler: Profiler = arm.wiring.profiler
    with (
        profiler.trace("runtime.accept"),
        profiler.span("model.ask", component=Component.HYPER_AGENT),
    ):
        await arm.repair_agent.ask(request)


ITEMS: dict[str, Callable[[Arm, int], Awaitable[None]]] = {
    "noop": item_noop,
    "ingest": item_ingest,
    "wake": item_wake,
    "mission": item_mission,
    "repair": item_repair,
}

SETUPS: dict[str, Callable[[Arm, int], Awaitable[None]]] = {"wake": setup_wake}
"""Per-kind preparation that runs *outside* the timed region (and outside any root scope)."""

EXPECTED_CALLS: dict[str, int] = {
    "noop": 0,
    "ingest": 1,
    "wake": 1,
    "mission": 1,
    "repair": 2,
}
"""The model calls each root must make; checked from real counters, never assumed."""


def _model_calls(arm: Arm) -> int:
    """Every fake model touch this arm has made: agent asks, transport POSTs, harness runs."""
    calls = arm.agent.asks if arm.agent is not None else 0
    calls += arm.transport.posts if arm.transport is not None else 0
    calls += arm.harness.runs if arm.harness is not None else 0
    return calls


async def run_root(arm: Arm, kind: str, index: int) -> tuple[float, int]:
    """Run one workload item: its root latency in nanoseconds and the model calls it made."""
    setup = SETUPS.get(kind)
    if setup is not None:
        await setup(arm, index)
    before_calls = _model_calls(arm)
    started = time.perf_counter_ns()
    await ITEMS[kind](arm, index)
    latency = time.perf_counter_ns() - started
    return float(latency), _model_calls(arm) - before_calls


# --------------------------------------------------------------------------- measuring


def percentile(values: Sequence[float], fraction: float) -> float:
    """The nearest-rank percentile of ``values`` (0-100 style ``fraction`` in 0..1).

    The rank is ``ceil(fraction * n)`` clamped to the sample, which is what nearest-rank means.
    Adding a half and rounding selected the *next* rank whenever ``fraction * n`` was an odd
    integer, so p50 of six samples was the fourth rather than the third (F26). For the 1000 and
    200 sample sizes this script uses, every fraction lands on an integer and no recorded number
    changes.
    """
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, min(len(ordered), math.ceil(fraction * len(ordered))))
    return ordered[rank - 1]


def stats(samples_ns: Sequence[float]) -> dict[str, float]:
    if not samples_ns:
        return {"count": 0}
    ms = [value / 1_000_000 for value in samples_ns]
    return {
        "count": len(ms),
        "min_ms": round(min(ms), 4),
        "p50_ms": round(percentile(ms, 0.50), 4),
        "p95_ms": round(percentile(ms, 0.95), 4),
        "p99_ms": round(percentile(ms, 0.99), 4),
        "max_ms": round(max(ms), 4),
        "mean_ms": round(statistics.fmean(ms), 4),
        "stdev_ms": round(statistics.stdev(ms), 4) if len(ms) > 1 else 0.0,
    }


@dataclass
class Sample:
    arm: str
    concurrency: int
    round: int
    kind: str
    latency_ns: float
    cpu_ns: float
    model_calls: int
    queue_depth: int
    active_traces: int


async def run_batch(
    arm: Arm, kinds: Sequence[str], concurrency: int, round_index: int
) -> list[Sample]:
    """Run ``len(kinds)`` roots at ``concurrency`` and return one sample per root."""
    samples: list[Sample] = []
    cpu_start = time.process_time_ns()

    async def one(index: int, kind: str) -> Sample:
        before_cpu = time.process_time_ns()
        latency, model_calls = await run_root(arm, kind, index)
        after_cpu = time.process_time_ns()
        return Sample(
            arm=arm.name,
            concurrency=concurrency,
            round=round_index,
            kind=kind,
            latency_ns=latency,
            cpu_ns=float(after_cpu - before_cpu),
            model_calls=model_calls,
            queue_depth=arm.writer.queue_depth if arm.writer is not None else 0,
            active_traces=arm.collector.active_traces if arm.collector is not None else 0,
        )

    if concurrency == 1:
        for offset, kind in enumerate(kinds):
            samples.append(await one(offset, kind))
    else:
        for start in range(0, len(kinds), concurrency):
            wave = kinds[start : start + concurrency]
            samples.extend(
                await asyncio.gather(
                    *(one(start + offset, kind) for offset, kind in enumerate(wave))
                )
            )

    if concurrency > 1:
        # Process CPU time cannot be attributed to one root inside a concurrent wave, so
        # the batch total is amortised equally and the report says so.
        share = (time.process_time_ns() - cpu_start) / len(samples)
        for sample in samples:
            sample.cpu_ns = share
    return samples


def _kind_cycle(count: int, enabled: Sequence[str]) -> list[str]:
    return [enabled[index % len(enabled)] for index in range(count)]


def _abba(round_index: int) -> tuple[str, ...]:
    """The arm order of one round: rotated and reversed so no arm keeps a position."""
    order = ARMS[round_index % len(ARMS) :] + ARMS[: round_index % len(ARMS)]
    return tuple(reversed(order)) if round_index % 2 else order


# --------------------------------------------------------------------------- logging helpers


def _profile_facts(log_path: Path | None) -> dict[str, Any]:
    """Read the arm's own log back: what was written, at which size, with which usage."""
    facts: dict[str, Any] = {
        "exists": False,
        "bytes": 0,
        "records": 0,
        "events": {},
        "trace_summaries": 0,
        "span_ends": 0,
        "usage_atoms": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "partial_traces": 0,
        "dropped_in_summaries": 0,
        "max_record_bytes": 0,
    }
    if log_path is None or not log_path.exists():
        return facts
    facts["exists"] = True
    facts["bytes"] = log_path.stat().st_size
    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        facts["records"] += 1
        facts["max_record_bytes"] = max(facts["max_record_bytes"], len(line))
        event = str(record.get("event"))
        facts["events"][event] = facts["events"].get(event, 0) + 1
        if event == "trace_summary":
            facts["trace_summaries"] += 1
            facts["partial_traces"] += 1 if record.get("partial") else 0
            facts["dropped_in_summaries"] += int(record.get("dropped_records") or 0)
        elif event == "span_end":
            facts["span_ends"] += 1
        elif event == "model_usage":
            facts["usage_atoms"] += 1
            facts["input_tokens"] += int(record.get("input_tokens") or 0)
            facts["output_tokens"] += int(record.get("output_tokens") or 0)
            facts["cache_read_tokens"] += int(record.get("cache_read_tokens") or 0)
    return facts


def _writer_facts(
    writer: ProfileWriter | None, log_path: Path | None, elapsed_s: float
) -> dict[str, Any]:
    facts: dict[str, Any] = {
        "present": writer is not None,
        "queue_capacity": None,
        "queue_depth_end": 0,
        "dropped": 0,
        "accepted": 0,
        "written": 0,
        "drain_records_per_s": 0.0,
        "drain_bytes_per_s": 0.0,
        "state": "absent",
        "last_error_code": None,
    }
    if writer is None:
        return facts
    from ppma.bootstrap.profile_writer import QUEUE_CAPACITY

    written = writer.written_records
    size = log_path.stat().st_size if log_path is not None and log_path.exists() else 0
    facts.update(
        {
            "queue_capacity": QUEUE_CAPACITY,
            "queue_depth_end": writer.queue_depth,
            "dropped": writer.dropped_records,
            "accepted": written + writer.dropped_records,
            "written": written,
            "state": writer.state,
            "last_error_code": writer.last_error_code,
            "drain_records_per_s": round(written / elapsed_s, 1) if elapsed_s > 0 else 0.0,
            "drain_bytes_per_s": round(size / elapsed_s, 1) if elapsed_s > 0 else 0.0,
        }
    )
    return facts


def _profile_threads() -> int:
    return sum(1 for thread in threading.enumerate() if thread.name == "ppma-profile-writer")


# --------------------------------------------------------------------------- the run


@dataclass
class RoundResult:
    concurrency: int
    round: int
    arm: str
    samples: list[Sample]
    profile: dict[str, Any]
    writer: dict[str, Any]
    wall_s: float
    tasks_after: int
    timers_after: int | None
    shutdown_s: float
    threads_after: int
    profile_threads: int


def _started(arm: Arm) -> Runtime:
    """The arm's Runtime, which ``build_arm`` always sets (checked here so the type is narrowed)."""
    if arm.runtime is None:
        raise RuntimeError("arm has no Runtime; build_arm must have failed")
    return arm.runtime


def _agent_of(arm: Arm) -> FixedLatencyAgent:
    """The arm's fixed-latency agent, which ``build_arm`` always sets."""
    if arm.agent is None:
        raise RuntimeError("arm has no agent; build_arm must have failed")
    return arm.agent


async def measure(
    args: argparse.Namespace, workspace: Path, progress: Callable[[str], None]
) -> dict[str, Any]:
    per_round = max(1, args.roots // args.rounds)
    kinds = _kind_cycle(per_round, KINDS)
    results: list[RoundResult] = []
    structural: dict[str, dict[str, Any]] = {}

    for concurrency in args.concurrency_list:
        progress(
            f"concurrency {concurrency}: {args.warmup} warm-up roots per arm, then "
            f"{args.rounds} rounds x {per_round} roots per arm"
        )
        for arm_name in ARMS:
            warm = build_arm(arm_name, workspace / f"warm-{arm_name}-{concurrency}", args.delay_s)
            await _started(warm).start()
            await run_batch(warm, _kind_cycle(args.warmup, KINDS), 1, 0)
            await _shutdown(warm)
            progress(f"  {arm_name}: warm-up done ({_agent_of(warm).asks} model asks)")

        for round_index in range(args.rounds):
            for arm_name in _abba(round_index):
                root = workspace / f"{arm_name}-{concurrency}-r{round_index}"
                arm = build_arm(arm_name, root, args.delay_s)
                tasks_before = _task_count()
                timers_before = _timer_count()
                arm.baseline_tasks = tasks_before
                await _started(arm).start()
                started = time.perf_counter()
                samples = await run_batch(arm, kinds, concurrency, round_index)
                elapsed = time.perf_counter() - started
                profile = _profile_facts(arm.log_path)
                writer = _writer_facts(arm.writer, arm.log_path, elapsed)
                tasks_after = _task_count()
                timers_after = _timer_count()
                threads_after = threading.active_count()
                profile_threads = _profile_threads()
                shutdown_started = time.perf_counter()
                await _shutdown(arm)
                shutdown_s = time.perf_counter() - shutdown_started
                # After the stop, so a record still in the queue at the last root is counted: the
                # file and the writer's own totals then describe the same run.
                profile = _profile_facts(arm.log_path)
                writer = _writer_facts(arm.writer, arm.log_path, elapsed)
                result = RoundResult(
                    concurrency=concurrency,
                    round=round_index,
                    arm=arm_name,
                    samples=samples,
                    profile=profile,
                    writer=writer,
                    wall_s=round(elapsed, 3),
                    tasks_after=tasks_after,
                    timers_after=timers_after,
                    threads_after=threads_after,
                    profile_threads=profile_threads,
                    shutdown_s=round(shutdown_s, 4),
                )
                results.append(result)
                structural.setdefault(
                    f"{arm_name}@{concurrency}",
                    {
                        "writer_threads": [],
                        "log_created": [],
                        "tasks_after": [],
                        "timers_after": [],
                    },
                )
                structural[f"{arm_name}@{concurrency}"]["writer_threads"].append(profile_threads)
                structural[f"{arm_name}@{concurrency}"]["log_created"].append(profile["exists"])
                structural[f"{arm_name}@{concurrency}"]["tasks_after"].append(
                    tasks_after - arm.baseline_tasks
                )
                if timers_after is not None and timers_before is not None:
                    structural[f"{arm_name}@{concurrency}"]["timers_after"].append(
                        timers_after - timers_before
                    )
                progress(
                    f"  conc={concurrency} round={round_index} arm={arm_name}: "
                    f"{len(samples)} roots in {elapsed:.2f}s, "
                    f"records={profile['records']}, writer_threads={profile_threads}"
                )
                shutil.rmtree(root, ignore_errors=True)
    return {"results": results, "structural": structural, "per_round": per_round, "kinds": kinds}


ASYNCIO_SCHEDULING = re.compile(
    r"\b(call_later|call_at|call_soon|call_soon_threadsafe|create_task|ensure_future|"
    r"asyncio\.sleep|Timer)\b"
)
"""Constructs that would add a scheduled callback or task to the running loop."""

OFF_PATH_SOURCES: tuple[str, ...] = (
    "src/ppma/common/profiling.py",
    "src/ppma/bootstrap/profile_collector.py",
    "src/ppma/bootstrap/profile_writer.py",
)
"""The modules the OFF path can reach: the port, the collector, the writer."""


def _scheduling_constructs(root: Path) -> list[str]:
    """Every asyncio scheduling construct in the OFF-path modules, as ``file:line: match``.

    The doc's OFF path promises no new scheduled task. A global loop-timer count cannot show
    that on a shared event loop (it also holds every other component's timers, and they outlive
    a round), so the promise is checked where it is decidable — in the source the OFF path runs —
    and the measured count is reported next to it as supporting, noise-limited evidence.
    """
    found: list[str] = []
    for relative in OFF_PATH_SOURCES:
        path = root / relative
        if not path.is_file():
            found.append(f"{relative}: missing")
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            for match in ASYNCIO_SCHEDULING.finditer(line):
                found.append(f"{relative}:{number}: {match.group(0)}")
    return found


def _timer_count() -> int | None:
    """Pending asyncio timer handles, or ``None`` when the loop does not expose them.

    A private attribute is read on purpose: the doc's OFF path promises "no new timer", and a
    count is a measurement where reading the source is only an argument. The value is compared
    between arms, never reported as an absolute.
    """
    try:
        loop = asyncio.get_running_loop()
        scheduled = getattr(loop, "_scheduled", None)
        return len(scheduled) if scheduled is not None else None
    except RuntimeError:
        return None


def _task_count() -> int:
    try:
        return len(asyncio.all_tasks())
    except RuntimeError:
        return 0


async def _shutdown(arm: Arm) -> None:
    """Close the arm the way ``ProfilingController.shutdown`` does, then stop the Runtime."""
    if arm.collector is not None:
        arm.collector.set_enabled(False)
        arm.collector.close_all(status="benchmark_stopped")
        arm.collector.note_dropped("benchmark")
    if arm.writer is not None:
        arm.writer.stop()
        arm.collector.set_writer(None)  # type: ignore[union-attr]
    if arm.runtime is not None:
        await arm.runtime.stop()


# --------------------------------------------------------------------------- the sustained run


async def sustained(
    args: argparse.Namespace, workspace: Path, progress: Callable[[str], None]
) -> dict[str, Any]:
    """Drive a representative load for ``--sustained-seconds`` on the enabled arm (C)."""
    root = workspace / "sustained-C"
    arm = build_arm("C", root, args.delay_s)
    await _started(arm).start()
    concurrency = args.sustained_concurrency
    kinds = _kind_cycle(concurrency * 4, KINDS)
    samples: list[Sample] = []
    queue: list[int] = []
    active: list[int] = []
    written: list[int] = []
    elapsed = 0.0

    def sample() -> None:
        if arm.writer is not None:
            queue.append(arm.writer.queue_depth)
            written.append(arm.writer.written_records)
        if arm.collector is not None:
            active.append(arm.collector.active_traces)

    started = time.perf_counter()
    deadline = started + args.sustained_seconds
    while time.perf_counter() < deadline:
        batch = kinds[: concurrency * 2]
        samples.extend(await run_batch(arm, batch, concurrency, 0))
        sample()
        elapsed = time.perf_counter() - started
        if len(samples) % 200 == 0:
            progress(
                f"  sustained: {elapsed:.0f}s, {len(samples)} roots, "
                f"queue={queue[-1] if queue else 0}, active={active[-1] if active else 0}"
            )
    wall = time.perf_counter() - started

    writer_now = _writer_facts(arm.writer, arm.log_path, wall)
    collector_dropped = arm.collector.dropped_records if arm.collector is not None else 0
    active_peak = max(active) if active else 0
    queue_peak = max(queue) if queue else 0
    early = queue[: max(1, len(queue) // 6)]
    late = queue[-max(1, len(queue) // 6) :]
    early_active = active[: max(1, len(active) // 6)]
    late_active = active[-max(1, len(active) // 6) :]
    facts = _profile_facts(arm.log_path)
    await _shutdown(arm)
    # Read both back after the stop: the final flush and the writer's final state are what the
    # "writer keeps up" claim rests on.
    facts = _profile_facts(arm.log_path)
    writer_now = _writer_facts(arm.writer, arm.log_path, wall)
    return {
        "seconds": round(wall, 2),
        "requested_seconds": args.sustained_seconds,
        "concurrency": concurrency,
        "roots": len(samples),
        "roots_per_s": round(len(samples) / wall, 1) if wall else 0.0,
        "dropped_collector": collector_dropped,
        "dropped_writer": writer_now["dropped"],
        "writer_state": writer_now["state"],
        "dropped_total": collector_dropped + int(writer_now["dropped"]),
        "queue_peak": queue_peak,
        "queue_capacity": writer_now["queue_capacity"],
        "written_mid": written[len(written) // 2] if written else 0,
        "written_last": written[-1] if written else 0,
        "queue_mean_first": round(statistics.fmean(early), 2) if early else 0.0,
        "queue_mean_last": round(statistics.fmean(late), 2) if late else 0.0,
        "queue_end": writer_now["queue_depth_end"],
        "active_traces_peak": active_peak,
        "active_mean_first": round(statistics.fmean(early_active), 2) if early_active else 0.0,
        "active_mean_last": round(statistics.fmean(late_active), 2) if late_active else 0.0,
        "writer": writer_now,
        "log_bytes": facts["bytes"],
        "log_records": facts["records"],
        "trace_summaries": facts["trace_summaries"],
        "span_ends": facts["span_ends"],
        "usage_atoms": facts["usage_atoms"],
        "input_tokens": facts["input_tokens"],
        "output_tokens": facts["output_tokens"],
        "cache_read_tokens": facts["cache_read_tokens"],
        "partial_traces": facts["partial_traces"],
        "root_stats": stats([s.latency_ns for s in samples]),
        "per_kind": _per_kind(samples),
    }


def _per_kind(samples: Iterable[Sample]) -> dict[str, dict[str, float]]:
    grouped: dict[str, list[float]] = {}
    calls: dict[str, int] = {}
    for sample in samples:
        grouped.setdefault(sample.kind, []).append(sample.latency_ns)
        calls[sample.kind] = calls.get(sample.kind, 0) + sample.model_calls
    return {
        kind: {**stats(values), "model_calls_total": calls.get(kind, 0)}
        for kind, values in sorted(grouped.items())
    }


def path_check(samples: Sequence[Sample]) -> list[dict[str, Any]]:
    """Prove each kind really drove the path it claims, from counted model touches."""
    grouped_calls: dict[str, int] = {}
    grouped_roots: dict[str, int] = {}
    for sample in samples:
        grouped_calls[sample.kind] = grouped_calls.get(sample.kind, 0) + sample.model_calls
        grouped_roots[sample.kind] = grouped_roots.get(sample.kind, 0) + 1
    checks: list[dict[str, Any]] = []
    for kind in KINDS:
        roots = grouped_roots.get(kind, 0)
        expected = EXPECTED_CALLS[kind] * roots
        actual = grouped_calls.get(kind, 0)
        checks.append(
            {
                "kind": kind,
                "roots": roots,
                "expected_model_calls": expected,
                "model_calls": actual,
                "expected_per_root": EXPECTED_CALLS[kind],
                "verdict": "pass" if roots and actual == expected else "fail",
            }
        )
    return checks


# --------------------------------------------------------------------------- gate arithmetic


def _gate(
    label: str,
    measured_ms: float,
    reference_ms: float,
    *,
    absolute_ms: float,
    relative: float,
) -> dict[str, Any]:
    """One §14.2 threshold: the delta must stay within ``max(absolute, relative * reference)``."""
    allowed = max(absolute_ms, relative * reference_ms)
    return {
        "gate": label,
        "measured_delta_ms": round(measured_ms, 4),
        "reference_ms": round(reference_ms, 4),
        "allowed_ms": round(allowed, 4),
        "basis": f"max({absolute_ms} ms, {relative:.0%} of the reference)",
        "verdict": "pass" if measured_ms <= allowed else "fail",
    }


def summarise(measured: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    results: list[RoundResult] = measured["results"]
    concurrency_blocks: dict[str, Any] = {}
    gates: list[dict[str, Any]] = []
    noise: dict[str, Any] = {}

    for concurrency in args.concurrency_list:
        key = str(concurrency)
        arms: dict[str, Any] = {}
        for arm_name in ARMS:
            samples = [
                sample.latency_ns
                for result in results
                if result.concurrency == concurrency and result.arm == arm_name
                for sample in result.samples
            ]
            rounds = [
                result
                for result in results
                if result.concurrency == concurrency and result.arm == arm_name
            ]
            cpu = [sample.cpu_ns for result in rounds for sample in result.samples]
            arms[arm_name] = {
                "stats": stats(samples),
                "cpu_ns_per_root": round(statistics.fmean(cpu), 1) if cpu else 0.0,
                "per_kind": _per_kind([sample for result in rounds for sample in result.samples]),
                "per_round_p50_ms": [
                    round(stats([s.latency_ns for s in result.samples])["p50_ms"], 4)
                    for result in rounds
                ],
                "per_round_p95_ms": [
                    round(stats([s.latency_ns for s in result.samples])["p95_ms"], 4)
                    for result in rounds
                ],
                "profile": _merge_facts([result.profile for result in rounds]),
                "writer": _merge_writer([result.writer for result in rounds]),
                "wall_s": round(sum(result.wall_s for result in rounds), 2),
                "roots": len(samples),
                "shutdown_s": {
                    "max": round(max(result.shutdown_s for result in rounds), 4),
                    "mean": round(statistics.fmean(result.shutdown_s for result in rounds), 4),
                },
            }
        # Per-root model-call attribution is only exact at concurrency 1: the counters are
        # per-arm, so inside a concurrent wave a root's delta also absorbs its neighbours' calls.
        # The claim is made where it is measurable instead of being averaged into a wrong number.
        combination: dict[str, Any]
        if concurrency == 1:
            at_level = [s for r in results if r.concurrency == concurrency for s in r.samples]
            combination = {"path_check": path_check(at_level)}
        else:
            combination = {
                "path_check": None,
                "path_check_note": (
                    "not asserted at concurrency > 1: the model-call counters are per arm, so a "
                    "root's delta inside a concurrent wave also counts its neighbours' calls. "
                    "The mix is identical at every concurrency and is asserted at concurrency 1."
                ),
            }
        concurrency_blocks[key] = {"arms": arms, **combination}

        a, b, c = arms["A"]["stats"], arms["B"]["stats"], arms["C"]["stats"]
        pairs = (
            ("B vs A", a, b, "A"),
            ("C vs B", b, c, "B"),
        )
        for _label, reference, arm_stats, reference_name in pairs:
            p50_delta = arm_stats["p50_ms"] - reference["p50_ms"]
            p95_delta = arm_stats["p95_ms"] - reference["p95_ms"]
            p99_delta = arm_stats["p99_ms"] - reference["p99_ms"]
            if reference_name == "A":
                g50 = _gate(
                    f"{key}: B vs A root p50",
                    p50_delta,
                    reference["p50_ms"],
                    absolute_ms=0.1,
                    relative=0.01,
                )
                g95 = _gate(
                    f"{key}: B vs A root p95",
                    p95_delta,
                    reference["p95_ms"],
                    absolute_ms=0.5,
                    relative=0.02,
                )
            else:
                g50 = _gate(
                    f"{key}: C vs B root p50",
                    p50_delta,
                    reference["p50_ms"],
                    absolute_ms=0.5,
                    relative=0.03,
                )
                g95 = _gate(
                    f"{key}: C vs B root p95",
                    p95_delta,
                    reference["p95_ms"],
                    absolute_ms=1.0,
                    relative=0.05,
                )
            g50["p99_delta_ms"] = round(p99_delta, 4)
            g95["p99_delta_ms"] = round(p99_delta, 4)
            gates.extend([g50, g95])

        # The noise band: the same delta computed per round, so a delta inside it is noise.
        for upper, lower in (("B", "A"), ("C", "B")):
            deltas = []
            for index in range(args.rounds):
                upper_round = _round_stats(results, concurrency, upper, index)
                lower_round = _round_stats(results, concurrency, lower, index)
                if upper_round and lower_round:
                    deltas.append(round(upper_round["p50_ms"] - lower_round["p50_ms"], 4))
            if deltas:
                noise[f"{key}: {upper} vs {lower}"] = {
                    "per_round_p50_delta_ms": deltas,
                    "min_ms": min(deltas),
                    "max_ms": max(deltas),
                    "mean_ms": round(statistics.fmean(deltas), 4),
                    "spread_ms": round(max(deltas) - min(deltas), 4),
                    "rounds": len(deltas),
                }
    return {"concurrency": concurrency_blocks, "gates": gates, "noise": noise}


def _round_stats(
    results: Sequence[RoundResult], concurrency: int, arm: str, round_index: int
) -> dict[str, float] | None:
    for result in results:
        if result.concurrency == concurrency and result.arm == arm and result.round == round_index:
            return stats([sample.latency_ns for sample in result.samples])
    return None


def _merge_facts(facts: Sequence[dict[str, Any]]) -> dict[str, Any]:
    merged: dict[str, Any] = {
        "exists": any(item["exists"] for item in facts),
        "bytes": sum(int(item["bytes"]) for item in facts),
        "records": sum(int(item["records"]) for item in facts),
        "trace_summaries": sum(int(item["trace_summaries"]) for item in facts),
        "span_ends": sum(int(item["span_ends"]) for item in facts),
        "usage_atoms": sum(int(item["usage_atoms"]) for item in facts),
        "input_tokens": sum(int(item["input_tokens"]) for item in facts),
        "output_tokens": sum(int(item["output_tokens"]) for item in facts),
        "cache_read_tokens": sum(int(item["cache_read_tokens"]) for item in facts),
        "partial_traces": sum(int(item["partial_traces"]) for item in facts),
        "dropped_in_summaries": sum(int(item["dropped_in_summaries"]) for item in facts),
        "max_record_bytes": max((int(item["max_record_bytes"]) for item in facts), default=0),
        "events": {},
    }
    events: dict[str, int] = {}
    for item in facts:
        for event, count in item["events"].items():
            events[event] = events.get(event, 0) + int(count)
    merged["events"] = events
    return merged


def _merge_writer(items: Sequence[dict[str, Any]]) -> dict[str, Any]:
    present = [item for item in items if item["present"]]
    if not present:
        return {
            "present": False,
            "dropped": 0,
            "written": 0,
            "accepted": 0,
            "drain_records_per_s": 0.0,
            "drain_bytes_per_s": 0.0,
        }
    return {
        "present": True,
        "dropped": sum(int(item["dropped"]) for item in present),
        "written": sum(int(item["written"]) for item in present),
        "accepted": sum(int(item["accepted"]) for item in present),
        "queue_peak_capacity": present[0]["queue_capacity"],
        "drain_records_per_s": round(
            statistics.fmean(float(item["drain_records_per_s"]) for item in present), 1
        ),
        "drain_bytes_per_s": round(
            statistics.fmean(float(item["drain_bytes_per_s"]) for item in present), 1
        ),
        "states": sorted({str(item["state"]) for item in present}),
    }


def structural_gates(
    measured: dict[str, Any], args: argparse.Namespace
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The doc's OFF-path structural requirements, checked rather than asserted.

    Returns the gates and the measurements printed beside them. The informational entries are
    deliberately not gates: they are returned rather than dropped so ``summary.json`` shows them,
    which is what a reader uses to see why a timer delta was excluded (F21).
    """
    found = measured["structural"]
    constructs = _scheduling_constructs(REPO_ROOT)
    informational: list[dict[str, Any]] = []
    gates: list[dict[str, Any]] = []
    for concurrency in args.concurrency_list:
        key = f"A@{concurrency}"
        bkey = f"B@{concurrency}"
        a_rounds = [
            result
            for result in measured["results"]
            if result.arm == "A" and result.concurrency == concurrency
        ]
        b_rounds = [
            result
            for result in measured["results"]
            if result.arm == "B" and result.concurrency == concurrency
        ]
        a_records = sum(int(result.profile["records"]) for result in a_rounds)
        b_records = sum(int(result.profile["records"]) for result in b_rounds)
        b_threads = found.get(bkey, {}).get("writer_threads", [])
        a_threads = found.get(key, {}).get("writer_threads", [])
        gates.append(
            {
                "gate": f"{concurrency}: OFF writes no profile record",
                "arm_a_records": a_records,
                "arm_b_records": b_records,
                "verdict": "pass" if a_records == 0 and b_records == 0 else "fail",
            }
        )
        gates.append(
            {
                "gate": f"{concurrency}: OFF starts no writer thread",
                "arm_a_writer_threads": a_threads,
                "arm_b_writer_threads": b_threads,
                "verdict": "pass" if not any(a_threads) and not any(b_threads) else "fail",
            }
        )
        a_tasks = found.get(key, {}).get("tasks_after", [])
        b_tasks = found.get(bkey, {}).get("tasks_after", [])
        # The per-arm delta is the Runtime's own lane workers, which every arm starts. What the
        # doc's OFF path forbids is *more* tasks with a profiler present, so B must not exceed A.
        a_shutdown = [result.shutdown_s for result in a_rounds]
        c_rounds = [
            result
            for result in measured["results"]
            if result.arm == "C" and result.concurrency == concurrency
        ]
        c_shutdown = [result.shutdown_s for result in c_rounds]
        if a_shutdown and c_shutdown:
            extra = max(c_shutdown) - max(a_shutdown)
            gates.append(
                {
                    "gate": f"{concurrency}: shutdown adds no more than 1 s",
                    "arm_a_shutdown_max_s": round(max(a_shutdown), 4),
                    "arm_c_shutdown_max_s": round(max(c_shutdown), 4),
                    "extra_s": round(extra, 4),
                    "allowed_extra_s": 1.0,
                    "verdict": "pass" if extra <= 1.0 else "fail",
                }
            )

        a_timers = found.get(key, {}).get("timers_after", [])
        b_timers = found.get(bkey, {}).get("timers_after", [])
        gates.append(
            {
                "gate": f"{concurrency}: OFF path schedules no asyncio timer or task (source)",
                "off_path_modules": list(OFF_PATH_SOURCES),
                "scheduling_constructs": constructs,
                "verdict": "pass" if not constructs else "fail",
            }
        )
        if a_timers or b_timers:
            # Deliberately not a gate: the shared loop also holds other components' timers, which
            # outlive a round, so this delta is not attributable to one arm. It is reported for
            # inspection (``summary.json`` and the closing summary) and excluded from every
            # verdict; the source check above decides.
            informational.append(
                {
                    "measurement": f"{concurrency}: pending loop timers, A vs B (informational)",
                    "arm_a_timer_deltas": a_timers,
                    "arm_b_timer_deltas": b_timers,
                    "note": (
                        "change in the loop's private _scheduled length across one round; not "
                        "attributable to one arm and excluded from the gates"
                    ),
                }
            )
        gates.append(
            {
                "gate": f"{concurrency}: OFF adds no task over the bare no-op",
                "arm_a_new_tasks": a_tasks,
                "arm_b_new_tasks": b_tasks,
                "note": (
                    "counts asyncio tasks created by one measured round over the baseline taken "
                    "before runtime.start(); the Runtime lane workers are in every arm"
                ),
                "verdict": "pass"
                if a_tasks and b_tasks and max(b_tasks) <= max(a_tasks)
                else "fail",
            }
        )
    return gates, informational


# --------------------------------------------------------------------------- output


class JsonlWriter:
    """Write the raw samples in ``--out`` and keep them small and appendable."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._handle = path.open("w", encoding="utf-8")

    def write(self, sample: Sample) -> None:
        self._handle.write(
            json.dumps(
                {
                    "arm": sample.arm,
                    "concurrency": sample.concurrency,
                    "round": sample.round,
                    "kind": sample.kind,
                    "latency_ns": int(sample.latency_ns),
                    "cpu_ns": int(sample.cpu_ns),
                    "queue_depth": sample.queue_depth,
                    "active_traces": sample.active_traces,
                },
                separators=(",", ":"),
            )
            + "\n"
        )

    def close(self) -> None:
        self._handle.close()


def _verdict(gates: Sequence[dict[str, Any]]) -> str:
    return "pass" if all(gate["verdict"] == "pass" for gate in gates) else "fail"


# --------------------------------------------------------------------------- entry point


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--out", required=True, type=Path, help="directory for the raw samples and the summary JSON"
    )
    parser.add_argument(
        "--roots",
        type=int,
        default=1000,
        help="finite roots per arm per concurrency (default 1000)",
    )
    parser.add_argument(
        "--rounds", type=int, default=5, help="interleaved rounds per arm (default 5)"
    )
    parser.add_argument(
        "--warmup",
        type=int,
        default=100,
        help="warm-up roots per arm per concurrency (default 100)",
    )
    parser.add_argument(
        "--concurrency", default="1,8", help="comma-separated concurrency levels (default 1,8)"
    )
    parser.add_argument(
        "--sustained-seconds",
        type=float,
        default=60.0,
        help="length of the sustained load on arm C; 0 disables it (default 60)",
    )
    parser.add_argument(
        "--sustained-concurrency",
        type=int,
        default=4,
        help="concurrency of the sustained load (default 4)",
    )
    parser.add_argument(
        "--delay-ms",
        type=float,
        default=MODEL_DELAY_S * 1000,
        help="fixed fake-model latency in ms (default 20)",
    )
    parser.add_argument(
        "--fail-on-gate", action="store_true", help="exit non-zero when a §14.2 gate fails"
    )
    parser.add_argument(
        "--keep-work",
        action="store_true",
        help="keep the temporary profile logs and sandboxes for inspection",
    )
    args = parser.parse_args(argv)
    args.concurrency_list = tuple(
        int(part) for part in str(args.concurrency).split(",") if part.strip()
    )
    if not args.concurrency_list:
        parser.error("--concurrency needs at least one level")
    if args.rounds < 1 or args.roots < 1 or args.warmup < 0:
        parser.error("--rounds and --roots must be positive, --warmup non-negative")
    args.delay_s = args.delay_ms / 1000
    return args


async def run(args: argparse.Namespace, out: Path) -> dict[str, Any]:
    def progress(message: str) -> None:
        print(message, file=sys.stderr, flush=True)

    workspace = Path(tempfile.mkdtemp(prefix="ppma-profile-bench-"))
    raw = JsonlWriter(out / "samples.jsonl")
    try:
        measured = await measure(args, workspace, progress)
        for result in measured["results"]:
            for sample in result.samples:
                raw.write(sample)
        progress("measured arms; running the sustained load")
        sustained_result = (
            await sustained(args, workspace, progress) if args.sustained_seconds > 0 else None
        )
        summary = summarise(measured, args)
        structural, informational = structural_gates(measured, args)
        # Annotated because the literal mixes lists, dicts and strings; without it the join is
        # ``object`` and the gate block below cannot be written back.
        report: dict[str, Any] = {
            "schema_version": 1,
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "command": " ".join(["python", *sys.argv]),
            "environment": environment(out),
            "config": {
                "roots": args.roots,
                "rounds": args.rounds,
                "warmup": args.warmup,
                "roots_per_round": measured["per_round"],
                "concurrency": list(args.concurrency_list),
                "kinds": list(KINDS),
                "model_delay_ms": args.delay_ms,
                "model_usage": {
                    "input_tokens": MODEL_USAGE.input_tokens,
                    "output_tokens": MODEL_USAGE.output_tokens,
                    "cache_read_tokens": MODEL_USAGE.cache_read_tokens,
                },
                "arm_order": {str(index): list(_abba(index)) for index in range(args.rounds)},
            },
            "arms": {
                "A": "NO_PROFILING: the stateless NullProfiler injected directly",
                "B": "a real ProfileCollector, disabled; no writer ever started",
                "C": "the same collector enabled behind a real ProfileWriter on a temp file",
            },
            "results": summary,
            "structural": structural,
            "informational": informational,
            "sustained": sustained_result,
            "limitations": NOT_MEASURED,
        }
        report["gates"] = {
            "performance": _verdict(summary["gates"]),
            "structural": _verdict(report["structural"]),
            "sustained": _sustained_verdict(sustained_result),
        }
        # A gate that did not run is not a gate that failed: ``--sustained-seconds 0`` leaves the
        # sustained block "skipped", and calling that an overall failure made ``--fail-on-gate``
        # exit 1 on a run where nothing failed (F29).
        report["gates"]["overall"] = (
            "pass"
            if all(value in {"pass", "skipped"} for value in report["gates"].values())
            else "fail"
        )
        (out / "summary.json").write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return report
    finally:
        raw.close()
        if args.keep_work:
            print(f"work directory kept at {workspace}", file=sys.stderr, flush=True)
        else:
            shutil.rmtree(workspace, ignore_errors=True)


def _sustained_verdict(result: dict[str, Any] | None) -> str:
    if result is None:
        return "skipped"
    growth = abs(result["queue_mean_last"] - result["queue_mean_first"])
    active_growth = abs(result["active_mean_last"] - result["active_mean_first"])
    # "the writer keeps up" is not the same as a short queue: the written total must still have
    # advanced over the last sixth of the run, or the queue would be filling silently.
    writing = result["written_last"] > result["written_mid"] > 0
    ok = (
        result["seconds"] >= 60.0
        and result["dropped_total"] == 0
        and growth <= 1.0
        and active_growth <= 1.0
        and writing
        and result["queue_peak"] < int(result["queue_capacity"] or 1)
    )
    return "pass" if ok else "fail"


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    out = args.out.expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    report = asyncio.run(run(args, out))
    print(
        json.dumps(
            {
                "gates": report["gates"],
                "informational": report["informational"],
                "sustained": {
                    key: report["sustained"][key]
                    for key in (
                        "seconds",
                        "roots",
                        "dropped_total",
                        "queue_peak",
                        "active_traces_peak",
                        "writer",
                        "partial_traces",
                    )
                }
                if report["sustained"]
                else None,
            },
            indent=2,
        )
    )
    print(f"summary written to {out / 'summary.json'}", file=sys.stderr)
    if args.fail_on_gate and report["gates"]["overall"] != "pass":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
