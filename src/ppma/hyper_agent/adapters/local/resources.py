"""Read-only CPU/RSS sampling of the configured Ollama process tree (#773).

No prompt, model load, process control or durable state. CPU is a delta of OS CPU time;
100% means one logical core. RSS is resident process memory, not the download size and
not a claim about GPU allocations. A shared daemon includes its other clients' work.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import platform
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ppma.hyper_agent.ports.settings import LocalEngineView

INTERVAL = 2.0
STALE_AFTER = 6.0


@dataclass(frozen=True)
class Process:
    pid: int
    parent: int
    started: str
    cpu_seconds: float
    rss_bytes: int
    command: str


def _command(argv: list[str]) -> str:
    if platform.system() == "Darwin":
        # A LaunchAgent need not have the interactive shell's /usr/sbin in PATH.
        argv = [{"lsof": "/usr/sbin/lsof", "ps": "/bin/ps"}.get(argv[0], argv[0]), *argv[1:]]
    result = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        check=False,
        timeout=1,
        env={**os.environ, "LC_ALL": "C"},
    )
    if result.returncode != 0:
        raise OSError("resource observation unavailable")
    return result.stdout


def _seconds(value: str) -> float:
    days, _, clock = value.rpartition("-")
    fields = clock.split(":")
    if len(fields) not in (2, 3):
        raise ValueError("invalid process CPU time")
    seconds = 0.0
    for part in fields:
        seconds = seconds * 60 + float(part)
    seconds += int(days) * 86400 if days else 0
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError("invalid process CPU time")
    return seconds


def process_tree(
    endpoint: str, *, run: Callable[[list[str]], str] = _command
) -> tuple[Process, ...]:
    """Only the listener at this loopback endpoint and its descendants; no argv exposed.

    macOS/Linux use ps+lsof. Missing tools/permissions mean unknown, never all processes
    named Ollama or an unrelated service at a different port.
    """
    url = urlsplit(endpoint)
    if url.scheme != "http" or url.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("resource observation requires a loopback HTTP endpoint")
    host = url.hostname
    address = f"[{host}]" if host == "::1" else host
    listeners = run(
        ["lsof", "-nP", "-a", f"-iTCP@{address}:{url.port or 80}", "-sTCP:LISTEN", "-Fp"]
    )
    roots = {int(line[1:]) for line in listeners.splitlines() if line.startswith("p")}
    if len(roots) != 1:
        raise OSError("no unique runtime listener")
    rows: dict[int, Process] = {}
    # comm, not args: never collect another process's tokens or prompt on its command line.
    for line in run(["ps", "-axo", "pid=,ppid=,lstart=,time=,rss=,comm="]).splitlines():
        fields = line.split(maxsplit=9)
        if len(fields) != 10:
            continue
        pid, parent = int(fields[0]), int(fields[1])
        rows[pid] = Process(
            pid,
            parent,
            " ".join(fields[2:7]),
            _seconds(fields[7]),
            int(fields[8]) * 1024,
            fields[9],
        )
    root = next(iter(roots))
    if root not in rows or Path(rows[root].command).name != "ollama":
        raise OSError("listener is not the configured runtime")
    selected = set(roots)
    while children := {p.pid for p in rows.values() if p.parent in selected} - selected:
        selected.update(children)
    return tuple(rows[pid] for pid in sorted(selected))


def _key(view: LocalEngineView) -> tuple[str, str, str | None, str | None]:
    return view.deployment_mode, view.provider, view.base_url, view.model


def _empty(view: LocalEngineView, status: str) -> dict[str, Any]:
    return {
        "model": view.model,
        "status": status,
        "cpu_percent": None,
        "memory_bytes": None,
        "sampled_at": None,
        "scope": "runtime_process_tree",
        "cpu_basis": "one_core",
        "memory_basis": "rss",
    }


class LocalResources:
    """One background sampler per server; HTTP reads only its cache.

    Switching/detaching immediately invalidates the old sample, even if an OS read is
    still in flight. All blocking OS work runs in a worker thread with bounded commands.
    """

    def __init__(
        self,
        target: Callable[[], LocalEngineView],
        *,
        read: Callable[[str], tuple[Process, ...]] = process_tree,
        system: str = platform.system(),
        monotonic: Callable[[], float] = time.monotonic,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        performance: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._target, self._read, self._system = target, read, system
        self._monotonic, self._clock = monotonic, clock
        self._performance = performance
        self._sample: dict[str, Any] | None = None
        self._sample_key: tuple[str, str, str | None, str | None] | None = None
        self._sample_time = 0.0
        self._previous: tuple[float, dict[tuple[int, str], float]] | None = None
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def snapshot(self) -> dict[str, Any] | None:
        view = self._target()
        if view.deployment_mode == "none" or not view.model or not view.base_url:
            return None
        if self._system not in {"Darwin", "Linux"} or view.provider != "ollama":
            result = _empty(view, "unsupported")
        elif _key(view) != self._sample_key or self._sample is None:
            result = _empty(view, "sampling")
        elif self._monotonic() - self._sample_time > STALE_AFTER:
            result = _empty(view, "stale")
        else:
            result = dict(self._sample)
        if self._performance is not None:
            result.update(self._performance())
        return result

    async def sample(self) -> None:
        """One observation, exposed separately for deterministic, model-free tests."""
        view = self._target()
        key = _key(view)
        if key != self._sample_key:
            self._previous = None
        result = _empty(view, "unavailable")
        if (
            view.deployment_mode != "none"
            and view.model
            and view.base_url
            and view.provider == "ollama"
            and self._system in {"Darwin", "Linux"}
        ):
            try:
                processes = await asyncio.to_thread(self._read, view.base_url)
                if not processes:
                    raise OSError("no observed runtime")
                now = self._monotonic()
                current = {(p.pid, p.started): p.cpu_seconds for p in processes}
                cpu = None
                if self._previous is not None:
                    before, counters = self._previous
                    elapsed = now - before
                    # New/exited/reused PIDs need a baseline; never invent zero for a new runner.
                    if elapsed > 0 and current.keys() == counters.keys():
                        deltas = [value - counters[pid] for pid, value in current.items()]
                        if all(delta >= 0 for delta in deltas):
                            cpu = round(sum(deltas) / elapsed * 100, 1)
                self._previous = now, current
                result.update(
                    status="ok",
                    cpu_percent=cpu,
                    memory_bytes=sum(p.rss_bytes for p in processes),
                    sampled_at=self._clock().isoformat(),
                )
            except (OSError, ValueError, subprocess.SubprocessError):
                self._previous = None
        else:
            self._previous = None
        # All cache operations run on the event loop; the thread returns only OS observations.
        if _key(self._target()) == key:
            self._sample, self._sample_key = result, key
            self._sample_time = self._monotonic()

    def start(self) -> None:
        if self._task is None:
            self._stop.clear()
            self._task = asyncio.create_task(self._run(), name="local-resources")

    async def _run(self) -> None:
        while not self._stop.is_set():
            await self.sample()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=INTERVAL)

    async def close(self) -> None:
        self._stop.set()
        if self._task is not None:
            try:
                await self._task
            finally:
                self._task = None
