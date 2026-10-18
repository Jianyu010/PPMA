"""The App SDK runs on asyncio; all upstreams and contract responses are offline fakes."""

import pytest


@pytest.fixture
def anyio_backend() -> str:
    """Select the SDK's asyncio backend without requiring Trio."""
    return "asyncio"


@pytest.fixture(autouse=True)
def no_system_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    """The host's own system proxy never reaches a test (#709); a test that wants one sets it."""
    monkeypatch.setattr("ppma_bridge.google.transport.system_proxy", lambda host: None)
    monkeypatch.delenv("PPMA_GOOGLE_PROXY", raising=False)
    monkeypatch.setattr("ppma_bridge.google.transport._cache", {})
