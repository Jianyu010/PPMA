"""The App SDK runs on asyncio; all upstreams and contract responses are offline fakes."""

import pytest


@pytest.fixture
def anyio_backend() -> str:
    """Select the SDK's asyncio backend without requiring Trio."""
    return "asyncio"
