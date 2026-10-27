"""Offline fixtures: anyio runs on asyncio, and the fake provider serves on a loopback socket."""

import pytest


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"
