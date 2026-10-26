"""Parent-owned Linux child CPU/RSS evidence for #1287; never provider usage.

On Linux wait4 reaps the exact direct subprocess and returns kernel resource
accounting. Other platforms and unsupported/mock process wrappers keep these
optional metrics absent rather than borrowing another worker's usage.
"""

from __future__ import annotations

import math
import os
import subprocess
import sys
from time import monotonic, sleep


def wait_with_child_usage(
    process: subprocess.Popen[bytes], *, timeout: float
) -> tuple[int, dict[str, float | int]]:
    """Wait for one child and measure its own CPU and peak RSS when supported.

    This excludes grandchildren and does not measure long-session RSS growth,
    idle CPU, model tokens, or provider latency. Only completed direct Linux
    children get measurements; timeouts never get fabricated resource values.
    """
    if (
        sys.platform != "linux"
        or not hasattr(os, "wait4")
        or not hasattr(process, "_waitpid_lock")
    ):
        return process.wait(timeout=timeout), {}

    deadline = monotonic() + timeout
    while True:
        try:
            pid, status, usage = os.wait4(process.pid, os.WNOHANG)
        except (OSError, ChildProcessError):
            # Another actor may have reaped the process or wait4 may be
            # unavailable on the runner. Preserve the Popen wait/timeout
            # contract without inventing any resource measurements.
            return process.wait(timeout=max(0.0, deadline - monotonic())), {}
        if pid == process.pid:
            exit_code = os.waitstatus_to_exitcode(status)
            # wait4 already reaped the child; tell Popen not to wait/kill a
            # recycled PID on the caller's subsequent poll or cleanup.
            process.returncode = exit_code
            cpu = usage.ru_utime + usage.ru_stime
            rss_kib = usage.ru_maxrss
            if (
                math.isfinite(cpu)
                and cpu >= 0
                and type(rss_kib) is int
                and rss_kib >= 0
            ):
                return exit_code, {
                    "cpu_active_seconds": round(cpu, 6),
                    "peak_rss_bytes": rss_kib * 1024,
                }
            return exit_code, {}
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(process.args, timeout)
        sleep(min(0.01, remaining))
