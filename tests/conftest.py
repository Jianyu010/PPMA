"""Shared pytest fixtures.

The AnyIO pytest plugin (ships with Starlette) runs ``@pytest.mark.anyio`` tests; this fixture
pins the backend to ``asyncio`` so async tests never depend on an extra ``trio`` install.
"""

import pytest


@pytest.fixture(autouse=True)
def _no_agent_sandbox(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Offline tests start no real agent process, so they don't depend on the host's sandbox.

    ``PPMA_AGENT_SANDBOX=off`` skips wiring's startup probe; the sandbox's own tests pass
    ``environ`` explicitly. ``live`` tests start the real CLI and keep the sandbox.
    """
    if request.node.get_closest_marker("live") is None:
        monkeypatch.setenv("PPMA_AGENT_SANDBOX", "off")


@pytest.fixture
def anyio_backend() -> str:
    """Select the asyncio backend for AnyIO-driven tests."""
    return "asyncio"
