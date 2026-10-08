"""Fixtures for the conformance suite. Tests are skipped unless ``PPMA_BASE_URL`` is set."""

import os
from collections.abc import Iterator

import pytest

from ppma_conformance.builders import new_space
from ppma_conformance.client import ConformanceClient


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
def timeout() -> float:
    raw = os.environ.get("PPMA_CONFORMANCE_TIMEOUT")
    return float(raw) if raw else 10.0


@pytest.fixture(scope="session")
def client(base_url: str, token: str, timeout: float) -> Iterator[ConformanceClient]:
    conformance = ConformanceClient(base_url, token=token, timeout=timeout)
    yield conformance
    conformance.close()


@pytest.fixture
def space() -> str:
    return new_space()
