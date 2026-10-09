"""Worker — run one bounded job through the ``Harness`` port (docs/architecture.md §2, 03).

The worker is the proposal-side runner: it enforces the job's wall-clock, deadline, cost and
token budgets, never lets a harness exception propagate (the failure is staged for the Core to
review), and sanitizes the result before returning. Blocking filesystem checks are offloaded to a
worker thread with ``asyncio.to_thread`` so the event loop never blocks (AGENTS.md §7). Whatever
comes back is still a PROPOSAL — the Epistemic Core is the sole commit authority (AGENTS.md
invariant 4).
"""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from ppma.agents.staging import stage
from ppma.gateway.harness import Harness, JobEnvelope, JobOutcome, JobResult
from ppma.gateway.types import ModelProvenance, Usage


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _timeout_seconds(envelope: JobEnvelope, now: datetime) -> float:
    seconds = float(envelope.budget.max_wall_seconds)
    if envelope.deadline is not None:
        seconds = min(seconds, (envelope.deadline - now).total_seconds())
    return seconds


def _artifacts_within_workspace(result: JobResult, workspace: Path) -> bool:
    root = workspace.resolve()
    return all((workspace / a.path).resolve().is_relative_to(root) for a in result.artifacts)


def _budget_violation(envelope: JobEnvelope, result: JobResult) -> str | None:
    """Return one line naming the budget the result exceeded, or ``None`` if within all limits."""
    budget = envelope.budget
    usage = result.usage
    if budget.max_cost_usd is not None and usage.cost_usd > budget.max_cost_usd:
        return f"cost budget exceeded (used {usage.cost_usd} of {budget.max_cost_usd})"
    if budget.max_tokens is not None:
        tokens = usage.input_tokens + usage.output_tokens
        if tokens > budget.max_tokens:
            return f"token budget exceeded (used {tokens} of {budget.max_tokens})"
    return None


def _budget_exceeded(result: JobResult, log: str) -> JobResult:
    """Demote a COMPLETED result to BUDGET_EXCEEDED, preserving spend accounting.

    The harness's ``usage`` and ``provenance`` are kept so the Core can account for the real
    spend; only the outcome, log and accepted payload (report/artifacts/proposed_delta) change.
    """
    return replace(
        result,
        outcome=JobOutcome.BUDGET_EXCEEDED,
        report="",
        artifacts=(),
        proposed_delta=None,
        log=log,
    )


def _failure(
    harness_name: str, job_id: str, outcome: JobOutcome, log: str, at: datetime
) -> JobResult:
    return JobResult(
        job_id=job_id,
        outcome=outcome,
        report="",
        evidence=(),
        artifacts=(),
        log=log,
        proposed_delta=None,
        usage=Usage(),
        provenance=ModelProvenance(adapter=harness_name, model=None, at=at),
    )


async def run_job(
    harness: Harness,
    envelope: JobEnvelope,
    *,
    clock: Callable[[], datetime] = _utc_now,
) -> JobResult:
    """Run ``envelope`` on ``harness`` under its budget and return a staged ``JobResult``.

    A non-positive budget (wall clock or deadline) and an ``asyncio.TimeoutError`` both yield a
    ``TIMED_OUT`` proposal. A COMPLETED result whose usage exceeds the cost or token budget yields
    a ``BUDGET_EXCEEDED`` proposal. A harness exception, a result whose ``job_id`` does not match
    the envelope, an artifact whose path escapes the workspace, or an artifact path that cannot be
    resolved (a symlink loop or an ``OSError``) yield a ``FAILED`` proposal.
    """
    now = clock()
    timeout = _timeout_seconds(envelope, now)
    if timeout <= 0:
        return _failure(
            harness.name,
            envelope.job_id,
            JobOutcome.TIMED_OUT,
            "budget exhausted before the job could start",
            clock(),
        )
    try:
        result = await asyncio.wait_for(harness.run(envelope), timeout=timeout)
    except TimeoutError:
        return _failure(
            harness.name,
            envelope.job_id,
            JobOutcome.TIMED_OUT,
            "job exceeded its wall-clock or deadline budget",
            clock(),
        )
    except Exception as exc:
        return _failure(
            harness.name,
            envelope.job_id,
            JobOutcome.FAILED,
            f"{type(exc).__name__}: {exc}",
            clock(),
        )
    if result.job_id != envelope.job_id:
        return _failure(
            harness.name,
            envelope.job_id,
            JobOutcome.FAILED,
            f"harness returned job_id {result.job_id!r}, expected {envelope.job_id!r}",
            clock(),
        )
    try:
        contained = await asyncio.to_thread(_artifacts_within_workspace, result, envelope.workspace)
    except (OSError, RuntimeError) as exc:
        return _failure(
            harness.name,
            envelope.job_id,
            JobOutcome.FAILED,
            f"artifact path resolution failed: {type(exc).__name__}: {exc}",
            clock(),
        )
    if not contained:
        return _failure(
            harness.name,
            envelope.job_id,
            JobOutcome.FAILED,
            "artifact path escapes the job workspace",
            clock(),
        )
    if result.outcome is JobOutcome.COMPLETED:
        violation = _budget_violation(envelope, result)
        if violation is not None:
            return _budget_exceeded(result, violation)
    return await asyncio.to_thread(stage, result, envelope.workspace)
