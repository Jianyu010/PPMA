"""Worker — run one bounded dispatch through the ``Harness`` port (ARCHITECTURE.md §2, 03).

The worker is the proposal-side runner: it enforces the dispatch's wall-clock, deadline, cost and
token budgets, never lets a harness exception propagate (the failure is staged for the Core to
review), and sanitizes the result before returning. Blocking filesystem checks are offloaded to a
worker thread with ``asyncio.to_thread`` so the event loop never blocks (AGENTS.md §7). Whatever
comes back is still a PROPOSAL — the Epistemic Core is the sole commit authority (AGENTS.md
invariant 4).
"""

import asyncio
import logging
import math
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from ppma.common.profiling import (
    NO_PROFILING,
    Component,
    ProfilingWiring,
    UsageObservation,
    UsageSource,
    UsageStatus,
)
from ppma.hyper_agent.ports.harness import (
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    Harness,
)
from ppma.hyper_agent.ports.types import ExecutionProgress, ModelProvenance, Usage
from ppma.missions.staging import stage

logger = logging.getLogger(__name__)

ATOM_FAULT_SECONDS: Final = 60.0
"""How often a failing usage-atom recorder may write a line: the profiler's own bound (§7)."""

ATOM_FAULT_MESSAGE: Final = "profiling: the mission's usage atom could not be recorded"


class _FaultLine:
    """One ordinary-log line per interval, with the ones it skipped counted (#1758 F3).

    The collector bounds its own fault lines the same way, but it is not reachable from here: the
    ``Profiler`` port carries no fault channel, and Missions may not import Bootstrap. The bound is
    therefore local, and it is the same 60 s: a recorder that fails on every dispatch must not turn
    a bounded diagnostic into an unbounded log.
    """

    def __init__(self, seconds: float) -> None:
        self._seconds = seconds
        self._lock = threading.Lock()
        self._last = -math.inf
        self._suppressed = 0

    def note(self) -> None:
        now = time.monotonic()
        with self._lock:
            if now - self._last < self._seconds:
                self._suppressed += 1
                return
            suppressed = self._suppressed
            self._last = now
            self._suppressed = 0
        if suppressed:
            logger.warning("%s (%d more since the last line)", ATOM_FAULT_MESSAGE, suppressed)
        else:
            logger.warning("%s", ATOM_FAULT_MESSAGE)


_atom_faults = _FaultLine(ATOM_FAULT_SECONDS)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def remaining_seconds(envelope: DispatchEnvelope, now: datetime) -> float:
    """The dispatch's remaining wall clock: its budget, shortened by a nearer deadline."""
    seconds = float(envelope.budget.max_wall_seconds)
    if envelope.deadline is not None:
        seconds = min(seconds, (envelope.deadline - now).total_seconds())
    return seconds


def _artifacts_within_workspace(result: DispatchResult, workspace: Path) -> bool:
    root = workspace.resolve()
    return all((workspace / a.path).resolve().is_relative_to(root) for a in result.artifacts)


def _budget_violation(envelope: DispatchEnvelope, result: DispatchResult) -> str | None:
    """Return one line naming the budget the result exceeded, or ``None`` if within all limits."""
    budget = envelope.budget
    usage = result.usage
    if budget.max_cost_usd is not None:
        # Postflight safety only: unknown spending cannot authorize a COMPLETED
        # proposal. Hard money enforcement still requires a trustworthy cap
        # reserved *before* each provider attempt (#157 Stage B2).
        try:
            valid_cost = (
                usage.cost_known
                and isinstance(usage.cost_usd, (int, float))
                and not isinstance(usage.cost_usd, bool)
                and math.isfinite(usage.cost_usd)
                and usage.cost_usd >= 0
            )
        except OverflowError:
            # A malformed provider may hand us an integer too large for float.
            valid_cost = False
        if not valid_cost:
            return "cost budget unverified (provider did not report complete valid spend)"
        if usage.cost_usd > budget.max_cost_usd:
            return f"cost budget exceeded (used {usage.cost_usd} of {budget.max_cost_usd})"
    if budget.max_tokens is not None:
        tokens = usage.input_tokens + usage.output_tokens
        if tokens > budget.max_tokens:
            return f"token budget exceeded (used {tokens} of {budget.max_tokens})"
    return None


def _budget_exceeded(result: DispatchResult, log: str) -> DispatchResult:
    """Demote a COMPLETED result to BUDGET_EXCEEDED, preserving spend accounting.

    The harness's ``usage`` and ``provenance`` are kept so the Core can account for the real
    spend. Report/evidence remain diagnosis; artifacts and proposed effects are removed.
    """
    return replace(
        result,
        outcome=DispatchOutcome.BUDGET_EXCEEDED,
        artifacts=(),
        proposed_delta=None,
        log=f"{log}\n{result.log}" if result.log else log,
    )


def _observed_evidence(progress: ExecutionProgress) -> str:
    """One evidence line saying what the completed attempt observed (#1466).

    Content-free by construction: ``ExecutionProgress`` carries the engine and counts, never a
    prompt, argument, path or output. The line is prefixed so the Core reads it as PPMA's
    observation rather than the mission's claim, and a zero is named as the engine reporting no
    tool call — not as proof that none ran, which a stream nobody parsed could also produce
    (review F1). That report is still what separates an executed result from narration.
    """
    line = f"PPMA observed: {progress.diagnostic()}"
    if progress.tool_calls == 0:
        return f"{line}; the engine reported no tool call for this dispatch"
    return line


def _failure(
    harness_name: str,
    dispatch_id: str,
    outcome: DispatchOutcome,
    log: str,
    at: datetime,
    *,
    result: DispatchResult | None = None,
    evidence: tuple[str, ...] = (),
) -> DispatchResult:
    return DispatchResult(
        dispatch_id=dispatch_id,
        outcome=outcome,
        report=result.report if result else "",
        evidence=(*result.evidence, *evidence) if result else evidence,
        artifacts=(),
        log=f"{log}\n{result.log}" if result and result.log else log,
        proposed_delta=None,
        usage=result.usage if result else Usage(),
        provenance=result.provenance
        if result
        else ModelProvenance(adapter=harness_name, model=None, at=at),
    )


def _aggregate_status(usage: Usage) -> UsageStatus:
    """How much of a harness's whole-run aggregate is a measurement rather than a default.

    The Epistemic Core reads an aggregate answer the same way (#1530 §8.3): a reported cost is a
    measurement, bare counts without that provenance are partial, and untouched defaults are
    unknown. An opaque harness reports no breakdown, so this is the honest reading of its total.
    Missions must not import ``ppma.core`` (invariant 4), so the rule is restated here.
    """
    if usage.cost_known:
        return UsageStatus.REPORTED
    if usage.input_tokens or usage.output_tokens:
        return UsageStatus.PARTIAL
    return UsageStatus.UNKNOWN


def _observe_usage(profiling: ProfilingWiring, usage: Usage, *, model_label: str | None) -> None:
    """Record one aggregate atom, and never let recording it change the dispatch (#1758 F1).

    The call sits inside ``missions.harness`` so the atom is attributed to the stage that spent
    it, which also puts it inside the ``try`` that converts a failure into a FAILED proposal. A
    collector fault, a custom profiler or an unexpected value must not turn a completed mission
    into a failed one, so anything escaping is caught here: the profiler is a passenger (§10).

    ``model_label`` is the harness's own provenance for the run, so the atom says which model
    spent the tokens it counts (#1840); the record layer hashes it.
    """
    try:
        _record_usage_atom(profiling, usage, model_label=model_label)
    except Exception:  # diagnostics must never break the business path
        _atom_faults.note()


def _record_usage_atom(
    profiling: ProfilingWiring, usage: Usage, *, model_label: str | None
) -> None:
    """Record the one atom a whole-run harness aggregate can support (#1530 §8.2, §8.3).

    A harness is opaque: it reports one total for the run and no per-call breakdown, so this is a
    single ``EXTERNAL_AGGREGATE`` atom for the dispatch, never a running difference of totals. It
    is recorded only once the harness has actually run: the pre-egress budget refusal never
    reaches here and records nothing, while a run that timed out records one unknown atom
    (#1667 F31).
    """
    if profiling.usage_source is UsageSource.PROVIDER:
        # The transport observer owns the atoms: a second one here would double count.
        return
    profiler = profiling.profiler
    if not profiler.enabled:
        return
    status = _aggregate_status(usage)
    # An unknown total reports no measurement: a harness that returned the default ``Usage``
    # spent something this run cannot see, and writing zeros would claim it spent nothing
    # (#1530 §8.1, §8.3). The atom still counts its one call, which is what is known.
    observed = None if status is UsageStatus.UNKNOWN else usage
    profiler.observe_usage(
        UsageObservation(
            mode=profiling.usage_mode,
            source=UsageSource.EXTERNAL_AGGREGATE,
            status=status,
            engine_kind=profiling.engine_kind,
            role=profiling.role,
            input_tokens=None if observed is None else observed.input_tokens,
            output_tokens=None if observed is None else observed.output_tokens,
            cache_read_tokens=None if observed is None else observed.cache_read_tokens,
            cache_write_tokens=None if observed is None else observed.cache_write_tokens,
            calls=1,
            cost_usd=(observed.cost_usd if observed is not None and observed.cost_known else None),
            model_label=model_label,
            engine_internal_breakdown=False,
        )
    )


async def run_dispatch(
    harness: Harness,
    envelope: DispatchEnvelope,
    *,
    clock: Callable[[], datetime] = _utc_now,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    profiling: ProfilingWiring = NO_PROFILING,
) -> DispatchResult:
    """Run ``envelope`` on ``harness`` under its budget and return a staged ``DispatchResult``.

    A non-positive budget (wall clock or deadline) and an ``asyncio.TimeoutError`` both yield a
    ``TIMED_OUT`` proposal; one the engine observed progress for carries that observation as
    evidence (#2240). A timed-out proposal stages no artifact and offers no proposed change, so
    unfinished work never reads as a result: the raised path has no report at all, while a harness
    that reported its own timeout keeps its report and evidence as diagnosis. A COMPLETED result
    whose usage exceeds the cost or token budget yields
    a ``BUDGET_EXCEEDED`` proposal. A harness exception, a result whose ``dispatch_id`` does not
    match the envelope, an artifact whose path escapes the workspace, or an artifact path that
    cannot be resolved (a symlink loop or an ``OSError``) yield a ``FAILED`` proposal.
    """
    now = clock()
    progress = ExecutionProgress()
    envelope = replace(envelope, progress=progress)
    timeout = remaining_seconds(envelope, now)
    if timeout <= 0:
        return _failure(
            harness.name,
            envelope.dispatch_id,
            DispatchOutcome.TIMED_OUT,
            "budget exhausted before the dispatch could start",
            clock(),
        )
    profiler = profiling.profiler
    # The failure is converted *outside* the span: a timeout or an exception escaping the harness
    # must close ``missions.harness`` as an error with its class, not as an ok stage whose
    # dispatch result happens to say FAILED (#1530 §7, §12). The usage atom, by contrast, is
    # recorded *inside* the span: it belongs to the stage that spent it, and a root span has no
    # span_end to carry it (#1667 F30).
    try:
        with profiler.span("missions.harness", component=Component.MISSIONS):
            try:
                result = await _run_with_timeout(harness, envelope, timeout, sleep)
            except TimeoutError:
                # The run had its whole budget, so it may have spent tokens this process cannot
                # see. One unknown atom keeps the trace partial instead of a complete zero
                # (#1667 F31, §8.3).
                # No result, so no model to name: the label stays unknown (#1840).
                _observe_usage(profiling, Usage(), model_label=None)
                raise
            # A blank model is no model named, exactly as on the Core's ask path (#1840 F2).
            _observe_usage(profiling, result.usage, model_label=result.provenance.model or None)
    except TimeoutError:
        return _failure(
            harness.name,
            envelope.dispatch_id,
            DispatchOutcome.TIMED_OUT,
            "dispatch exceeded its wall-clock or deadline budget; " + progress.diagnostic(),
            clock(),
            # #2240: what the attempt observed reaches the Core as evidence it reviews, not only
            # as a log line. It stays a TIMED_OUT proposal with no report, so nothing unfinished
            # is presented as a result; an engine that reported no observation says nothing.
            evidence=(_observed_evidence(progress),) if progress.observed() else (),
        )
    except Exception as exc:
        return _failure(
            harness.name,
            envelope.dispatch_id,
            DispatchOutcome.FAILED,
            # Content-free, so it is safe on every failure: an engine's own bound firing
            # (TransientInferenceError) otherwise drops the progress the worker retained.
            f"{type(exc).__name__}: {exc}; " + progress.diagnostic(),
            clock(),
        )
    if result.outcome in (DispatchOutcome.FAILED, DispatchOutcome.TIMED_OUT):
        # A harness may report failure in-band instead of raising (MissionHarness turns typed
        # inference failures into a FAILED result), so the branches above never see it: retain
        # the same content-free evidence here rather than discarding what the attempt observed.
        diagnostic = progress.diagnostic()
        if diagnostic not in result.log:
            result = replace(
                result,
                log=f"{result.log}; {diagnostic}" if result.log else diagnostic,
            )
    if result.outcome is DispatchOutcome.COMPLETED and progress.observed():
        # #1466: the Core reviews a proposal from what the engine actually did. The mission's
        # own evidence is its claims; this line is PPMA's content-free observation of the
        # attempt, so a narrated success cannot pass for an executed one.
        result = replace(result, evidence=(*result.evidence, _observed_evidence(progress)))
    if result.dispatch_id != envelope.dispatch_id:
        return _failure(
            harness.name,
            envelope.dispatch_id,
            DispatchOutcome.FAILED,
            f"harness returned dispatch_id {result.dispatch_id!r}, "
            f"expected {envelope.dispatch_id!r}",
            clock(),
            result=result,
        )
    try:
        with profiler.span("missions.artifact_check", component=Component.MISSIONS):
            contained = await asyncio.to_thread(
                _artifacts_within_workspace, result, envelope.workspace
            )
    except (OSError, RuntimeError) as exc:
        return _failure(
            harness.name,
            envelope.dispatch_id,
            DispatchOutcome.FAILED,
            f"artifact path resolution failed: {type(exc).__name__}: {exc}",
            clock(),
            result=result,
        )
    if not contained:
        return _failure(
            harness.name,
            envelope.dispatch_id,
            DispatchOutcome.FAILED,
            "artifact path escapes the dispatch workspace",
            clock(),
            result=result,
        )
    if result.outcome is DispatchOutcome.TIMED_OUT:
        # #2240: the structured evidence the raised timeout carries, beside whatever the harness
        # itself reported — and no effect from a run that never finished: it stages no artifact
        # and offers no proposed change, as ``BUDGET_EXCEEDED`` clears them, while its report,
        # evidence and log stay as diagnosis (review F1). Its artifacts are cleared only after
        # the containment check read them, so an escaping path is still the FAILED proposal it
        # was rather than a TIMED_OUT whose guard never ran (review F2).
        result = replace(
            result,
            artifacts=(),
            proposed_delta=None,
            evidence=(*result.evidence, _observed_evidence(progress))
            if progress.observed()
            else result.evidence,
        )
    if result.outcome is DispatchOutcome.COMPLETED:
        violation = _budget_violation(envelope, result)
        if violation is not None:
            return _budget_exceeded(result, violation)
    with profiler.span("missions.stage", component=Component.MISSIONS):
        return await asyncio.to_thread(stage, result, envelope.workspace)


async def _run_with_timeout(
    harness: Harness,
    envelope: DispatchEnvelope,
    timeout: float,
    sleep: Callable[[float], Awaitable[None]],
) -> DispatchResult:
    """Race the harness against the injected timer and settle both tasks before returning."""
    running = asyncio.create_task(harness.run(envelope))
    timer = asyncio.ensure_future(sleep(timeout))
    try:
        done, _ = await asyncio.wait((running, timer), return_when=asyncio.FIRST_COMPLETED)
        if running in done:
            return running.result()
        timer.result()
        raise TimeoutError
    finally:
        running.cancel()
        timer.cancel()
        await asyncio.gather(running, timer, return_exceptions=True)
