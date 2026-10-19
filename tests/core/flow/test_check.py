"""The egress check and the flow records (ADR-0033 decisions 4, 5)."""

from datetime import UTC, datetime

from ppma.core.decisions import Delta
from ppma.core.flow import check, state
from ppma.storage.ports.read import CommitProvenance, StateRecord

T0 = datetime(2026, 10, 17, tzinfo=UTC)
_PROV = CommitProvenance(actor="test", trigger="t", decision_id=None, basis=(), at=T0)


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
