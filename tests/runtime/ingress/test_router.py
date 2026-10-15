"""Tests for ``ppma.runtime.ingress.router``: System-1 triage (legacy) and the v0 lane rules."""

import logging

import pytest

from ppma.hyper_agent.adapters.models.fake import FakeDecider
from ppma.hyper_agent.ports.models import DecideRequest, Decision
from ppma.runtime.ingress.router import Router, V0Router
from tests.runtime import helpers

IMPORT_TYPES = ["import.started", "import.item", "import.finished"]


class _FailingDecider:
    """A decider that always raises, to prove the router fails open."""

    async def decide(self, request: DecideRequest) -> Decision:
        raise RuntimeError("decide down")


class _CountingDecider(FakeDecider):
    """A decider that counts its calls, to prove a route skipped System-1."""

    def __init__(self) -> None:
        super().__init__(rules={"runtime.triage": "attend"})
        self.calls = 0

    async def decide(self, request: DecideRequest) -> Decision:
        self.calls += 1
        return await super().decide(request)


class _ImportSessions:
    """A stub core: ``import_open`` answers from a set of spaces and records what was asked."""

    def __init__(self, open_spaces: set[str] | None = None) -> None:
        self.open_spaces = open_spaces or set()
        self.asked: list[str] = []

    def import_open(self, space: str) -> bool:
        self.asked.append(space)
        return space in self.open_spaces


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


@pytest.mark.parametrize("type_", IMPORT_TYPES)
@pytest.mark.anyio
async def test_legacy_router_records_import_sessions_without_triage(type_: str) -> None:
    # An import session is a v0 feature: the legacy pipeline records it and runs no intake.
    decider = _CountingDecider()
    router = Router(decider)

    assert await router.route(helpers.event("s1", type_, app="megaentrance")) is None
    assert decider.calls == 0
    # The decider is live: an app-specific type still reaches it.
    assert await router.route(helpers.event("s1", "notes.page_saved")) == "background"
    assert decider.calls == 1


# ---------------------------------------------------------------- V0Router


@pytest.mark.parametrize("type_", ["user.request", "user.correction"])
@pytest.mark.anyio
async def test_v0_user_event_routes_to_interactive_without_asking_the_core(type_: str) -> None:
    core = _ImportSessions({"s1"})
    router = V0Router(core)

    assert await router.route(helpers.event("s1", type_, payload={"text": "x"})) == "interactive"
    assert core.asked == []


@pytest.mark.parametrize("type_", ["command.outcome", *IMPORT_TYPES])
@pytest.mark.anyio
async def test_v0_standard_types_route_to_background_even_during_an_import(type_: str) -> None:
    core = _ImportSessions({"s1"})
    router = V0Router(core)

    assert await router.route(helpers.event("s1", type_, payload={})) == "background"
    assert core.asked == []


@pytest.mark.anyio
async def test_v0_app_event_routes_to_background_without_system1() -> None:
    core = _ImportSessions()
    router = V0Router(core)

    assert await router.route(helpers.event("s1", "notes.page_saved")) == "background"
    assert core.asked == ["s1"]


@pytest.mark.anyio
async def test_v0_app_event_is_record_only_while_the_space_has_an_open_import() -> None:
    core = _ImportSessions({"s1"})
    router = V0Router(core)

    assert await router.route(helpers.event("s1", "notes.page_saved")) is None
    assert await router.route(helpers.event("s2", "notes.page_saved")) == "background"
    assert core.asked == ["s1", "s2"]
