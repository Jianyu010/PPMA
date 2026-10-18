"""The home feed's pure projection (``core.feed``, #599)."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from ppma.core import feed, records
from ppma_contracts.standard import UI_ASK, UI_NOTIFY

NOW = datetime(2026, 10, 18, 12, 0, tzinfo=UTC)


def _command(command_id: str, kind: str, at: datetime, **extra: Any) -> dict[str, Any]:
    args = {"question": "Which?"} if kind == UI_ASK else {"title": "T", "body": "B"}
    return {
        "command_id": command_id,
        "type": kind,
        "target": records.INBOX_APP,
        "args": args,
        "issued_at": at.isoformat(),
    } | extra


def test_an_open_question_stays_past_the_feed_limit() -> None:
    old = NOW - timedelta(days=1)
    commands: list[tuple[Mapping[str, Any], datetime]] = [(_command("q", UI_ASK, old), old)]
    labels: dict[str, dict[str, Any]] = {}
    for n in range(feed.FEED_LIMIT + 5):
        at = NOW - timedelta(minutes=n)
        commands.append((_command(f"n{n:04d}", UI_NOTIFY, at), at))
        labels[f"n{n:04d}"] = {"status": "executed"}
    items = feed.feed_items(commands, labels, {}, NOW)
    assert items[0]["id"] == "q"
    assert items[0]["status"] == "pending"
    assert len(items) == feed.FEED_LIMIT + 1


def test_a_malformed_expiry_does_not_break_the_feed() -> None:
    commands: list[tuple[Mapping[str, Any], datetime]] = [
        (_command("bad", UI_ASK, NOW, expires_at="not a time"), NOW),
        (_command("naive", UI_ASK, NOW, expires_at="2026-10-18T11:00:00"), NOW),
    ]
    items = feed.feed_items(commands, {}, {}, NOW)
    assert [item["status"] for item in items] == ["pending", "expired"]  # naive reads as UTC


def test_an_inbox_notice_shows_once_issued_unless_its_outcome_says_otherwise() -> None:
    """#688: the inbox is the feed and shows every notice it gets, so waiting for its outcome
    (recorded behind the space's ingest lock) only delays PPMA's reply. Another app's notice
    still needs its ``executed`` outcome: issued is not delivered there."""
    commands: list[tuple[Mapping[str, Any], datetime]] = [
        (_command("now", UI_NOTIFY, NOW), NOW),
        (_command("shown", UI_NOTIFY, NOW), NOW),
        (_command("refused", UI_NOTIFY, NOW), NOW),
        (_command("elsewhere", UI_NOTIFY, NOW, target="megaentrance"), NOW),
    ]
    labels = {"shown": {"status": "executed"}, "refused": {"status": "rejected"}}
    items = feed.feed_items(commands, labels, {}, NOW)
    assert [(item["id"], item["status"]) for item in items] == [
        ("now", "delivered"),
        ("shown", "delivered"),
    ]
