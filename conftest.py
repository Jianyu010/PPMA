"""Suite-wide fail-closed watchdog for CI test hangs (#660).

The timeout is opt-in via PPMA_TEST_TIMEOUT_SECONDS; developer runs are unaffected.
A stalled test dumps all Python thread stacks and exits with a failure status rather
than allowing the overall CI job to expire without naming the test.
"""

import faulthandler
import os
import sys
import threading
from collections.abc import Generator

import pytest


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None) -> Generator[None]:
    """Bound setup, call, and teardown of each test, including blocking native calls."""
    configured = os.environ.get("PPMA_TEST_TIMEOUT_SECONDS")
    if configured is None:
        yield
        return
    seconds = float(configured)
    if seconds <= 0:
        raise ValueError("PPMA_TEST_TIMEOUT_SECONDS must be positive")

    finished = threading.Event()
    gate = threading.Lock()

    def abort_hang() -> None:
        with gate:
            if finished.is_set():
                return
            print(
                f"\nTIMEOUT after {seconds:g}s in pytest item: {item.nodeid}",
                file=sys.__stderr__,
                flush=True,
            )
            faulthandler.dump_traceback(file=sys.__stderr__, all_threads=True)
            os._exit(124)  # Cannot safely unwind a blocking native call

    watchdog = threading.Timer(seconds, abort_hang)
    watchdog.daemon = True
    watchdog.start()
    try:
        yield
    finally:
        with gate:
            finished.set()
        watchdog.cancel()
