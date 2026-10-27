"""Fixtures for the conformance suite. Tests are skipped unless ``PPMA_BASE_URL`` is set.

The runner chooses the auth mode with ``PPMA_CONFORMANCE_AUTH`` (ADR-0030 decision 8; never
detected from the backend):

- ``dev`` (default): every test uses one static token (``PPMA_TOKEN``) for every app and read.
- ``strict``: the runner gives the owner token (``PPMA_OWNER_TOKEN``) and the suite mints app
  tokens itself. Only the strict-auth module and the route-requires-auth test run.

``PPMA_CONFORMANCE_ROTATION_GRACE`` (seconds) tells the suite the backend was started with a
shortened token-rotation grace, so the strict suite can watch a rotated token expire (#1503).
"""

import math
import os
from collections.abc import Iterator
from datetime import timedelta

import pytest

from ppma_conformance.builders import new_space
from ppma_conformance.client import ConformanceClient

STRICT_MODULES = frozenset({"test_strict_auth"})
"""Modules that run only in strict mode."""

BOTH_MODES = frozenset(
    {"test_auth", "test_linking", "test_calendar_connector", "test_gmail_connector"}
)
"""Modules that run in either mode."""


def auth_mode() -> str:
    """The runner's chosen auth mode: ``dev`` or ``strict``."""
    mode = os.environ.get("PPMA_CONFORMANCE_AUTH", "dev")
    if mode not in {"dev", "strict"}:
        raise pytest.UsageError(f"PPMA_CONFORMANCE_AUTH must be dev or strict, got {mode!r}")
    return mode


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip what the chosen auth mode does not cover."""
    mode = auth_mode()
    for item in items:
        module = item.path.stem
        if module in BOTH_MODES:
            continue
        if mode == "strict" and module not in STRICT_MODULES:
            item.add_marker(pytest.mark.skip(reason="dev-auth test; runner chose strict"))
        elif mode == "dev" and module in STRICT_MODULES:
            item.add_marker(pytest.mark.skip(reason="strict-auth test; runner chose dev"))


@pytest.fixture(scope="session")
def base_url() -> str:
    url = os.environ.get("PPMA_BASE_URL")
    if not url:
        pytest.skip("PPMA_BASE_URL not set; conformance needs a running backend")
    return url.rstrip("/")


@pytest.fixture(scope="session")
def token() -> str:
    return os.environ.get("PPMA_TOKEN", "conformance")


@pytest.fixture(scope="session")
def owner_token() -> str:
    token = os.environ.get("PPMA_OWNER_TOKEN")
    if not token:
        pytest.fail("PPMA_CONFORMANCE_AUTH=strict needs the owner token in PPMA_OWNER_TOKEN")
    return token


@pytest.fixture(scope="session")
def timeout() -> float:
    raw = os.environ.get("PPMA_CONFORMANCE_TIMEOUT")
    return float(raw) if raw else 10.0


@pytest.fixture(scope="session")
def rotation_grace() -> timedelta | None:
    """The backend's shortened rotation grace, or ``None`` for the contract's five minutes."""
    raw = os.environ.get("PPMA_CONFORMANCE_ROTATION_GRACE")
    if not raw:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        seconds = math.nan
    if not (math.isfinite(seconds) and seconds > 0):
        raise pytest.UsageError(f"PPMA_CONFORMANCE_ROTATION_GRACE must be seconds > 0: {raw!r}")
    return timedelta(seconds=seconds)


@pytest.fixture(scope="session")
def client(base_url: str, token: str, timeout: float) -> Iterator[ConformanceClient]:
    conformance = ConformanceClient(base_url, token=token, timeout=timeout)
    yield conformance
    conformance.close()


@pytest.fixture
def space() -> str:
    return new_space()
