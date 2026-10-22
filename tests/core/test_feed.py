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


def test_a_question_carries_its_expiry_for_the_window_to_close_at() -> None:
    """#1043: the desktop question window closes at ``expires_at`` without reading the feed, so
    the item carries it; a malformed one reads as none and the window falls back to idling."""
    when = (NOW + timedelta(hours=2)).isoformat()
    commands: list[tuple[Mapping[str, Any], datetime]] = [
        (_command("q", UI_ASK, NOW, expires_at=when), NOW),
        (_command("none", UI_ASK, NOW), NOW),
        (_command("bad", UI_ASK, NOW, expires_at="not a time"), NOW),
    ]
    items = feed.feed_items(commands, {}, {}, NOW)
    assert [item["expires_at"] for item in items] == [None, None, when]  # bad, none, then q


def test_every_notice_to_the_user_shows_once_issued_whatever_its_app() -> None:
    """#738 (owner): anything PPMA tells the user shows in the feed, whichever app it went to,
    and whatever that app answered: a ``ui.notify`` to ``code`` reached only a desktop banner.
    The importer has no user, so nothing to it is the user's. Each item names its app."""
    commands: list[tuple[Mapping[str, Any], datetime]] = [
        (_command("now", UI_NOTIFY, NOW), NOW),
        (_command("refused", UI_NOTIFY, NOW), NOW),
        (_command("code", UI_NOTIFY, NOW, target="code"), NOW),
        (_command("suite", UI_NOTIFY, NOW, target="megaentrance"), NOW),
        (_command("files", UI_NOTIFY, NOW, target=records.IMPORTER_APP), NOW),
    ]
    labels = {"refused": {"status": "rejected"}, "code": {"status": "executed"}}
    items = feed.feed_items(commands, labels, {}, NOW)
    assert [(item["id"], item["status"], item["app"]) for item in items] == [
        ("code", "delivered", "code"),
        ("now", "delivered", records.INBOX_APP),
        ("refused", "delivered", records.INBOX_APP),
        ("suite", "delivered", "megaentrance"),
    ]


def test_only_a_question_to_the_inbox_is_listed() -> None:
    """The feed answers a question as ``inbox``; one that went to another app before #738 has an
    answer only that app can give, so the feed cannot offer it."""
    commands: list[tuple[Mapping[str, Any], datetime]] = [
        (_command("mine", UI_ASK, NOW), NOW),
        (_command("theirs", UI_ASK, NOW, target="code"), NOW),
    ]
    assert [item["id"] for item in feed.feed_items(commands, {}, {}, NOW)] == ["mine"]
