"""Tests for ``ppma.runtime.ingress.router``: the lane rules and import-session holding."""

from typing import Any

import pytest

from ppma.runtime.ingress.router import Router
from tests.runtime import helpers

IMPORT_TYPES = ["import.started", "import.item", "import.finished"]


class _ImportSessions:
    """A stub core: the open session per space (``imp-<space>`` for each space given), and a
    record of what was asked."""

    def __init__(self, open_spaces: set[str] | None = None) -> None:
        self.open: dict[str, str] = {space: f"imp-{space}" for space in open_spaces or set()}
        self.asked: list[str] = []

    def import_open(self, space: str) -> bool:
        return space in self.open

    def open_import_id(self, space: str) -> str | None:
        self.asked.append(space)
        return self.open.get(space)


# ---------------------------------------------------------------- Router


@pytest.mark.parametrize("type_", ["user.request", "user.correction"])
@pytest.mark.anyio
async def test_user_event_routes_to_interactive_without_asking_the_core(type_: str) -> None:
    core = _ImportSessions({"s1"})
    router = Router(core)

    assert await router.route(helpers.event("s1", type_, payload={"text": "x"})) == "interactive"
    assert core.asked == []


@pytest.mark.parametrize(
    "type_", ["command.outcome", *(t for t in IMPORT_TYPES if t != "import.item")]
)
@pytest.mark.anyio
async def test_standard_types_route_to_background_even_during_an_import(type_: str) -> None:
    core = _ImportSessions({"s1"})
    router = Router(core)

    assert await router.route(helpers.event("s1", type_, payload={})) == "background"
    if type_ != "import.finished":
        assert core.asked == []  # only a finish is matched against the Core's open session


@pytest.mark.parametrize(
    ("status", "path", "expected"),
    [
        ("executed", "asked", "interactive"),
        ("dismissed", "asked", "interactive"),
        ("executed", "auto", "background"),
        ("expired", "asked", "background"),
        ("failed", "asked", "background"),
    ],
)
@pytest.mark.anyio
async def test_inbox_human_outcomes_do_not_wait_in_background_lane(
    status: str, path: str, expected: str
) -> None:
    core = _ImportSessions({"s1"})
    router = Router(core)
    outcome = helpers.event(
        "s1", "command.outcome", app="inbox", payload={"status": status, "path": path}
    )

    assert await router.route(outcome) == expected
    assert core.asked == []


@pytest.mark.anyio
async def test_other_apps_asked_outcomes_still_follow_background_lane() -> None:
    router = Router(_ImportSessions())
    outcome = helpers.event(
        "s1", "command.outcome", app="calendar",
        payload={"status": "executed", "path": "asked"},
    )

    assert await router.route(outcome) == "background"


@pytest.mark.anyio
async def test_an_import_item_is_held_by_an_open_session_like_an_app_event() -> None:
    """#354: a file posted as ``import.item`` is a member of its session, read by batch intake."""
    router = Router(_ImportSessions({"s1"}))
    assert await router.route(helpers.event("s1", "import.item", payload={"text": "a.pdf"})) is None
    outside = Router(_ImportSessions())
    assert await outside.route(helpers.event("s2", "import.item", payload={})) == "background"


@pytest.mark.anyio
async def test_app_event_routes_to_background_without_system1() -> None:
    core = _ImportSessions()
    router = Router(core)

    assert await router.route(helpers.event("s1", "notes.page_saved")) == "background"
    assert core.asked == ["s1"]


@pytest.mark.anyio
async def test_app_event_is_record_only_while_the_space_has_an_open_import() -> None:
    core = _ImportSessions({"s1"})
    router = Router(core)

    assert await router.route(helpers.event("s1", "notes.page_saved")) is None
    assert await router.route(helpers.event("s2", "notes.page_saved")) == "background"
    assert core.asked == ["s1", "s2"]


def _import(space: str, type_: str, import_id: str) -> Any:
    return helpers.event(space, type_, payload={"import_id": import_id})


@pytest.mark.anyio
async def test_router_follows_the_session_markers_of_a_batch() -> None:
    """The doorbell routes a whole batch before recording it: members between a ``started`` and
    its ``finished`` are held, members after the ``finished`` are not, whatever the Core's (not
    yet updated) flag says."""
    core = _ImportSessions()
    router = Router(core)
    assert await router.route(_import("s1", "import.started", "imp-1")) == "background"
    assert await router.route(helpers.event("s1", "notes.page_saved")) is None
    assert await router.route(helpers.event("s1", "notes.page_saved")) is None
    assert await router.route(_import("s1", "import.finished", "imp-1")) == "background"
    assert await router.route(helpers.event("s1", "notes.page_saved")) == "background"
    # the Core records the start: the router's own marker is forgotten, the Core's state rules
    core.open["s1"] = "imp-1"
    assert await router.route(helpers.event("s1", "notes.page_saved")) is None
    core.open.pop("s1")
    assert await router.route(helpers.event("s1", "notes.page_saved")) == "background"


@pytest.mark.anyio
async def test_router_closes_only_the_matching_session_within_a_batch() -> None:
    core = _ImportSessions({"s1"})  # imp-s1 is open and recorded
    router = Router(core)
    # a finish for another id changes nothing
    assert await router.route(_import("s1", "import.finished", "imp-other")) == "background"
    assert await router.route(helpers.event("s1", "notes.page_saved")) is None
    # the matching finish, still unrecorded: members after it are ordinary events
    assert await router.route(_import("s1", "import.finished", "imp-s1")) == "background"
    assert await router.route(helpers.event("s1", "notes.page_saved")) == "background"
    # recorded: the Core agrees and the router's marker is forgotten
    core.open.pop("s1")
    assert await router.route(helpers.event("s1", "notes.page_saved")) == "background"
    # a new session in the same batch holds again
    assert await router.route(_import("s1", "import.started", "imp-2")) == "background"
    assert await router.route(helpers.event("s1", "notes.page_saved")) is None
