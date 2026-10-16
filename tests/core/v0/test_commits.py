"""``core.v0.commits``: the deadline filter a decision's commands pass before commit (ADR-0011)."""

from datetime import UTC, datetime, timedelta

from ppma.core.decisions import CommandDraft
from ppma.core.v0.commits import expired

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
