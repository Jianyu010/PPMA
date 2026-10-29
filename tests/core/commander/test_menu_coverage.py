"""A menu line is a pointer, not the entry (handoff §6.1 A10-A12, #1767).

The surface menu shows every visible entry as an id, category, app and a short preview; only the
few entries a wake needs carry their whole text. When the ask can say what it actually put in front
of the model, a decision that leans on an entry it merely *listed* is acting on text it never saw:
no re-read, no guessing from the preview, and no second business ask. The existing premise,
unplaced and clearance rules keep their own, more specific reasons; this check only adds the one
they cannot see.
"""

from datetime import timedelta
from typing import Any

from ppma.core.asking import Cost
from ppma.core.commander.answers import CommandAnswer, CommanderAnswer
from ppma.core.commander.assemble import Settings, assemble
from ppma.core.commander.call import SpaceView
from ppma.core.commander.wakes import WokeBy
from ppma.core.flow.state import FlowState
from ppma.core.retrieval.types import ReadCoverage
from ppma.core.surface.entry import EventSource
from ppma_contracts.manifest import AppManifest, ToolDecl
from tests.core.commander.helpers import NOW, entry, ids

ADD = "calendar.add"
READ = "s1"
LISTED = "s2"


def view() -> SpaceView:
    """Two calendar-shaped entries: one the ask will read, one it will only list."""
    private = entry(READ, "Dentist on Thursday at 09:00").model_copy(
        update={
            "shaped_by": (
                EventSource(app="calendar", type="calendar.added", owner_label="general"),
            ),
        }
    )
    listed = entry(LISTED, "Dentist moved to Friday at 09:00").model_copy(
        update={
            "shaped_by": (
                EventSource(app="calendar", type="calendar.added", owner_label="general"),
            ),
        }
    )
    return SpaceView(
        space="space1",
        entries={e.entry_id: e for e in (private, listed)},
        external=(private, listed),
        open_work={},
        work={},
        plans={},
        usage={},
        guide="",
        plugin_refs=(),
        manifests={
            "calendar": AppManifest(
                app="calendar",
                version="1",
                display_name="Calendar",
                ui_commands=("ui.notify", "ui.ask", "ui.deliver_brief"),
                tools=(
                    ToolDecl(
                        name=ADD,
                        description="Add a block.",
                        input_schema={
                            "type": "object",
                            "properties": {
                                "title": {"type": "string", "x-ppma-carries": "title"},
                                "start": {"type": "string", "x-ppma-carries": "time"},
                            },
                        },
                        effect="create",
                        reversible=True,
                    ),
                ),
            )
        },
        flow=FlowState(clearances={("general", "calendar"): {"level": "full"}}),
    )


def coverage() -> ReadCoverage:
    """A read set that carried ``READ`` in full and only listed every other entry."""
    return ReadCoverage(
        space="space1",
        format_version="menu-v1",
        menu_versions={READ: 1, LISTED: 1},
        full_versions={READ: 1},
    )


def proposal(
    answer: CommanderAnswer,
    *,
    read_set: ReadCoverage | None = None,
) -> Any:
    return assemble(
        view(),
        WokeBy(kinds=("surface",), refs=(READ,)),
        answer,
        cost=Cost(),
        settings=Settings(
            now=NOW, ids=ids(), default_deadline=timedelta(hours=1), mission_seconds=60
        ),
        coverage=read_set,
    )


def command(*, about: Any = None, premises: Any = None) -> dict[str, Any]:
    body: dict[str, Any] = {"target": "calendar", "type": ADD, "args": {"title": "Run"}}
    if about is not None:
        body["about"] = list(about)
    if premises is not None:
        body["premises"] = list(premises)
    return body


def reasons(result: Any) -> list[str]:
    """Every reason the proposal gives for withholding something it had to drop."""
    return [ref.note or "" for ref in result.basis if ref.kind == "unmet"]


def test_an_effect_on_a_merely_listed_entry_is_withheld() -> None:
    """A10: ``about`` naming only a menu line is acting on a preview, so it is refused."""
    result = proposal(
        CommanderAnswer(commands=[CommandAnswer(**command(about=[LISTED]))]),
        read_set=coverage(),
    )

    assert not result.commands
    joined = " ".join(reasons(result))
    assert f"{LISTED!r} was listed in the surface menu" in joined
    assert "a preview is not the entry" in joined


def test_a_premise_on_a_merely_listed_entry_is_withheld() -> None:
    """A10: the same holds when the entry is declared as a premise rather than as ``about``."""
    result = proposal(
        CommanderAnswer(commands=[CommandAnswer(**command(premises=[LISTED]))]),
        read_set=coverage(),
    )

    assert not result.commands
    assert f"{LISTED!r} was listed in the surface menu" in " ".join(reasons(result))


def test_only_the_unread_entry_is_named() -> None:
    """A10: an entry the ask did read does not make the names list, so the reason stays precise."""
    result = proposal(
        CommanderAnswer(commands=[CommandAnswer(**command(about=[READ, LISTED]))]),
        read_set=coverage(),
    )

    assert not result.commands
    joined = " ".join(reasons(result))
    assert f"{LISTED!r}" in joined
    assert f"{READ!r}" not in joined


def test_a_dispatch_on_a_merely_listed_entry_is_withheld() -> None:
    """A10: dispatch is an effect too, and it is held in its own slot."""
    result = proposal(
        CommanderAnswer(
            dispatch={
                "target": "calendar",
                "type": ADD,
                "args": {"title": "Run"},
                "about": [LISTED],
                "goal": "Book it",
                "confidence": 0.8,
            }
        ),
        read_set=coverage(),
    )

    assert result.dispatch is None
    assert f"{LISTED!r} was listed in the surface menu" in " ".join(reasons(result))


def test_a_plan_effect_on_a_merely_listed_entry_is_withheld() -> None:
    """A10: a plan op's ``about`` is checked before the plan is installed."""
    result = proposal(
        CommanderAnswer.model_validate(
            {
                "plans": [
                    {
                        "op": "install",
                        "plan_id": "p1",
                        "about": [LISTED],
                        "steps": [
                            {
                                "step_id": "s1",
                                "kind": "effect",
                                "at": (NOW + timedelta(hours=1)).isoformat(),
                                "command": {
                                    "target": "calendar",
                                    "type": ADD,
                                    "args": {"title": "Run"},
                                },
                            }
                        ],
                    }
                ]
            }
        ),
        read_set=coverage(),
    )

    assert not result.plans
    assert f"{LISTED!r} was listed in the surface menu" in " ".join(reasons(result))


def test_an_entry_read_in_full_is_not_withheld() -> None:
    """A11: the check is about coverage, not about naming an entry — a read one still passes."""
    result = proposal(
        CommanderAnswer(commands=[CommandAnswer(**command(about=[READ]))]),
        read_set=coverage(),
    )

    assert len(result.commands) == 1
    assert "was listed in the surface menu" not in " ".join(reasons(result))


def test_no_declared_read_set_withholds_nothing() -> None:
    """A11: a whole or sliced surface declares no read set, and then the old rules alone apply."""
    result = proposal(
        CommanderAnswer(commands=[CommandAnswer(**command(about=[LISTED]))]),
        read_set=None,
    )

    assert len(result.commands) == 1


def test_a_command_naming_no_entry_keeps_its_existing_rules() -> None:
    """A11: with no ``about`` and no ``premises`` there is nothing for the coverage check to add."""
    result = proposal(
        CommanderAnswer(commands=[CommandAnswer(**command())]),
        read_set=coverage(),
    )

    assert len(result.commands) == 1
    assert not reasons(result)


def test_one_unread_effect_does_not_swallow_its_legal_neighbour() -> None:
    """A12: each command is judged on its own names, so the good one still becomes a draft."""
    result = proposal(
        CommanderAnswer(
            commands=[
                CommandAnswer(**command(about=[LISTED])),
                CommandAnswer(**command(about=[READ])),
            ]
        ),
        read_set=coverage(),
    )

    assert len(result.commands) == 1
    assert result.commands[0].about == (READ,)
    assert f"{LISTED!r} was listed in the surface menu" in " ".join(reasons(result))


def test_a_menu_line_counts_as_unread_even_at_a_later_version() -> None:
    """A9: a version in ``menu_versions`` alone is never a full read, whatever its number."""
    read_set = ReadCoverage(
        space="space1",
        format_version="menu-v1",
        menu_versions={READ: 1, LISTED: 7},
        full_versions={READ: 1},
    )
    result = proposal(
        CommanderAnswer(commands=[CommandAnswer(**command(about=[LISTED]))]),
        read_set=read_set,
    )

    assert not result.commands
    assert f"{LISTED!r} was listed in the surface menu" in " ".join(reasons(result))


def test_an_ask_about_a_merely_listed_entry_is_not_withheld() -> None:
    """A10 covers effects: talking to the user acts on no app, and asking is how the model hears
    the rest without a second read. Only an effect is refused for its unread premise."""
    result = proposal(
        CommanderAnswer(
            commands=[
                CommandAnswer(
                    target="calendar",
                    type="ui.ask",
                    args={"question": "Move Thursday's dentist?", "options": ["Yes", "No"]},
                    premises=[LISTED],
                )
            ]
        ),
        read_set=coverage(),
    )

    assert len(result.commands) == 1
    assert "was listed in the surface menu" not in " ".join(reasons(result))
