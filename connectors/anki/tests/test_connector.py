"""Review outcomes become bounded, exactly-once, explainable facts (#1002)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from ppma_bridge.sync import write_value

from ppma_anki import connector as connector_module
from ppma_anki.client import AnkiRefused, AnkiUnavailable
from ppma_anki.connector import summary

from .conftest import Harness, harness, outbox, revlog_id, sync
from .fake_anki import FakeAnki


def _reviews(h: Harness) -> list[dict[str, Any]]:
    """Only the review facts, in the order the connector queued them."""
    return [message for message in outbox(h.runtime) if message["type"] == "anki.review_recorded"]


def test_each_review_is_reported_once_and_a_restart_repeats_nothing(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Spanish",))
    _, card = fake.note("Spanish", tags=["verbs"])
    fake.review("Spanish", card, review_id=revlog_id(0.1), ease=1, review_type=1)
    fake.review("Spanish", card, review_id=revlog_id(0.05), ease=3, review_type=1)
    with harness(tmp_path, ["Spanish"], fake=fake) as h:
        assert sync(h.connector) == 2
        reviews = _reviews(h)
        assert [message["payload"]["topic"] for message in reviews] == ["verbs", "verbs"]
        assert [message["payload"]["topic_source"] for message in reviews] == ["tag", "tag"]
        assert [message["payload"]["lapsed"] for message in reviews] == [True, False]
        assert reviews[0]["payload"]["card_id"] == card
        # A review keeps its own occurrence time; it is not the poll time.
        assert reviews[0]["occurred_at"] < reviews[1]["occurred_at"]
    with harness(tmp_path, ["Spanish"], fake=fake) as restarted:
        assert sync(restarted.connector) == 0
        assert len(_reviews(restarted)) == 2


def test_an_unordered_page_with_repeated_rows_is_reported_in_review_order(
    tmp_path: Path,
) -> None:
    fake = FakeAnki(decks=("Spanish",))
    _, card = fake.note("Spanish", tags=["verbs"])
    first, second = revlog_id(0.2), revlog_id(0.1)
    fake.review("Spanish", card, review_id=second, ease=3)
    fake.review("Spanish", card, review_id=first, ease=2)
    fake.review("Spanish", card, review_id=first, ease=2)
    fake.review("Spanish", card, review_id=second, ease=3)
    with harness(tmp_path, ["Spanish"], fake=fake) as h:
        assert sync(h.connector) == 2
        assert [message["payload"]["ease"] for message in _reviews(h)] == [2, 3]


def test_a_missing_deck_is_reported_rather_than_read_as_no_reviews(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Default",))
    with harness(tmp_path, ["Default", "Gone"], fake=fake) as h:
        assert sync(h.connector) == 0
        assert h.connector.missing_decks == ["Gone"]
        assert h.connector.connected is True
        assert not [message for message in outbox(h.runtime) if "unavailable" in message["type"]]


def test_an_outage_is_announced_once_and_its_end_is_announced(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Default",))
    fake.down = True
    with harness(tmp_path, ["Default"], fake=fake) as h:
        with pytest.raises(AnkiUnavailable):
            sync(h.connector)
        with pytest.raises(AnkiUnavailable):
            sync(h.connector)
        outages = [m for m in outbox(h.runtime) if m["type"] == "anki.reviews_unavailable"]
        assert len(outages) == 1
        assert outages[0]["payload"]["reason"] == "not_running"
        assert h.connector.connected is False
        assert h.connector.last_error_reason == "not_running"
        fake.down = False
        assert sync(h.connector) == 0
        recovered = [m for m in outbox(h.runtime) if m["type"] == "anki.reviews_available"]
        assert len(recovered) == 1
        assert recovered[0]["payload"]["decks"] == ["Default"]
        assert h.connector.connected is True
        assert h.connector.last_error is None


def test_a_first_successful_read_is_not_announced_as_a_recovery(tmp_path: Path) -> None:
    with harness(tmp_path, ["Default"]) as h:
        assert sync(h.connector) == 0
        assert not [m for m in outbox(h.runtime) if m["type"] == "anki.reviews_available"]


def test_an_unsupported_api_version_says_so(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Default",), version=5)
    with harness(tmp_path, ["Default"], fake=fake) as h:
        with pytest.raises(AnkiUnavailable):
            sync(h.connector)
        assert h.connector.last_error_reason == "api_unsupported"
        assert "API version" in str(h.connector.last_error)


def test_a_refused_action_is_reported_as_refused(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Default",))
    fake.refusals = {"cardReviews": "the collection is busy"}
    with harness(tmp_path, ["Default"], fake=fake) as h:
        with pytest.raises(AnkiRefused):
            sync(h.connector)
        assert h.connector.last_error_reason == "refused"
        outage = next(m for m in outbox(h.runtime) if m["type"] == "anki.reviews_unavailable")
        assert outage["payload"]["reason"] == "refused"


def test_a_repeated_lapse_reports_one_weak_topic_per_new_count(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Spanish",))
    _, card = fake.note("Spanish", tags=["verbs"])
    with harness(tmp_path, ["Spanish"], fake=fake) as h:
        fake.review("Spanish", card, review_id=revlog_id(0.3), ease=1, review_type=1)
        assert sync(h.connector) == 1
        assert not [m for m in outbox(h.runtime) if m["type"] == "anki.weak_topic"]

        fake.review("Spanish", card, review_id=revlog_id(0.2), ease=1, review_type=1)
        assert sync(h.connector) == 1
        weak = [m for m in outbox(h.runtime) if m["type"] == "anki.weak_topic"]
        assert len(weak) == 1
        assert weak[0]["payload"]["lapses"] == 2
        assert weak[0]["payload"]["topic"] == "verbs"
        assert weak[0]["payload"]["card_ids"] == [card]
        assert weak[0]["payload"]["threshold"] == 2

        fake.review("Spanish", card, review_id=revlog_id(0.15), ease=1, review_type=1)
        assert sync(h.connector) == 1
        assert len([m for m in outbox(h.runtime) if m["type"] == "anki.weak_topic"]) == 2

        # A good answer changes nothing about the reported weakness.
        fake.review("Spanish", card, review_id=revlog_id(0.1), ease=3, review_type=1)
        assert sync(h.connector) == 1
        assert len([m for m in outbox(h.runtime) if m["type"] == "anki.weak_topic"]) == 2


def test_learning_steps_and_good_intervals_are_not_weakness(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Spanish",))
    _, card = fake.note("Spanish", tags=["verbs"])
    # A failed learning step (type 0) is not yet a lapse, and a longer interval is progress.
    fake.review("Spanish", card, review_id=revlog_id(0.3), ease=1, review_type=0)
    fake.review("Spanish", card, review_id=revlog_id(0.2), ease=1, review_type=0)
    fake.review("Spanish", card, review_id=revlog_id(0.1), ease=2, review_type=1, interval=30)
    with harness(tmp_path, ["Spanish"], fake=fake) as h:
        assert sync(h.connector) == 3
        assert [message["payload"]["lapsed"] for message in _reviews(h)] == [False, False, False]
        assert not [m for m in outbox(h.runtime) if m["type"] == "anki.weak_topic"]


def test_a_lapse_older_than_the_window_is_not_counted(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Spanish",))
    _, card = fake.note("Spanish", tags=["verbs"])
    fake.review("Spanish", card, review_id=revlog_id(40), ease=1, review_type=1)
    fake.review("Spanish", card, review_id=revlog_id(0.1), ease=1, review_type=1)
    with harness(tmp_path, ["Spanish"], fake=fake, window_days=14) as h:
        assert sync(h.connector) == 2
        assert not [m for m in outbox(h.runtime) if m["type"] == "anki.weak_topic"]


def test_reading_is_bounded_and_the_rest_follows_on_the_next_poll(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Spanish",))
    _, card = fake.note("Spanish", tags=["verbs"])
    for days in (0.3, 0.2, 0.1):
        fake.review("Spanish", card, review_id=revlog_id(days), ease=3)
    with harness(tmp_path, ["Spanish"], fake=fake, max_reviews=2) as h:
        assert sync(h.connector) == 2
        assert sync(h.connector) == 1
        assert sync(h.connector) == 0
        assert len(_reviews(h)) == 3


def test_a_paged_deck_keeps_its_own_place_when_another_deck_is_newer(tmp_path: Path) -> None:
    """A global cursor would jump past the paged deck's remaining rows and never read them."""
    fake = FakeAnki(decks=("Spanish", "French"))
    _, spanish = fake.note("Spanish", tags=["verbs"])
    _, french = fake.note("French", tags=["nouns"])
    # Spanish is paged: the first page takes its two oldest rows, the newest one stays unreported.
    oldest, middle, newest = revlog_id(0.5), revlog_id(0.4), revlog_id(0.3)
    fake.review("Spanish", spanish, review_id=newest, ease=3)
    fake.review("Spanish", spanish, review_id=middle, ease=3)
    fake.review("Spanish", spanish, review_id=oldest, ease=3)
    # French is reviewed after all of that, so a shared mark would sit above Spanish's leftover row.
    french_id = revlog_id(0.1)
    fake.review("French", french, review_id=french_id, ease=3)
    with harness(tmp_path, ["Spanish", "French"], fake=fake, max_reviews=2) as h:
        assert sync(h.connector) == 3
        assert h.connector.cursors == {"Spanish": middle, "French": french_id}
        assert sync(h.connector) == 1
        assert sync(h.connector) == 0
        assert len(_reviews(h)) == 4


def test_no_card_text_ever_leaves_the_collection(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Spanish",))
    _, card = fake.note("Spanish", fields={"Front": "SECRET-ANSWER-42"}, tags=["verbs"])
    fake.review("Spanish", card, review_id=revlog_id(0.2), ease=1)
    fake.review("Spanish", card, review_id=revlog_id(0.1), ease=1)
    with harness(tmp_path, ["Spanish"], fake=fake) as h:
        assert sync(h.connector) == 2
        from ppma_anki.connector import summary

        assert "SECRET-ANSWER-42" not in json.dumps(outbox(h.runtime))
        assert "SECRET-ANSWER-42" not in json.dumps(summary(h.connector))


def test_switching_ppma_install_reimports_the_history(tmp_path: Path) -> None:
    fake = FakeAnki(decks=("Spanish",))
    _, card = fake.note("Spanish", tags=["verbs"])
    fake.review("Spanish", card, review_id=revlog_id(0.1), ease=2)
    with harness(tmp_path, ["Spanish"], fake=fake) as h:
        assert h.runtime.prepare_install("http://127.0.0.1:8765") is False
        assert sync(h.connector) == 1
        assert h.runtime.prepare_install("http://127.0.0.1:8766") is True
        assert h.connector.cursor == 0
        assert sync(h.connector) == 1
        assert len(_reviews(h)) == 1


def test_the_outbox_and_the_cursor_commit_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeAnki(decks=("Spanish",))
    _, card = fake.note("Spanish", tags=["verbs"])
    fake.review("Spanish", card, review_id=revlog_id(0.1), ease=2)
    with harness(tmp_path, ["Spanish"], fake=fake) as h:
        original = h.runtime.queue_event

        def fail_queue(*args: object, **kwargs: object) -> None:
            raise RuntimeError("forced outbox failure")

        monkeypatch.setattr(h.runtime, "queue_event", fail_queue)
        with pytest.raises(RuntimeError, match="forced outbox failure"):
            sync(h.connector)
        with h.runtime.transaction() as conn:
            assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM anki_reviews").fetchone()[0] == 0
        assert h.connector.cursor == 0

        monkeypatch.setattr(h.runtime, "queue_event", original)
        assert sync(h.connector) == 1
        assert len(_reviews(h)) == 1


def test_a_rolled_back_commit_does_not_claim_the_collection_is_connected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`connected` and the cursors move only after the commit: a rollback must skip no row."""
    fake = FakeAnki(decks=("Spanish",))
    _, card = fake.note("Spanish", tags=["verbs"])
    review_id = revlog_id(0.1)
    fake.review("Spanish", card, review_id=review_id, ease=2)
    with harness(tmp_path, ["Spanish"], fake=fake) as h:

        def fail_the_last_write(conn: sqlite3.Connection, key: str, value: str) -> None:
            if key == connector_module.CONNECTED_KEY:
                raise RuntimeError("forced commit failure")
            write_value(conn, key, value)

        monkeypatch.setattr(connector_module, "write_value", fail_the_last_write)
        with pytest.raises(RuntimeError, match="forced commit failure"):
            sync(h.connector)
        assert h.connector.connected is None
        assert summary(h.connector)["connected"] is None
        assert h.connector.cursors == {}

        monkeypatch.setattr(connector_module, "write_value", write_value)
        assert sync(h.connector) == 1
        assert h.connector.connected is True
        assert h.connector.cursors == {"Spanish": review_id}
        assert len(_reviews(h)) == 1


def test_run_backs_off_after_repeated_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeAnki(decks=("Default",))
    fake.down = True
    delays: list[float] = []

    async def stop_after_three(delay: float) -> None:
        delays.append(delay)
        if len(delays) >= 3:
            raise asyncio.CancelledError

    with harness(tmp_path, ["Default"], fake=fake, poll_seconds=1.0) as h:
        monkeypatch.setattr("ppma_anki.connector.asyncio.sleep", stop_after_three)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(h.connector.run())
    assert delays == [2.0, 4.0, 8.0]
