"""Running the Claude Code CLI as a child process: the invocation, the runner, the env scrub.

Kept apart from ``claude_code`` so the agent is about prompts and results and this module about
processes. ``run_subprocess`` is the default ``Runner``; tests inject a stub. A timeout kills the
child and re-raises ``TimeoutError`` for the agent to classify as transient.

The child leads its own session and process group, so a kill reaches everything it started (a
tool-using agent's grandchildren, the sandbox wrapper's child), not only the direct child (#164).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from ppma.hyper_agent.adapters.agents._sandbox import ENV_SECRETS

SCRUBBED_ENV = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", *ENV_SECRETS)
"""Environment variables removed from the child: the markers of a running Claude Code session
(so it runs from inside one) and PPMA's owner token (ADR-0030; no agent may hold it)."""


@dataclass(frozen=True, slots=True)
class Invocation:
    """One CLI run: argv, the prompt on stdin, a wall-clock limit, the child env and cwd."""

    argv: tuple[str, ...]
    stdin: bytes
    timeout: float
    env: Mapping[str, str]
    cwd: Path


@dataclass(frozen=True, slots=True)
class CompletedRun:
    """What the runner returns: exit code, stdout and stderr bytes."""

    returncode: int
    stdout: bytes
    stderr: bytes


Runner = Callable[[Invocation], Awaitable[CompletedRun]]


async def run_subprocess(call: Invocation) -> CompletedRun:
    """The default runner: ``asyncio.create_subprocess_exec``; a timeout or a cancelled caller
    (shutdown, a mission's deadline) kills the child's whole process group so no headless agent,
    nor anything it started, outlives its generation."""
    process = await asyncio.create_subprocess_exec(
        *call.argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=dict(call.env),
        cwd=str(call.cwd),
        start_new_session=True,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(call.stdin), call.timeout)
    except (TimeoutError, asyncio.CancelledError):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)  # the group id is the leader's pid
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        with contextlib.suppress(Exception):
            await process.wait()
        raise
    return CompletedRun(process.returncode or 0, stdout, stderr)


def scrub_env(environ: Mapping[str, str]) -> dict[str, str]:
    """A copy of ``environ`` without ``SCRUBBED_ENV`` (session markers and the owner token)."""
    return {key: value for key, value in environ.items() if key.upper() not in SCRUBBED_ENV}
