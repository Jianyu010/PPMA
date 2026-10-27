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


@pytest.fixture(autouse=True)
def _english_locale(monkeypatch: pytest.MonkeyPatch) -> None:
    """Child processes speak English, whatever the host's locale (#1277).

    The GUI picks its language from ``navigator.languages`` (``i18n.js``), which Node takes from
    ``LC_ALL``/``LANG``; the GUI tests find elements by English text, so on a zh-CN host they
    would see 简体中文 and fail. Pinning the locale here covers every ``node`` the tests start.
    """
    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
    monkeypatch.setenv("LANG", "en_US.UTF-8")


@pytest.fixture
def anyio_backend() -> str:
    """Select the asyncio backend for AnyIO-driven tests."""
    return "asyncio"
