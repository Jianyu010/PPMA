"""Offline connector tests use asyncio, matching the host's execution loop."""

import pytest


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
