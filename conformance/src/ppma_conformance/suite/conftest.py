"""Fixtures for the conformance suite. Tests are skipped unless ``PPMA_BASE_URL`` is set."""

import os

import pytest


@pytest.fixture(scope="session")
def base_url() -> str:
    url = os.environ.get("PPMA_BASE_URL")
    if not url:
        pytest.skip("PPMA_BASE_URL not set; conformance needs a running backend")
    return url.rstrip("/")
