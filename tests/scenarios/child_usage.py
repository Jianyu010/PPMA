"""Parent-owned Linux child CPU/RSS evidence for #1287; never provider usage.

Linux wait4 reaps the exact direct subprocess and returns kernel resource
accounting for that child, potentially including descendants it waited for.
A pidfd lets the parent sleep until exit without adding polling
jitter to short case wall times. Other platforms and unsupported/mock process
wrappers keep optional metrics absent rather than borrowing another worker's.
"""

from __future__ import annotations

import math
import os
import select
import subprocess
import sys
from time import monotonic, sleep
from typing import Any


def _reap_once(
    process: subprocess.Popen[bytes],
) -> tuple[bool, tuple[int, dict[str, float | int]] | None]:
    """Poll/reap under Popen's waitpid lock; never race its poll()/wait().

    Return (supported, result). A None result means the child is still running;
    unsupported wait4 accounting means the caller must use Popen.wait().
    """
    # CPython Popen owns this lock, but typeshed omits the private attribute.
    # The caller checks availability before entering this Linux-only path.
    with vars(process)["_waitpid_lock"]:
        if process.returncode is not None:
            # Another Popen waiter has already reaped the child; do not
            # attribute unrelated process-wide resource counters to it.
            return True, (process.returncode, {})
        try:
            pid, status, usage = os.wait4(process.pid, os.WNOHANG)
        except (OSError, ChildProcessError):
            return False, None
        if pid == 0:
            return True, None
        exit_code = os.waitstatus_to_exitcode(status)
        process.returncode = exit_code
        cpu = usage.ru_utime + usage.ru_stime
        rss_kib = usage.ru_maxrss
        if math.isfinite(cpu) and cpu >= 0 and type(rss_kib) is int and rss_kib >= 0:
            return True, (
                exit_code,
                {"cpu_active_seconds": round(cpu, 6), "peak_rss_bytes": rss_kib * 1024},
            )
        return True, (exit_code, {})


def wait_with_child_usage(
    process: subprocess.Popen[bytes], *, timeout: float
) -> tuple[int, dict[str, float | int]]:
    """Wait for one child and measure kernel CPU and peak RSS when supported.

    The helper owns the child's wait, coordinating with Popen.poll()/wait().
    Linux wait4 may include descendants waited for by the child; it does not
    account for unwaited descendants, long-session RSS growth, idle CPU or
    model usage. Timeout never fabricates measurements or an exit status.
    """
    if sys.platform != "linux" or not hasattr(os, "wait4") or not hasattr(process, "_waitpid_lock"):
        return process.wait(timeout=timeout), {}

    deadline = monotonic() + timeout
    pidfd: int | None = None
    poller: Any = None
    if hasattr(os, "pidfd_open") and hasattr(select, "poll"):
        try:
            pidfd = os.pidfd_open(process.pid)
            poller = select.poll()
            poller.register(pidfd, select.POLLIN)
        except OSError:
            if pidfd is not None:
                os.close(pidfd)
            pidfd = None
            poller = None
    try:
        while True:
            supported, result = _reap_once(process)
            if result is not None:
                return result
            remaining = deadline - monotonic()
            if not supported:
                return process.wait(timeout=max(0.0, remaining)), {}
            if remaining <= 0:
                # A child may exit after the last WNOHANG poll but before the
                # deadline check. Do not convert that completion to a timeout.
                supported, result = _reap_once(process)
                if result is not None:
                    return result
                if not supported:
                    return process.wait(timeout=0), {}
                raise subprocess.TimeoutExpired(process.args, timeout)
            if poller is not None:
                # Kernel notification avoids 100 wakeups/second and 10ms
                # quantization on normal Linux; cap one wait to 60 seconds.
                poller.poll(min(60_000, max(1, math.ceil(remaining * 1000))))
            else:
                # Older Linux kernels: bounded fallback, still fail closed.
                sleep(min(0.01, remaining))
    finally:
        if pidfd is not None:
            os.close(pidfd)
