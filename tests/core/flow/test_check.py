"""The egress check and the flow records (ADR-0033 decisions 4, 5)."""

from datetime import UTC, datetime

from ppma.core.decisions import BasisRef, Delta
from ppma.core.flow import check, state
from ppma.storage.ports.read import CommitProvenance, StateRecord
from ppma_contracts.manifest import AppManifest, EventTypeDecl, ToolDecl

T0 = datetime(2026, 10, 17, tzinfo=UTC)
_PROV = CommitProvenance(actor="test", trigger="t", decision_id=None, basis=(), at=T0)

ADD_BLOCK = "calendar.add_block"


def _calendar(*, required: tuple[str, ...] = ("start",)) -> AppManifest:
    """A calendar whose block says which arguments carry a title, a time and a value."""
    return AppManifest(
        app="calendar",
        version="1.0.0",
        display_name="Calendar",
        emits=(
            EventTypeDecl(type="calendar.block_added", description="A block.", payload_schema={}),
        ),
        tools=(
            ToolDecl(
                name=ADD_BLOCK,
                description="Add a block.",
                input_schema={
                    "type": "object",
                    "required": list(required),
                    "properties": {
                        "title": {"type": "string", "x-ppma-carries": "title"},
                        "start": {"type": "string", "x-ppma-carries": "time"},
                        "notes": {"type": "string", "x-ppma-carries": "value"},
                    },
                },
                effect="create",
                reversible=True,
            ),
        ),
    )


def _limited(*, label: str = "health") -> tuple[check.Hold, ...]:
    return (check.Hold(label=label, target="calendar", level="limited", apps=("diet",)),)


def _records(*deltas: Delta) -> list[StateRecord]:
    return [
        StateRecord(space="s", key=d.key, value=d.value, version=1, updated_at=T0, provenance=_PROV)
        for d in deltas
        if d.value is not None
    ]


def test_own_app_and_general_pass_everything_else_is_held() -> None:
    policy = state.FlowState()
    flow = {("calendar", "personal"), ("diet", "general"), ("diet", "health"), (None, "health")}
    (hold,) = check.holds("calendar", flow, policy)
    assert (hold.label, hold.level, hold.apps) == ("health", "ask", (None, "diet"))
    assert check.reason((hold,)) == (
        "withheld by flow policy (core rule 13): health from an unknown source, diet is not "
        "cleared for calendar: the owner has not decided (pending)"
    )
    assert check.pending((hold,), "calendar.add_block") == (
        ("health", "calendar", "calendar.add_block"),
    )


def test_full_clears_and_deny_holds_without_pending() -> None:
    policy = state.parse(
        _records(
            *state.clearance_deltas("health", "calendar", "full", at=T0),
            *state.clearance_deltas("health", "mail", "deny", at=T0),
        )
    )
    assert check.holds("calendar", {("diet", "health")}, policy) == ()
    (hold,) = check.holds("mail", {("diet", "health")}, policy)
    assert hold.level == "deny"
    assert check.pending((hold,), "mail.send") == ()
    assert "the owner denied it" in check.reason((hold,))


def test_ask_unpins_and_every_answer_clears_the_pending_record() -> None:
    pin, pending = state.clearance_deltas("health", "calendar", "ask", at=T0)
    assert (pin.key, pin.value) == ("flow/clearances/health/calendar", None)
    assert (pending.key, pending.value) == ("flow/pending/health/calendar", None)


def test_pending_records_count_and_keep_the_first_time() -> None:
    later = datetime(2026, 10, 18, tzinfo=UTC)
    first = state.pending_deltas(
        [("health", "calendar", "calendar.add_block")], state.FlowState(), at=T0
    )
    current = state.parse(_records(*first))
    (again,) = state.pending_deltas(
        [("health", "calendar", "calendar.move"), ("health", "calendar", "calendar.move")],
        current,
        at=later,
    )
    assert again.value == {
        "label": "health",
        "target": "calendar",
        "first_held_at": T0.isoformat(),
        "last_held_at": later.isoformat(),
        "held": 3,
        "example": "calendar.move",
    }


def test_owner_labels_are_read_back() -> None:
    policy = state.parse(_records(state.label_delta("diet.meal_logged", "health", at=T0)))
    assert policy.owner_labels() == {"diet.meal_logged": "health"}
    assert policy.level("health", "calendar") == "ask"


def test_only_a_ui_command_to_the_inbox_in_the_owners_space_goes_to_the_owner() -> None:
    """ADR-0033 Amendment 2, #609: the inbox follows only the owner's space; anywhere else
    nothing shows a ``ui.*`` to it, so rule 13 checks it like any command."""
    assert check.to_owner("inbox", "ui.ask", "me")
    assert not check.to_owner("inbox", "ui.ask", "work")
    assert not check.to_owner("inbox", "calendar.add_block", "me")
    assert not check.to_owner("calendar", "ui.notify", "me")


def test_a_limited_pair_lets_the_command_go_with_its_values_removed() -> None:
    """ADR-0033 decision 9: times and generic titles reach the app, values do not."""
    args = {"title": "Run", "start": "18:00", "notes": "weight up 2 kg"}
    reduced = check.reduce(_limited(), "calendar", ADD_BLOCK, args, {"calendar": _calendar()})

    assert reduced is not None
    assert reduced.args == {"title": "Run", "start": "18:00"}
    assert reduced.removed == ("notes",)
    assert check.reduced_refs(_limited(), reduced.removed) == (
        BasisRef("flow_reduced", "health/calendar", "removed notes"),
    )


def test_any_pair_still_undecided_or_denied_holds_the_command_whole() -> None:
    args = {"title": "Run", "notes": "weight up 2 kg"}
    mixed = (*_limited(), check.Hold("financial", "calendar", "ask", ("bank",)))
    denied = check.Hold("financial", "calendar", "deny", ("bank",))

    assert check.reduce(mixed, "calendar", ADD_BLOCK, args, {"calendar": _calendar()}) is None
    assert check.reduce((denied,), "calendar", ADD_BLOCK, args, {"calendar": _calendar()}) is None


def test_a_required_value_cannot_be_removed_so_the_command_is_held() -> None:
    """A reduced command would be invalid without the value: hold rather than send half of it."""
    args = {"title": "Run", "start": "18:00", "notes": "weight up 2 kg"}
    calendar = _calendar(required=("start", "notes"))

    assert check.reduce(_limited(), "calendar", ADD_BLOCK, args, {"calendar": calendar}) is None
    assert "the owner allows times and generic titles only" in check.reason(_limited())


def test_a_command_with_no_schema_to_read_is_held() -> None:
    """A standard ``ui.*`` has no per-argument hints, so nothing can be reduced safely."""
    args = {"title": "Heart", "body": "weight up 2 kg"}

    assert check.reduce(_limited(), "calendar", "ui.notify", args, {}) is None


def test_a_reduction_that_keeps_nothing_holds_the_command() -> None:
    """#446 F4: an empty tool call is not a reduction — it loses the user's action or applies a
    default (``add_block {}`` creates an empty block), so the command is held whole."""
    empty_schema = _calendar().model_copy(
        update={
            "tools": (
                ToolDecl(
                    name=ADD_BLOCK,
                    description="Add a block.",
                    input_schema={"type": "object"},
                    effect="create",
                    reversible=True,
                ),
            )
        }
    )
    args = {"title": "Run", "start": "18:00"}
    calendar = {"calendar": _calendar()}

    assert check.reduce(_limited(), "calendar", ADD_BLOCK, args, {"calendar": empty_schema}) is None
    # A schema that hints no kept argument is the same: nothing would be left.
    assert check.reduce(_limited(), "calendar", ADD_BLOCK, {"notes": "2 kg"}, calendar) is None
    # Only a command with no argument at all reduces to an empty one.
    reduced = check.reduce(_limited(), "calendar", ADD_BLOCK, {}, calendar)
    assert reduced is not None
    assert reduced.args == {}


def test_an_argument_that_must_be_dropped_cannot_be_kept_by_its_hint() -> None:
    """#446 F1: a retained title or time that copies surface content carries a value like any
    other, so the caller can force it out; a required one then holds the command."""
    args = {"title": "weight up 2 kg", "start": "18:00", "notes": "2 kg"}
    calendar = {"calendar": _calendar()}

    reduced = check.reduce(_limited(), "calendar", ADD_BLOCK, args, calendar, drop=("title",))
    assert reduced is not None
    assert reduced.args == {"start": "18:00"}
    assert reduced.removed == ("title", "notes")

    required = {"calendar": _calendar(required=("title",))}
    assert check.reduce(_limited(), "calendar", ADD_BLOCK, args, required, drop=("title",)) is None
    # Dropping every kept argument leaves nothing: hold, as above.
    one = {"title": "weight up 2 kg"}
    assert check.reduce(_limited(), "calendar", ADD_BLOCK, one, calendar, drop=("title",)) is None


def test_only_native_owner_local_publication_previews_are_owner_visible() -> None:
    for tool in ("inbox.list_deliverable_missions", "inbox.deliver_mission"):
        assert check.to_owner("inbox", tool, "me")
        assert not check.to_owner("inbox", tool, "other")
        assert not check.to_owner("other", tool, "me")
    assert not check.to_owner("inbox", "inbox.publish_unchecked", "me")
