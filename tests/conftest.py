"""Shared pytest fixtures.

The AnyIO pytest plugin (ships with Starlette) runs ``@pytest.mark.anyio`` tests; this fixture
pins the backend to ``asyncio`` so async tests never depend on an extra ``trio`` install.
"""

import pytest


@pytest.fixture(autouse=True)
def _no_agent_sandbox(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never start a real agent process, so they don't depend on the host's sandbox.

    ``PPMA_AGENT_SANDBOX=off`` makes wiring's startup probe a plain ``true``; the sandbox's own
    tests pass ``environ`` explicitly and are unaffected.
    """
    monkeypatch.setenv("PPMA_AGENT_SANDBOX", "off")


@pytest.fixture
def anyio_backend() -> str:
    """Select the asyncio backend for AnyIO-driven tests."""
    return "asyncio"
