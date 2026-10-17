"""Offline fixtures for the notify connector."""

import pytest


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
