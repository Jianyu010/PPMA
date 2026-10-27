"""Worker — run one bounded dispatch through the ``Harness`` port (ARCHITECTURE.md §2, 03).

The worker is the proposal-side runner: it enforces the dispatch's wall-clock, deadline, cost and
token budgets, never lets a harness exception propagate (the failure is staged for the Core to
review), and sanitizes the result before returning. Blocking filesystem checks are offloaded to a
worker thread with ``asyncio.to_thread`` so the event loop never blocks (AGENTS.md §7). Whatever
comes back is still a PROPOSAL — the Epistemic Core is the sole commit authority (AGENTS.md
invariant 4).
"""

import asyncio
import math
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from ppma.hyper_agent.ports.harness import (
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    Harness,
)
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from ppma.missions.staging import stage


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _timeout_seconds(envelope: DispatchEnvelope, now: datetime) -> float:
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


def _failure(
    harness_name: str,
    dispatch_id: str,
    outcome: DispatchOutcome,
    log: str,
    at: datetime,
    *,
    result: DispatchResult | None = None,
) -> DispatchResult:
    return DispatchResult(
        dispatch_id=dispatch_id,
        outcome=outcome,
        report=result.report if result else "",
        evidence=result.evidence if result else (),
        artifacts=(),
        log=f"{log}\n{result.log}" if result and result.log else log,
        proposed_delta=None,
        usage=result.usage if result else Usage(),
        provenance=result.provenance
        if result
        else ModelProvenance(adapter=harness_name, model=None, at=at),
    )


def failed_proposal(harness_name: str, dispatch_id: str, log: str, at: datetime) -> DispatchResult:
    """A FAILED proposal for a step that never reached the harness (e.g. workspace preparation).

    Same shape as a harness exception's proposal, so the Core reviews a failed checkout exactly
    as it reviews any other failed run.
    """
    return _failure(harness_name, dispatch_id, DispatchOutcome.FAILED, log, at)


async def run_dispatch(
    harness: Harness,
    envelope: DispatchEnvelope,
    *,
    clock: Callable[[], datetime] = _utc_now,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> DispatchResult:
    """Run ``envelope`` on ``harness`` under its budget and return a staged ``DispatchResult``.

    A non-positive budget (wall clock or deadline) and an ``asyncio.TimeoutError`` both yield a
    ``TIMED_OUT`` proposal. A COMPLETED result whose usage exceeds the cost or token budget yields
    a ``BUDGET_EXCEEDED`` proposal. A harness exception, a result whose ``dispatch_id`` does not
    match the envelope, an artifact whose path escapes the workspace, or an artifact path that
    cannot be resolved (a symlink loop or an ``OSError``) yield a ``FAILED`` proposal.
    """
    now = clock()
    timeout = _timeout_seconds(envelope, now)
    if timeout <= 0:
        return _failure(
            harness.name,
            envelope.dispatch_id,
            DispatchOutcome.TIMED_OUT,
            "budget exhausted before the dispatch could start",
            clock(),
        )
    try:
        result = await _run_with_timeout(harness, envelope, timeout, sleep)
    except TimeoutError:
        return _failure(
            harness.name,
            envelope.dispatch_id,
            DispatchOutcome.TIMED_OUT,
            "dispatch exceeded its wall-clock or deadline budget",
            clock(),
        )
    except Exception as exc:
        return _failure(
            harness.name,
            envelope.dispatch_id,
            DispatchOutcome.FAILED,
            f"{type(exc).__name__}: {exc}",
            clock(),
        )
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
        contained = await asyncio.to_thread(_artifacts_within_workspace, result, envelope.workspace)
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
    if result.outcome is DispatchOutcome.COMPLETED:
        violation = _budget_violation(envelope, result)
        if violation is not None:
            return _budget_exceeded(result, violation)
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
