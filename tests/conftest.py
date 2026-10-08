"""Shared pytest fixtures.

The AnyIO pytest plugin (ships with Starlette) runs ``@pytest.mark.anyio`` tests; this fixture
pins the backend to ``asyncio`` so async tests never depend on an extra ``trio`` install.
"""

import pytest


@pytest.fixture
def anyio_backend() -> str:
    """Select the asyncio backend for AnyIO-driven tests."""
    return "asyncio"
