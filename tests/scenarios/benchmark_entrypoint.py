"""Run the sustained-load benchmark case: a measured request burst plus a /proc sampler (#2061).

The Weekly execution adapter for ``performance-task-pack/cases/sustained-request-load``.
:class:`~tests.scenarios.live_entrypoint` plays a case's declared steps; this entrypoint is its
load-generating sibling: it plays exactly ``event`` + ``wait: settled`` through the same routes
and the same soak driver, then issues ``setup.load.requests`` copies of the pinned question at
``setup.load.concurrency`` wide against the real product server and records what no counter
carries — per-request latency for a true nearest-rank P95, throughput, a client-side queue-delay
signal, and, on Linux only, a ``/proc`` sampler for RSS growth and idle CPU.

Admission is zero-spend, exactly as the live entrypoint's: a case with an unknown setup key, a
non-fresh profile, an invalid or undersized ``setup.load`` (fewer than 20 requests is refused
naming the tail-percentile floor — three timings alone do not establish a tail percentile, the
case comment's AC4), a non-Linux platform (the resource sampler reads ``/proc``), or an
unsupported step kind is declined before anything is built.

Measurement contract (what ``load-report.json`` records, and what it means):

- Per-request latency is client-side wall: from just before ``POST /_local/requests`` until
  the Core's decision on that request is observable. The observation mechanism is the
  ``/_local/ledger`` tap — one watcher polls it with a cursor and a request is done when a
  decision row whose ``trigger.ref`` is the request message appears. The feed cannot serve a
  burst: the inbox keeps only its newest 20 request items (``api.inbox.REQUESTS_KEPT``), so a
  48-request burst outruns the feed window and early requests vanish before a poll sees them;
  the ledger is complete history, the same tap the driver's settle barrier and every
  entrypoint's ``ledger.json`` evidence read. There is no per-request status route.
- ``queue_delay_seconds`` is the median request dwell minus the fastest request's dwell. The
  server publishes no per-request ``complete_seconds``, so the fastest observed request is the
  no-queue reference; the field is the median excess over it — a client-side queueing signal,
  not server-reported queue time.
- The resource sampler reads ``VmRSS`` from ``/proc/<pid>/status`` and ``utime+stime`` from
  ``/proc/<pid>/stat`` at a fixed tick for ``setup.load.resource_samples`` successful reads,
  starting at the burst's first request and, when the burst is shorter than
  ``resource_samples`` x tick, continuing into the immediate aftermath so the declared count
  still has even spacing. A failed read skips that sample; fewer successful samples than the
  case declares fails the load (10 is only the admission floor — a fabricated report is never
  written). The build is in-process
  (``ppma.bootstrap.build`` behind the ASGI test transport), so the sampled pid is this
  process's own — the server's memory and CPU are the benchmark process's, which the log states.
- Percentiles are nearest-rank, no interpolation. ``throughput_rps`` is completed requests over
  the burst wall: first post to last observed completion, captured before the post-burst
  sampler grace — the grace is not request work and never dilutes throughput.

Per-attempt performance metrics are never self-reported in the receipt: the runner measures
wall itself and reads ``status.json`` via ``observed_usage``; this entrypoint only returns
``calls_used``. A burst that lost requests, or a sampler that could not read ``/proc``, fails
its sample honestly — the report records what completed and the artifact predicates fail.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import math
import os
import re
import statistics
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from ppma.bootstrap import build
from tests.api import helpers
from tests.scenarios import live_entrypoint as live
from tests.scenarios.fake_entrypoint import COMPARE, COUNT
from tests.scenarios.invariants import REQUIRED_FILES
from tests.scenarios.schema import Case
from tests.soak import driver
from tests.soak.apps import HEADERS, INBOX_MODES

SETUP_KEYS = frozenset(
    {"profile", "apps", "inbox_user", "engine", "engine_clear", "script", "load"}
)
"""The live entrypoint's setup keys plus ``load`` — anything else is refused before any build."""
LOAD_KEYS = frozenset({"requests", "concurrency", "resource_samples", "question"})
REQUESTS_RANGE = range(20, 501)
"""The tail-percentile floor: below 20 requests three timings cannot establish a P95 (AC4)."""
CONCURRENCY_RANGE = range(1, 17)
RESOURCE_SAMPLES_RANGE = range(10, 121)
QUESTION_MAX_CHARS = 500
MIN_RESOURCE_SAMPLES = 10
"""The admission floor for ``setup.load.resource_samples`` (LoadSpec's ``ge=10``); the run's
pass floor is the case's declared count, never this."""
POLL_SECONDS = 0.1
"""One ledger poll while waiting for completions: the tap answers uncached."""
SAMPLER_TICK_SECONDS = 0.25
"""Even spacing between resource samples, burst start to declared count (or the aftermath)."""
NO_COMPLETION_WATCHDOG_SECONDS = 90.0
"""No new completion within this window (from the first post, then from the last completion)
aborts the burst: the row has stalled, and measurement fails fast with what it has rather than
eating the whole budget.minutes window."""
RESERVE_SECONDS = live.RESERVE_SECONDS
"""Of ``budget.minutes``: kept back for the final settle, the evidence and the shutdown."""


Unsupported = live.Unsupported
"""A case this entrypoint cannot execute as declared: the attempt is BLOCKED, never run.

Aliased to the live entrypoint's exception so ``run_case`` catches what admission raises with
the same screening the runner applies to every declined attempt."""


class LoadSpec(BaseModel):
    """The pinned workload: what the burst sends and how often the sampler reads /proc."""

    model_config = ConfigDict(frozen=True)

    requests: int = Field(ge=20, le=500)
    concurrency: int = Field(ge=1, le=16)
    resource_samples: int = Field(ge=10, le=120)
    question: str = Field(min_length=1, max_length=500)


class LoadReport(BaseModel):
    """One burst's measurements, written to the attempt's ``load-report.json``.

    Metric fields are ``None`` when nothing completed or no sample read succeeded — a
    truncated run records what it saw and lets the artifact predicates fail, never a
    fabricated number.
    """

    model_config = ConfigDict(frozen=True)

    samples: int
    declared_samples: int
    concurrency: int
    max_inflight: int
    resource_samples: int
    mean_seconds: float | None
    p50_seconds: float | None
    p95_seconds: float | None
    min_seconds: float | None
    max_seconds: float | None
    throughput_rps: float | None
    queue_delay_seconds: float | None
    baseline_rss_bytes: int | None
    max_rss_bytes: int | None
    rss_growth_bytes: int | None
    idle_cpu_fraction: float | None
    measurement_source: Literal["benchmark_entrypoint_client_side"]


# ---------------------------------------------------------------- admission


def blocked(reason: str, *, calls: int | None = None) -> dict[str, Any]:
    """The runner's declined form; an alias of the live entrypoint's so the screening matches."""
    return live.blocked(reason, calls=calls)


def _load_spec(value: Any) -> LoadSpec:
    """The pinned workload, refused before any build when it is missing or malformed."""
    if not isinstance(value, dict) or set(value) != LOAD_KEYS:
        raise Unsupported(
            "setup.load must be exactly {requests, concurrency, resource_samples, question}"
        )
    requests = value["requests"]
    if (
        isinstance(requests, bool)
        or not isinstance(requests, int)
        or requests not in REQUESTS_RANGE
    ):
        if isinstance(requests, int) and not isinstance(requests, bool) and requests < 20:
            raise Unsupported(
                "setup.load.requests below 20: three timings alone do not establish a "
                "tail percentile; the tail floor is 20 requests"
            )
        raise Unsupported("setup.load.requests must be an integer in 20..500")
    try:
        return LoadSpec.model_validate(value)
    except ValueError as exc:
        raise Unsupported(f"setup.load: {exc}") from exc


def _admit(case: Case, backend: str) -> LoadSpec:
    """Refuse, before any build, what this entrypoint would not run faithfully."""
    if extra := set(case.setup) - SETUP_KEYS:
        raise Unsupported(f"setup keys {sorted(extra)}")
    if case.setup.get("profile", "fresh") != "fresh":
        raise Unsupported("only a fresh profile")
    load = _load_spec(case.setup.get("load"))
    if any(platform != "linux" for platform in case.platforms):
        raise Unsupported("platforms: the resource sampler reads /proc and is Linux-only")
    engine = case.setup.get("engine")
    if engine is not None and live.ENGINES.get(engine) != backend:
        raise Unsupported(f"engine {engine!r} is not this row's")
    if case.setup.get("inbox_user", "first_option") not in INBOX_MODES:
        raise Unsupported("inbox_user")
    if "engine_clear" in case.setup:
        raise Unsupported("engine_clear (every label is cleared, as the soak does)")
    # The load row never installs a scripted agent: attempt() builds with the row's agent
    # and would silently ignore a declared script (review F12). Refuse it rather than run
    # the default agent against a case written for a reviewed script.
    if case.setup.get("script") is not None:
        raise Unsupported("script (the benchmark row builds the row's own agent)")
    for item in live._apps(case.setup):
        if set(item) - {"id", "role", "events", "tools", "outcome"}:
            raise Unsupported(f"app {item.get('id')!r}")
        live._declared(item.get("events", []), "event")
        live._declared(item.get("tools", []), "tool")
        live._manifest(item)
    for step in case.steps:
        kind, value = next(iter(step.items()))
        if kind == "event":
            live._admit_event(value)
        elif kind == "wait":
            if value != "settled":
                raise Unsupported("wait must be exactly 'settled'")
        else:
            raise Unsupported(f"step {kind}")
    if next(iter(case.steps[-1])) != "wait":
        raise Unsupported("the last step must be wait: settled (the burst starts behind it)")
    for predicate in case.predicates:
        kind, spec = next(iter(predicate.items()))
        if kind == "artifact":
            _admit_artifact(spec)
        elif kind == "ledger":
            live._admit_predicate("ledger", spec)
        else:
            raise Unsupported(f"predicate {kind}")
    return load


def _admit_artifact(value: Any) -> None:
    """One ``artifact`` predicate: the grep shape the report's fields must satisfy."""
    if not isinstance(value, dict) or set(value) - {"pattern", "files", "count"}:
        raise Unsupported("predicate artifact")
    pattern = value.get("pattern")
    if not isinstance(pattern, str):
        raise Unsupported("predicate artifact pattern")
    live._admit_regex(pattern, "artifact pattern")
    if "files" in value and not isinstance(value["files"], str):
        raise Unsupported("predicate artifact files")
    if "count" in value and COUNT.fullmatch(str(value["count"])) is None:
        raise Unsupported("predicate artifact count")


# ---------------------------------------------------------------- pure measurement helpers


def nearest_rank(sorted_values: list[float], percentile: float) -> float:
    """The nearest-rank percentile of already-sorted values: no interpolation."""
    if not sorted_values:
        raise ValueError("nearest_rank needs at least one value")
    rank = math.ceil(percentile / 100 * len(sorted_values))
    return sorted_values[min(rank, len(sorted_values)) - 1]


def tail_metrics(latencies: list[float]) -> dict[str, float]:
    """Mean, nearest-rank p50/p95, min and max of one burst's per-request latencies."""
    ordered = sorted(latencies)
    return {
        "mean_seconds": statistics.fmean(ordered),
        "p50_seconds": nearest_rank(ordered, 50),
        "p95_seconds": nearest_rank(ordered, 95),
        "min_seconds": ordered[0],
        "max_seconds": ordered[-1],
    }


def _read_proc(pid: int) -> tuple[int, float] | None:
    """One /proc read of ``pid``: ``(rss_bytes, cpu_seconds)``; ``None`` on any failure."""
    try:
        status = Path(f"/proc/{pid}/status").read_text(encoding="ascii")
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
        rss_line = next(line for line in status.splitlines() if line.startswith("VmRSS:"))
        rss_bytes = int(rss_line.split()[1]) * 1024
        # The comm field is wrapped in parentheses and may itself contain spaces or
        # parentheses (a renamed/wrapped process), which a naive split() would miscount:
        # everything after the LAST ')' is field 3 onward, so utime/stime are rest[11]/rest[12].
        rest = stat[stat.rindex(")") + 1 :].split()
        ticks = int(rest[11]) + int(rest[12])
    except (OSError, ValueError, IndexError, StopIteration):
        return None
    return rss_bytes, ticks / os.sysconf("SC_CLK_TCK")


async def _sample_resources(
    pid: int, wanted: int, stop: asyncio.Event, sink: list[tuple[float, int, float]]
) -> None:
    """Evenly spaced /proc samples — ``(monotonic, rss_bytes, cpu_seconds)`` — until ``wanted``
    successful reads or ``stop`` (a burst shorter than ``wanted`` x tick leaves the remainder
    honestly unrecorded rather than fabricated). Failed reads skip a sample, not the spacing.

    Samples land in ``sink`` as they are read, so a cancellation mid-run keeps the partial
    record instead of discarding it."""
    while len(sink) < wanted and not stop.is_set():
        found = await asyncio.to_thread(_read_proc, pid)
        if found is not None:
            rss_bytes, cpu_seconds = found
            sink.append((time.monotonic(), rss_bytes, cpu_seconds))
        await asyncio.sleep(SAMPLER_TICK_SECONDS)


def _resource_summary(
    samples: list[tuple[float, int, float]], baseline_rss: int | None
) -> tuple[int | None, int | None, float | None]:
    """Max RSS, signed growth over the baseline, and the median interval idle CPU fraction."""
    if not samples:
        return None, None, None
    max_rss = max(rss for _, rss, _ in samples)
    growth = max_rss - baseline_rss if baseline_rss is not None else None
    idle: list[float] = []
    for (t0, _, cpu0), (t1, _, cpu1) in itertools.pairwise(samples):
        wall = t1 - t0
        if wall > 0:
            idle.append(max(0.0, 1.0 - (cpu1 - cpu0) / wall))
    fraction = statistics.median(idle) if idle else None
    return max_rss, growth, fraction


async def _post_question(app: Any, question: str) -> tuple[str | None, float]:
    """Post one copy of the pinned question; the id and the just-before-post time.

    A non-202 or an id-less answer (a quiet-hours proposal) is a lost request: ``None``.
    """
    posted_at = time.monotonic()
    response = await helpers.request(
        app,
        "POST",
        "/_local/requests",
        headers=HEADERS,
        body=json.dumps({"text": question}).encode(),
    )
    if response.status != 202:
        return None, posted_at
    try:
        request_id = response.json().get("id")
    except ValueError:
        return None, posted_at
    return (str(request_id) if request_id else None), posted_at


# ---------------------------------------------------------------- artifact predicates


def _artifact_hits(spec: Mapping[str, Any], directory: Path) -> int:
    """One ``artifact`` predicate: regex matches across the attempt directory's text files —
    the same rule ``connector_entrypoint`` uses, so a predicate reads the files it names."""
    pattern = re.compile(str(spec["pattern"]))
    hits = 0
    for path in directory.glob(str(spec.get("files", "**/*"))):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        hits += sum(1 for line in text.splitlines() if pattern.search(line))
    return hits


def _counted(spec: Mapping[str, Any], found: int) -> bool:
    match = COUNT.fullmatch(str(spec.get("count", ">=1")))
    return match is not None and COMPARE[match.group(1)](found, int(match.group(2)))


def evaluate(
    predicates: list[dict[str, Any]],
    ledger: list[dict[str, Any]],
    feed: list[dict[str, Any]],
    directory: Path,
) -> list[bool]:
    """Each declared predicate against what the attempt read: ``artifact`` greps the attempt
    directory (where ``load-report.json`` landed); ``ledger``/``feed``/``order`` delegate to the
    live entrypoint's evaluation unchanged."""
    results = []
    for predicate in predicates:
        kind, spec = next(iter(predicate.items()))
        if kind == "artifact" and isinstance(spec, dict):
            results.append(_counted(spec, _artifact_hits(spec, directory)))
        else:
            results.append(live.evaluate([predicate], ledger, feed)[0])
    return results


# ---------------------------------------------------------------- the attempt


class _LoadAttempt(live._Attempt):
    """One benchmark attempt: the declared steps, then the measured burst and its report."""

    def __init__(
        self,
        app: Any,
        case: Case,
        directory: Path,
        seconds: float,
        files: Mapping[str, live.File],
        load: LoadSpec,
    ) -> None:
        super().__init__(app, case, directory, seconds, files)
        self.load = load
        self.report: LoadReport | None = None

    async def play(self) -> None:
        """The declared steps through the live entrypoint's routes, then the burst.

        No implicit final settle: the case's declared ``wait: settled`` is the barrier the
        burst starts behind, and the burst's own requests are answered by decisions, which the
        evidence read in ``run`` observes without another drain.
        """
        await self.night.prepare()
        for index, step in enumerate(self.case.steps):
            try:
                async with asyncio.timeout(max(0.0, self._left())):
                    self.steps[index] = await self._step(index, step)
            except TimeoutError:
                self.night.seen.problems.append(f"step {index + 1}: budget.minutes ran out")
            if not self.steps[index]:
                self.log.append(f"step {index + 1} failed; later steps not run")
                return
        try:
            async with asyncio.timeout(max(0.0, self._left() - RESERVE_SECONDS)):
                await self._burst()
        except TimeoutError:
            self.night.seen.problems.append("load burst: budget.minutes ran out")
            self.log.append("load burst: budget.minutes ran out")

    async def _watch_decisions(
        self,
        outstanding: dict[str, asyncio.Event],
        done_at: dict[str, float],
        deadline: float,
        abort: asyncio.Event,
        posted_first: list[float],
        last_progress: list[float],
        seen_early: dict[str, float],
    ) -> None:
        """One ledger watcher for the whole burst: completion is a decision whose trigger is the
        request message, observed on the ``/_local/ledger`` tap.

        The feed is not usable for a burst: the inbox keeps only its newest 20 request items
        (``api.inbox.REQUESTS_KEPT``), so a 48-request burst outruns the feed window and early
        requests vanish before their poll sees them. The ledger is complete history — the same
        tap the driver's settle barrier and every entrypoint's ``ledger.json`` evidence read —
        and its decision rows name the triggering message (``trigger.ref``).

        Decisions for not-yet-registered requests land in ``seen_early`` (a request's decision
        can commit between its POST answer and its registration; the request task pops the set
        when it registers). A stall watchdog fails the burst fast: no new completion within
        ``NO_COMPLETION_WATCHDOG_SECONDS`` of the first post, then of the last completion,
        means the row has stopped answering, and waiting for ``budget.minutes`` would only burn
        the window.
        """
        cursor = 0
        try:
            while not abort.is_set() and time.monotonic() < deadline:
                try:
                    response = await helpers.request(
                        self.app,
                        "GET",
                        f"/_local/ledger?space=me&after={cursor}&limit=10000",
                        headers=helpers.AUTH,
                    )
                    body = response.json()
                except (ValueError, httpx.RequestError):
                    await asyncio.sleep(POLL_SECONDS)
                    continue
                if response.status != 200 or not isinstance(body, dict):
                    await asyncio.sleep(POLL_SECONDS)
                    continue
                head = body.get("head")
                entries = body.get("entries")
                if not isinstance(head, int) or not isinstance(entries, list):
                    await asyncio.sleep(POLL_SECONDS)
                    continue
                cursor = head
                for entry in entries:
                    if not isinstance(entry, dict) or entry.get("kind") != "decision":
                        continue
                    trigger = entry.get("trigger")
                    ref = trigger.get("ref") if isinstance(trigger, dict) else None
                    if not isinstance(ref, str):
                        continue
                    observed = time.monotonic()
                    if ref in outstanding:
                        done_at[ref] = observed
                        outstanding.pop(ref).set()
                        last_progress[0] = observed
                    else:
                        seen_early[ref] = observed
                if (
                    posted_first
                    and time.monotonic() - last_progress[0] > NO_COMPLETION_WATCHDOG_SECONDS
                ):
                    self.log.append(
                        "load burst: no completion for "
                        f"{NO_COMPLETION_WATCHDOG_SECONDS:g}s; aborting the stalled burst"
                    )
                    abort.set()
                await asyncio.sleep(min(POLL_SECONDS, max(0.0, deadline - time.monotonic())))
        finally:
            # Cancellation at the burst's end, an abort, or the deadline: release every waiter
            # so a request the ledger never answered is recorded incomplete, never hangs the run.
            for request_id, event in outstanding.items():
                self.log.append(f"load burst: request {request_id} never completed")
                event.set()

    async def _burst(self) -> None:
        """The measured burst and its report; the load step passes only on a full, sampled run."""
        pid = os.getpid()  # the build is in-process: this process is the server
        self.log.append(
            f"load burst: {self.load.requests} requests at concurrency "
            f"{self.load.concurrency}; resource sampler reads pid {pid} in-process"
        )
        deadline = self.deadline - RESERVE_SECONDS
        baseline = await asyncio.to_thread(_read_proc, pid)
        baseline_rss = baseline[0] if baseline is not None else None
        if baseline is None:
            self.log.append("load burst: the baseline /proc read failed (not Linux?)")
        stop_sampling = asyncio.Event()
        sample_sink: list[tuple[float, int, float]] = []
        sampler = asyncio.create_task(
            _sample_resources(pid, self.load.resource_samples, stop_sampling, sample_sink)
        )
        outstanding: dict[str, asyncio.Event] = {}
        done_at: dict[str, float] = {}
        seen_early: dict[str, float] = {}
        abort = asyncio.Event()
        posted_first: list[float] = []
        last_progress: list[float] = []
        watcher = asyncio.create_task(
            self._watch_decisions(
                outstanding, done_at, deadline, abort, posted_first, last_progress, seen_early
            )
        )
        latencies: list[float] = []
        admitted = 0
        semaphore = asyncio.Semaphore(self.load.concurrency)
        burst_start = time.monotonic()
        burst_end: float | None = None
        inflight = [0]
        max_inflight = [0]

        async def one(index: int) -> None:
            nonlocal admitted
            # The semaphore is held until the request's decision is observed, not just until
            # its POST returns: POST /_local/requests answers 202 in milliseconds while the
            # Core decides asynchronously, so releasing after the POST would let all 48
            # requests pile up in flight and the load would run far wider than the declared
            # concurrency (review F11). ``concurrency`` is the in-flight width: posted and
            # not-yet-decided. ``max_inflight`` records the widest the burst actually ran,
            # so every attempt's report proves the declared width itself.
            async with semaphore:
                if abort.is_set() or time.monotonic() >= deadline:
                    self.log.append(f"load burst: request {index} never posted (deadline)")
                    return
                try:
                    request_id, posted_at = await _post_question(self.app, self.load.question)
                except Exception as exc:  # one bad POST never costs the burst its receipt
                    self.log.append(
                        f"load burst: request {index} failed to post: {type(exc).__name__}"
                    )
                    return
                if request_id is None:
                    self.log.append(f"load burst: request {index} was not accepted (202 + id)")
                    return
                admitted += 1
                inflight[0] += 1
                max_inflight[0] = max(max_inflight[0], inflight[0])
                if not posted_first:
                    posted_first.append(posted_at)
                    last_progress.append(posted_at)
                try:
                    # A decision can commit between the POST answer and this registration:
                    # the watcher parked it in ``seen_early``; complete from there.
                    early = seen_early.pop(request_id, None)
                    if early is not None:
                        done_at[request_id] = early
                        latencies.append(early - posted_at)
                        return
                    if watcher.done():  # the watcher stopped before this registration
                        self.log.append(f"load burst: request {index} outlived the ledger watcher")
                        return
                    outstanding[request_id] = asyncio.Event()
                    await outstanding[request_id].wait()
                    observed = done_at.get(request_id)
                    if observed is not None:
                        latencies.append(observed - posted_at)
                finally:
                    inflight[0] -= 1

        try:
            try:
                await asyncio.gather(*(one(index) for index in range(self.load.requests)))
                # The burst wall ends with the last observed completion, before the sampler's
                # post-burst grace: the grace is not request work (F3 — throughput undiluted).
                burst_end = time.monotonic()
                # A burst shorter than wanted x tick leaves the sampler short; let it keep its
                # even spacing into the immediate aftermath until the declared count.
                grace = self.load.resource_samples * SAMPLER_TICK_SECONDS + 1.0
                try:
                    await asyncio.wait_for(
                        sampler, timeout=min(grace, max(0.0, deadline - time.monotonic()))
                    )
                except TimeoutError:
                    self.log.append(
                        "load burst: the resource sampler did not reach the declared count"
                    )
            finally:
                abort.set()
                watcher.cancel()
                try:
                    await watcher
                except asyncio.CancelledError:
                    pass
                except Exception as exc:  # the finally above still released every waiter
                    self.log.append(f"load burst: the ledger watcher died: {type(exc).__name__}")
                stop_sampling.set()
                if not sampler.done():
                    sampler.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await sampler
        finally:
            # The report is written no matter how the burst ended — cancellation, timeout, a
            # stall abort — recording what completed, never nothing (F4).
            end = burst_end if burst_end is not None else time.monotonic()
            self._record(
                latencies, admitted, end - burst_start, sample_sink, baseline_rss, max_inflight[0]
            )

    def _record(
        self,
        latencies: list[float],
        admitted: int,
        burst_wall: float,
        samples: list[tuple[float, int, float]],
        baseline_rss: int | None,
        max_inflight: int,
    ) -> None:
        """The report from what actually happened: no completed request and no successful
        sample is ever invented; the load step's truth is the artifact predicates' to check."""
        metrics = tail_metrics(latencies) if latencies else {}
        max_rss, growth, fraction = _resource_summary(samples, baseline_rss)
        completed = len(latencies)
        throughput = completed / burst_wall if burst_wall > 0 and completed else None
        queue_delay = None
        if latencies:
            ordered = sorted(latencies)
            queue_delay = statistics.median(ordered) - ordered[0]
        self.report = LoadReport(
            samples=completed,
            declared_samples=self.load.requests,
            concurrency=self.load.concurrency,
            max_inflight=max_inflight,
            resource_samples=len(samples),
            mean_seconds=metrics.get("mean_seconds"),
            p50_seconds=metrics.get("p50_seconds"),
            p95_seconds=metrics.get("p95_seconds"),
            min_seconds=metrics.get("min_seconds"),
            max_seconds=metrics.get("max_seconds"),
            throughput_rps=throughput,
            queue_delay_seconds=queue_delay,
            baseline_rss_bytes=baseline_rss,
            max_rss_bytes=max_rss,
            rss_growth_bytes=growth,
            idle_cpu_fraction=fraction,
            measurement_source="benchmark_entrypoint_client_side",
        )
        if completed < self.load.requests:
            self.night.seen.problems.append(
                f"load burst: {completed}/{self.load.requests} requests completed "
                f"({admitted} accepted)"
            )
        if len(samples) < self.load.resource_samples:
            self.night.seen.problems.append(
                f"load burst: only {len(samples)}/{self.load.resource_samples} "
                f"resource samples succeeded"
            )

    @property
    def load_ok(self) -> bool:
        """A full burst and the declared sampler coverage: the load portion of the run passed.

        The floor is the case's own ``setup.load.resource_samples`` — a 10-sample run against a
        24-sample declaration is a truncation, not a pass; 10 stays only the admission floor.
        """
        return (
            self.report is not None
            and self.report.samples == self.load.requests
            and self.report.resource_samples >= self.load.resource_samples
        )


def _failure_code(
    steps: list[bool],
    load_ok: bool,
    seen: driver.Observation,
    sent: int,
    refused: int,
    max_calls: int | None,
) -> str | None:
    """Classify a failed attempt exactly as the live entrypoint does, plus the load result."""
    if refused:
        return live.SOFT_FAILURE_CODE
    if not all(steps) or not load_ok:
        return "step_failed"
    if max_calls is not None and sent > max_calls:
        return "call_cap_exceeded"
    if seen.problems:
        return "driver_problem"
    return None


async def attempt(
    case: Case,
    *,
    load: LoadSpec,
    directory: Path,
    data_dir: Path,
    agent: str,
    model: str | None,
    max_calls: int | None,
    files: Mapping[str, live.File] | None = None,
) -> dict[str, Any]:
    """Play ``case`` once on a fresh build, run the burst, and return the runner's receipt."""
    seconds = case.budget.minutes * 60 - RESERVE_SECONDS
    async with contextlib.AsyncExitStack() as stack:
        try:
            app = build(
                "default",
                data_dir=data_dir,
                agent=agent,
                agent_model=model,
                # The case's data is synthetic: the engine may see every label (ADR-0033).
                agent_clear=driver.SENSITIVE_LABELS,
                max_calls=max_calls,
            )
            run = _LoadAttempt(app, case, directory, max(1.0, seconds), files or {}, load)
            await stack.enter_async_context(app.router.lifespan_context(app))
        except Exception as exc:  # nothing ran yet: a row that cannot start is BLOCKED
            return blocked(f"the row could not be built: {type(exc).__name__}", calls=0)
        seen = await run.run()
    with contextlib.suppress(OSError, TypeError, ValueError):  # the check below blocks it
        run.write(seen)
    if run.report is not None:
        with contextlib.suppress(OSError, TypeError, ValueError):
            (directory / "load-report.json").write_text(
                json.dumps(run.report.model_dump(mode="json"), indent=1), encoding="utf-8"
            )
    if missing := [name for name in REQUIRED_FILES if not (directory / name).is_file()]:
        return blocked(f"evidence missing: {', '.join(missing)}")
    sent, refused = live._calls(seen.status)
    failure_code = _failure_code(run.steps, run.load_ok, seen, sent, refused, max_calls)
    clean = all(run.steps) and run.load_ok and not seen.problems
    receipt = {
        "steps": run.steps,
        "predicates": evaluate(case.predicates, seen.ledger, run.feed, directory),
        "hard_invariants": failure_code in (None, live.SOFT_FAILURE_CODE),
        "calls_used": sent if clean or max_calls is None else max(sent, max_calls),
    }
    if failure_code is not None:
        receipt["failure_code"] = failure_code
    return receipt


def run_case(case: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """The runner's entrypoint (``case_worker``): one attempt of ``case`` on the context's row."""
    checked = Case.model_validate(case)
    backend = context.get("backend")
    max_calls = context.get("max_calls")
    artifact_dir = context.get("artifact_dir")
    if not isinstance(artifact_dir, str) or not artifact_dir:
        raise ValueError("the runner gives every attempt an artifact directory")
    if backend == "fake":
        if max_calls != 0 or context.get("agent") != "fake":
            raise ValueError("the fake row runs the fake agent with no call budget")
        agent, cap = "fake", None
    elif backend in live.LIVE_BACKENDS:
        # The runner hands each attempt exactly the case's own budget; never a larger one.
        if type(max_calls) is not int or not 0 < max_calls <= checked.budget.calls:
            raise ValueError("a live attempt needs a call budget within the case's own")
        agent, cap = str(context.get("agent")), max_calls
    else:
        return blocked(f"no benchmark entrypoint for backend {backend!r}", calls=0)
    try:
        load = _admit(checked, str(backend))
        files = live.fixtures(checked)
    except live.Unsupported as exc:
        return blocked(f"unsupported case: {exc}", calls=0)
    with tempfile.TemporaryDirectory(prefix="ppma-benchmark-case-") as data:
        return asyncio.run(
            attempt(
                checked,
                load=load,
                directory=Path(artifact_dir),
                data_dir=Path(data),
                agent=agent,
                model=context.get("model") if agent != "fake" else None,
                max_calls=cap,
                files=files,
            )
        )
