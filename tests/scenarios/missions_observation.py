"""Committed-state observations for the Missions in-suite cadence adapter."""

import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

from ppma.hyper_agent.ports.harness import DispatchOutcome
from ppma.hyper_agent.ports.tasks import Task


def observe(**facts: Any) -> None:
    """Export actual assertions' inputs only when the cadence runner requests evidence."""
    destination = os.environ.get("PPMA_MISSIONS_OBSERVATION")
    if destination:
        Path(destination).write_text(json.dumps(facts, sort_keys=True) + "\n", encoding="utf-8")


class AskCounter(Protocol):
    """The live agent wrapper the cadence tests count real asks with."""

    @property
    def started(self) -> int: ...

    @property
    def failed(self) -> int: ...

    @property
    def requests(self) -> Sequence[Any]: ...


class AskResult(Protocol):
    """The harness's own record of how the mission's ask ended."""

    @property
    def outcome(self) -> DispatchOutcome: ...

    @property
    def log(self) -> str: ...

    @property
    def report(self) -> str: ...


def assert_one_completed_real_ask(
    counter: AskCounter,
    results: Sequence[AskResult],
    errors: Sequence[str] = (),
    *,
    max_attempts: int | None = None,
) -> None:
    """One asked, completed mission within the call policy; a failure names the engine's error.

    The Weekly lane's artifact is the only evidence a failed mission case leaves behind, so the
    assertion text is the diagnostic: a refused gateway, an unset key or a spend cap reaches it
    as ``engine_error=<the harness's log>`` (or ``harness_error=<the raised exception>`` when the
    ask never produced a result) instead of a bare count (#1284).
    """
    failure = (
        f"attempts={counter.started} answered={len(counter.requests)} "
        f"failed_asks={counter.failed} harness_results={len(results)}"
    )
    if results:
        failure += (
            f" outcome={results[-1].outcome.value}"
            f" engine_error={results[-1].log.strip() or '<no diagnostic>'}"
        )
    if errors:
        # A raised ask records no DispatchResult; without this the engine's own text is lost.
        failure += f" harness_error={errors[-1].strip() or '<no diagnostic>'}"
    if max_attempts is not None:
        assert 1 <= counter.started <= max_attempts, (
            f"one real mission ask within the call policy's bound: {failure}"
        )
    assert len(counter.requests) == 1, (
        f"one answered mission ask; only the call policy retries it: {failure}"
    )
    assert results, f"the mission harness recorded no result: {failure}"
    # A policy or executor retry leaves its failed attempt's result behind; the last one is how
    # the mission ended, and a failed one carries the engine's error.
    result = results[-1]
    assert result.outcome is DispatchOutcome.COMPLETED, (
        f"the real mission ask did not complete: {failure}"
    )
    tasks = [request.task for request in counter.requests]
    assert tasks == [Task.MISSION_RUN], (
        f"the real engine answered a different ask: {tasks}; {failure}"
    )
    assert result.report.strip(), f"a completed mission reported nothing: {failure}"
