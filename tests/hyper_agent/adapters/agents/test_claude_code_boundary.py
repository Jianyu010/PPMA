"""§20 B11: a shape repair's own bound, against a real clock and a real child process.

The three B11 checks in ``test_claude_code`` inject a clock that ticks a fixed second per call
and a stub runner, so they pin the *number* the agent computes at each call — (3 s then 2 s), a
refusal that started nothing, and a refusal that reports the one call it made. What they cannot
say is that the number reaches a process: the runner never spawns anything, so a bound computed
and then ignored looks exactly like one that binds.

This file closes that half with the harness the suite already carries for ``run_subprocess``
(``test_subprocess`` kills a real ``sleep`` at its timeout and checks the pid is gone): the same
stub CLI is given to ``ClaudeCodeAgent`` through its injectable ``command``, the real
``run_subprocess`` is left as the runner, and the clock is the wall clock. So the repair that
starts with a sliver of the deadline left is a real child killed at that sliver, not a number
inspected before the fact.

What is pinned, in one dispatch:

* **Entry and repair share one deadline.** The first child starts with very nearly the whole
  window and finishes by itself; the second starts with only what the first left, so the two
  bounds differ by about the first child's own running time. A fresh bound would make them equal.
* **The sliver binds the child.** The second child is ``sleep 30``; the ask returns in about the
  window instead of thirty seconds, and the child's pid is gone afterwards, so the repair ran
  into its own timeout rather than being cut off by anything outside it.
* **The refusal at entry starts nothing.** A deadline that has gone leaves no child behind at
  all — not merely no runner call.

The clock is the wall clock and the window is three seconds rather than the interactive thirty,
so this file pays about three seconds of gate time; the rule it checks is the same at any window,
because every bound is the remainder of one deadline.

Offline: the "CLI" is a POSIX shell script written by the test. It prints one result document and
sleeps; it is not a model, opens no socket, and never runs Claude Code (invariant 12).
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ppma.hyper_agent.adapters.agents._subprocess import (
    CompletedRun,
    Invocation,
    Runner,
    SystemProxies,
    run_subprocess,
)
from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent
from ppma.hyper_agent.ports import PermanentInferenceError, TransientInferenceError
from tests.hyper_agent.adapters.agents.test_claude_code import _request, _result
from tests.hyper_agent.adapters.agents.test_subprocess import _gone, _gone_soon

# A shell script and POSIX signals: native Windows has its own coverage in
# ``test_windows_subprocess``, and this stand-in CLI is a POSIX script.
pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX shell/process-group tests")

WINDOW = 3.0
"""The deadline both calls share: three seconds instead of the interactive thirty, for gate time."""

FIRST_CHILD_SECONDS = 0.8
"""How long the first child runs before it answers: the sliver the repair is left with."""

STUB = """#!/bin/sh
set -u
n=$(cat "$STATE/n" 2>/dev/null || echo 0)
n=$((n + 1))
printf '%s\\n' "$n" > "$STATE/n"
printf '%s\\n' "$$" > "$STATE/pid.$n"
if [ "$n" -eq 1 ]; then
  sleep {first}
  cat "$STATE/first.json"
  printf '\\n'
  exit 0
fi
{second}
"""
"""A stand-in CLI: it reports its pid, answers the first call from a file, then does ``second``.

``HANG`` is the point of this file: a repair handed a fresh bound runs for thirty seconds, while
one handed the remainder of the deadline is killed in about a second. ``ANSWER`` lets the second
call answer at once, so a test about the two bounds need not wait out a kill.
"""

HANG = "exec sleep 30"
ANSWER = "cat \"$STATE/second.json\"\nprintf '\\n'\nexit 0"


def _no_sandbox(
    argv: Sequence[str], hidden: Sequence[Path], *, environ: Mapping[str, str]
) -> tuple[str, ...]:
    """Run the stand-in directly: the sandbox wrapper is not what this file is about."""
    return tuple(argv)


def _stub_cli(tmp_path: Path, *, second: str) -> Path:
    """Write the stand-in CLI, the first answer it prints, and the repair's answer if it has one."""
    (tmp_path / "first.json").write_bytes(_result(text="not json"))
    (tmp_path / "second.json").write_bytes(_result(structured={"verdict": "digest"}))
    script = tmp_path / "fake-claude"
    script.write_text(STUB.format(first=FIRST_CHILD_SECONDS, second=second), encoding="utf-8")
    script.chmod(0o755)
    return script


def _agent(script: Path, tmp_path: Path, run: Runner = run_subprocess) -> ClaudeCodeAgent:
    """The adapter over the stand-in CLI, on the wall clock, with a runner it is handed."""
    return ClaudeCodeAgent(
        command=str(script),
        hidden=(),
        clock=lambda: datetime.now(UTC),
        cwd=tmp_path,
        environ={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "STATE": str(tmp_path)},
        sandbox=_no_sandbox,
        run=run,
        # No system proxy lookup: the stand-in opens nothing.
        proxies=lambda: SystemProxies(),
    )


def _pids(tmp_path: Path) -> list[int]:
    """Every pid the stand-in reported, in the order it started."""
    files = sorted(tmp_path.glob("pid.*"), key=lambda path: int(path.suffix[1:]))
    return [int(path.read_text().strip()) for path in files]


def test_a_repair_with_a_sliver_left_is_a_real_child_killed_at_that_sliver(
    tmp_path: Path,
) -> None:
    """B11: one deadline bounds both children, and the repair's bound is the remainder."""
    agent = _agent(_stub_cli(tmp_path, second=HANG), tmp_path)
    deadline = datetime.now(UTC) + timedelta(seconds=WINDOW)

    started = time.monotonic()
    with pytest.raises(TransientInferenceError, match="timed out after") as info:
        asyncio.run(agent.ask(_request(deadline=deadline)))
    elapsed = time.monotonic() - started

    # The repair ran into its own bound: about the window, not the thirty seconds it slept for.
    assert elapsed < WINDOW + 5.0, "the repair was cut at its bound, not left to its own 30 s"

    # Two children really ran: the first answered, the repair hung.
    pids = _pids(tmp_path)
    assert len(pids) == 2, "the first call and the repair each started one child"
    first_pid, second_pid = pids
    assert second_pid != first_pid

    # Neither is left running: the first exited by itself, the repair was killed.
    assert _gone(first_pid)
    assert asyncio.run(_gone_soon(second_pid)), "a timed-out repair must not leave its child"

    assert info.value.calls == 2, "the first reply and the failed repair are both reported"


def test_the_repair_bound_is_the_first_bound_minus_what_the_first_child_spent(
    tmp_path: Path,
) -> None:
    """B11: the second bound is the remainder of one deadline, never a fresh one."""
    seen: list[Invocation] = []

    async def recording(invocation: Invocation) -> CompletedRun:
        seen.append(invocation)
        return await run_subprocess(invocation)

    agent = _agent(_stub_cli(tmp_path, second=ANSWER), tmp_path, run=recording)
    deadline = datetime.now(UTC) + timedelta(seconds=WINDOW)
    answer = asyncio.run(agent.ask(_request(deadline=deadline)))

    assert answer.json == {"verdict": "digest"}, "the repair is the answer that arrived"
    assert len(seen) == 2, "one answer and one repair, no third call"
    first, second = seen
    assert WINDOW - 0.6 <= first.timeout <= WINDOW, "the first call gets nearly the whole window"
    assert 0.0 < second.timeout < first.timeout - 0.4, (
        "the repair gets what the first child left, never a fresh bound: "
        f"{second.timeout:g}s of {first.timeout:g}s"
    )


def test_a_deadline_that_has_gone_starts_no_child_at_all(tmp_path: Path) -> None:
    """B11: the refusal at entry is a real refusal — no process, so no pid to find."""
    agent = _agent(_stub_cli(tmp_path, second=HANG), tmp_path)
    deadline = datetime.now(UTC) - timedelta(seconds=1)

    with pytest.raises(PermanentInferenceError, match="deadline has already passed") as info:
        asyncio.run(agent.ask(_request(deadline=deadline)))

    assert _pids(tmp_path) == [], "no child was started, so the stand-in never wrote a pid"
    assert info.value.calls == 0
