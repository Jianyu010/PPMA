"""Tests for ``ppma.runtime.router`` — System-1 triage of an event into a lane."""

import pytest

from ppma.adapters.models.fake import FakeDecider
from ppma.runtime.router import Router
from tests.runtime import helpers


@pytest.mark.anyio
async def test_standard_type_routes_to_background() -> None:
    router = Router(FakeDecider())

    assert (
        await router.route(helpers.event("s1", "user.correction", payload={"text": "x"}))
        == "background"
    )


@pytest.mark.anyio
async def test_app_specific_type_triages_to_none_by_default() -> None:
    router = Router(FakeDecider())

    assert await router.route(helpers.event("s1", "notes.page_saved")) is None


@pytest.mark.anyio
async def test_attended_app_specific_type_routes_to_background() -> None:
    router = Router(FakeDecider(rules={"runtime.triage": "attend"}))

    assert await router.route(helpers.event("s1", "notes.page_saved")) == "background"
