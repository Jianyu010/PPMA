"""``core.facade.commits``: the deadline filter commands pass before commit (ADR-0011)."""

from datetime import UTC, datetime, timedelta

from ppma.core.decisions import CommandDraft
from ppma.core.facade.commits import expired

NOW = datetime(2026, 10, 16, 12, 0, tzinfo=UTC)


def _draft(expires_at: datetime | None) -> CommandDraft:
    return CommandDraft(
        target="notes",
        type="ui.notify",
        args={"title": "t", "body": "b"},
        confidence=0.9,
        calibrated=False,
        rationale="r",
        expires_at=expires_at,
    )


def test_expired_names_only_the_commands_past_their_deadline() -> None:
    reasons = expired(
        [
            _draft(NOW - timedelta(seconds=1)),
            _draft(NOW + timedelta(hours=1)),
            _draft(None),
            _draft(NOW),
        ],
        NOW,
    )
    assert reasons[1] is None
    assert reasons[2] is None
    assert reasons[0] is not None
    assert "ui.notify for notes expired at" in reasons[0]
    assert reasons[3] is not None, "a deadline equal to now is already past (an app cannot see it)"
    assert NOW.isoformat() in reasons[3]


def test_a_decision_always_records_its_cost_even_when_nothing_was_asked() -> None:
    """#2310: no commit path may land a decision whose basis hides what it cost. A caller
    that spent nothing gets an explicit zero-cost ref; one that recorded its cost keeps it."""
    from ppma.core.decisions import BasisRef
    from ppma.core.facade.commits import decision

    free = decision("d1", rationale="r", basis=(BasisRef("owner", "flow:owner"),))
    assert [ref.kind for ref in free.basis] == ["owner", "cost"]
    assert free.basis[-1].ref == "calls=0 in=0 out=0"

    paid = decision(
        "d2",
        rationale="r",
        basis=(BasisRef("event", "e1"), BasisRef("cost", "calls=1 in=2 out=3")),
    )
    assert [ref.kind for ref in paid.basis].count("cost") == 1, "a recorded cost is not duplicated"

    empty = decision("d3", rationale="r", basis=())
    assert [ref.kind for ref in empty.basis] == ["trigger", "cost"]
