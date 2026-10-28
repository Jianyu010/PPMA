"""What became of a mission's effect: the record, the window, and the app's verdict (#774, #1809).

The app is the only one that can say whether a command's item exists, and it says so with an
event naming it. Apps disagree on the key they name it by (``id``, ``upstream_id``), so the join
is the value under an id-shaped key; and a verdict only counts inside the effect's window.
"""

from datetime import UTC, datetime, timedelta

from ppma.core.decisions import CommandDraft
from ppma.core.effects import (
    CONFIRMED,
    CONTRADICTED,
    EFFECT_WINDOW,
    UNCONFIRMED,
    Effect,
    answered,
    issued,
    record,
    verdict,
    verdict_at,
)

NOW = datetime(2026, 10, 28, 12, tzinfo=UTC)


def _draft(args: dict[str, object]) -> CommandDraft:
    return CommandDraft(
        target="notes",
        type="notes.add_block",
        args=args,
        confidence=0.8,
        calibrated=True,
        rationale="the mission reported a gap",
    )


def _effect(args: dict[str, object] | None = None) -> Effect:
    return issued(
        "c1",
        _draft({"text": "deadline?"} if args is None else args),
        proposed_by=("w1",),
        now=NOW,
    )


def test_an_issued_effect_names_the_ids_its_args_carry_and_its_window() -> None:
    effect = _effect(
        {
            "text": "a",
            "nested": {"id": "blk-1"},
            "many": [{"id": "blk-1"}, {"id": "blk-2"}],
            "n": 3,
            "label": "x",
        }
    )
    assert effect.command_id == "c1"
    assert effect.target == "notes"
    assert effect.proposed_by == ("w1",)
    # Only an id-shaped key names the item: the text is content, and it never confirms anything.
    assert effect.item_ids == ("blk-1", "blk-2")
    assert effect.issued_at == NOW
    assert effect.window_ends_at == NOW + EFFECT_WINDOW
    assert effect.verdict is None
    assert effect.evidence == ()
    issued_record = record(effect)
    assert issued_record.key == "surface/effects/c1"
    assert issued_record.value is not None
    assert issued_record.value["verdict"] is None


def test_the_outcomes_report_ids_join_the_effects_own() -> None:
    # A create names its id only in the app's receipt: gcal's ``upstream_id``, eventkit's ``id``.
    answered_effect = answered(_effect({"text": "a"}), {"upstream_id": "u-9", "revision": "3"})
    assert answered_effect.item_ids == ("u-9",)
    assert answered(answered_effect, None).item_ids == answered_effect.item_ids
    # The args it says it actually executed name the item too, when it rewrote them.
    assert answered(answered_effect, None, {"id": "u-10"}).item_ids == ("u-9", "u-10")
    # What the app accepted or rejected from the args is not the item it made.
    assert (
        answered(
            _effect({"text": "a"}), {"accepted": {"id": "x"}, "rejected": {"id": "y"}}
        ).item_ids
        == ()
    )


def test_an_app_event_naming_the_item_confirms_the_effect() -> None:
    effect = answered(_effect(), {"id": "blk-1"})
    got = verdict(
        effect,
        app="notes",
        item_id="blk-1",
        removal=False,
        event_id="e1",
        at=NOW + timedelta(hours=1),
    )
    assert got is not None
    assert got.verdict == CONFIRMED
    assert [(item.event_id, item.exists) for item in got.evidence] == [("e1", True)]
    # Another app, another item, and a moment past the window say nothing about it.
    assert (
        verdict(effect, app="mail", item_id="blk-1", removal=False, event_id="e2", at=NOW) is None
    )
    assert (
        verdict(effect, app="notes", item_id="blk-9", removal=False, event_id="e3", at=NOW) is None
    )
    assert (
        verdict(
            effect,
            app="notes",
            item_id="blk-1",
            removal=True,
            event_id="e4",
            at=NOW + EFFECT_WINDOW + timedelta(seconds=1),
        )
        is None
    )
    # The window is half-open on its own boundaries (#1821 F2, F6): an event that predates the
    # effect is evidence for nothing, and neither is one at the instant ``verdict_at`` calls the
    # window closed and unanswered.
    assert (
        verdict(
            effect,
            app="notes",
            item_id="blk-1",
            removal=False,
            event_id="e5",
            at=NOW - timedelta(seconds=1),
        )
        is None
    )
    assert (
        verdict(
            effect,
            app="notes",
            item_id="blk-1",
            removal=False,
            event_id="e6",
            at=NOW + EFFECT_WINDOW,
        )
        is None
    )


def test_a_removal_contradicts_and_keeps_the_earlier_confirmation() -> None:
    effect = answered(_effect(), {"id": "blk-1"})
    confirmed = verdict(effect, app="notes", item_id="blk-1", removal=False, event_id="e1", at=NOW)
    assert confirmed is not None
    gone = verdict(
        confirmed,
        app="notes",
        item_id="blk-1",
        removal=True,
        event_id="e2",
        at=NOW + timedelta(minutes=1),
    )
    assert gone is not None
    assert gone.verdict == CONTRADICTED
    assert [(item.event_id, item.exists) for item in gone.evidence] == [
        ("e1", True),
        ("e2", False),
    ]
    # The same event read again (a refused event retried) is not a second report.
    assert (
        verdict(
            gone,
            app="notes",
            item_id="blk-1",
            removal=True,
            event_id="e2",
            at=NOW + timedelta(minutes=1),
        )
        is None
    )


def test_an_effect_nobody_confirmed_says_unconfirmed_once_its_window_closes() -> None:
    effect = _effect({"text": "deadline?"})
    assert verdict_at(effect, NOW + EFFECT_WINDOW - timedelta(seconds=1)) is None
    assert verdict_at(effect, NOW + EFFECT_WINDOW) == UNCONFIRMED

    # A verdict, once the app gave one, stands past the window: it is history, not a deadline.
    confirmed = verdict(
        answered(effect, {"id": "blk-1"}),
        app="notes",
        item_id="blk-1",
        removal=False,
        event_id="e1",
        at=NOW,
    )
    assert confirmed is not None
    assert verdict_at(confirmed, NOW + EFFECT_WINDOW + timedelta(days=1)) == CONFIRMED
