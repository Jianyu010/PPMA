"""Tests for ``ppma.runtime.ingress.router`` — System-1 triage of an event into a lane."""

import logging

import pytest

from ppma.hyper_agent.adapters.models.fake import FakeDecider
from ppma.hyper_agent.ports.models import DecideRequest, Decision
from ppma.runtime.ingress.router import Router
from tests.runtime import helpers


class _FailingDecider:
    """A decider that always raises, to prove the router fails open."""

    async def decide(self, request: DecideRequest) -> Decision:
        raise RuntimeError("decide down")


@pytest.mark.anyio
async def test_standard_type_routes_to_background() -> None:
    router = Router(FakeDecider())

    assert await router.route(helpers.event("s1", "command.outcome", payload={})) == "background"


@pytest.mark.parametrize("type_", ["user.request", "user.correction"])
@pytest.mark.anyio
async def test_user_event_routes_to_interactive(type_: str) -> None:
    # A user is waiting on user.* events, so they outrank app facts and skip System-1 triage.
    router = Router(FakeDecider())

    assert await router.route(helpers.event("s1", type_, payload={"text": "x"})) == "interactive"


@pytest.mark.anyio
async def test_app_specific_type_triages_to_none_by_default() -> None:
    router = Router(FakeDecider())

    assert await router.route(helpers.event("s1", "notes.page_saved")) is None


@pytest.mark.anyio
async def test_attended_app_specific_type_routes_to_background() -> None:
    router = Router(FakeDecider(rules={"runtime.triage": "attend"}))

    assert await router.route(helpers.event("s1", "notes.page_saved")) == "background"


@pytest.mark.anyio
async def test_decider_failure_fails_open_to_background(
    caplog: pytest.LogCaptureFixture,
) -> None:
    router = Router(_FailingDecider())

    with caplog.at_level(logging.ERROR, logger="ppma.runtime.ingress.router"):
        assert await router.route(helpers.event("s1", "notes.page_saved")) == "background"

    assert any("decider failed" in record.getMessage() for record in caplog.records)
