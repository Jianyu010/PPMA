"""``core.commander.receipts``: one effect, one event, one receipt (#405 §3).

An open-work record would stop a second identical command while it is open, but the early wake's
work is settled long before the wake that follows the ingestion — so the receipt is what survives
the record it was issued with, and it is what withholds the duplicate.
"""

from dataclasses import replace
from datetime import UTC, datetime

from ppma.core.commander import receipts
from ppma.core.decisions import CommandDraft

NOW = datetime(2026, 10, 18, 9, 0, tzinfo=UTC)
EVENT = "01K7Q0GRYV4F8E6PXZB6H0X9M1"
EVENT2 = "01K7Q0GRYV4F8E6PXZB6H0X9M2"


def _draft(*, body: str = "b", confidence: float = 0.9, type_: str = "ui.notify") -> CommandDraft:
    return CommandDraft(
        target="notes",
        type=type_,
        args={"title": "t", "body": body, "severity": "info"},
        confidence=confidence,
        calibrated=False,
        rationale="acknowledge",
    )


def _receipts(
    *drafts: CommandDraft, event_ids: tuple[str, ...] = (EVENT,)
) -> dict[str, receipts.Receipt]:
    """What a committed wake would leave behind for ``drafts``, as the reader sees it."""
    deltas = receipts.deltas(
        drafts,
        [f"c{index}" for index in range(len(drafts))],
        event_ids,
        decision_id="d1",
        at=NOW,
    )
    found = [receipts.parse(delta.value) for delta in deltas]
    return receipts.seen([receipt for receipt in found if receipt is not None])


def test_the_digest_is_the_effect_not_the_spelling_of_its_arguments() -> None:
    assert receipts.digest("notes", "ui.notify", {"a": 1, "b": 2}) == receipts.digest(
        "notes", "ui.notify", {"b": 2, "a": 1}
    )
    assert receipts.digest("notes", "ui.notify", {"a": 1}) != receipts.digest(
        "notes", "ui.notify", {"a": 2}
    )
    assert receipts.digest("notes", "ui.notify", {}) != receipts.digest("diet", "ui.notify", {})


def test_a_receipt_key_names_its_event_and_its_effect() -> None:
    draft = _draft()
    deltas = receipts.deltas([draft], ["c0"], [EVENT], decision_id="d1", at=NOW)
    assert [delta.key for delta in deltas] == [
        receipts.receipt_key(EVENT, receipts.digest("notes", "ui.notify", dict(draft.args)))
    ]
    stored = receipts.parse(deltas[0].value)
    assert stored is not None
    assert (stored.event_id, stored.target, stored.type, stored.command_id) == (
        EVENT,
        "notes",
        "ui.notify",
        "c0",
    )
    assert stored.decision_id == "d1"
    assert stored.at == NOW


def test_one_effect_of_two_events_gets_a_receipt_under_each() -> None:
    args = {"title": "t", "body": "b", "severity": "info"}
    deltas = receipts.deltas([_draft()], ["c0"], [EVENT, EVENT2], decision_id="d1", at=NOW)
    digest = receipts.digest("notes", "ui.notify", args)
    assert sorted(delta.key for delta in deltas) == sorted(
        receipts.receipt_key(event_id, digest) for event_id in (EVENT, EVENT2)
    )
    assert len(deltas) == 2, "one record per (event, effect): the same effect, two reasons"


def test_the_same_wake_rebuilds_the_same_receipts() -> None:
    first = receipts.deltas([_draft()], ["c0"], [EVENT], decision_id="d1", at=NOW)
    again = receipts.deltas([_draft()], ["c0"], [EVENT], decision_id="d1", at=NOW)
    assert first == again, "a re-applied commit must write the same keys"


def test_a_second_wording_of_the_same_effect_is_still_a_duplicate() -> None:
    already = _receipts(_draft())
    # Another confidence and another reason, the same target/type/args: one effect, one notice.
    reworded = replace(_draft(confidence=0.2), rationale="another reason")
    kept, reasons = receipts.withheld([reworded], already)
    assert kept == ()
    assert len(reasons) == 1
    assert f"already issued for event {EVENT}" in reasons[0]
    assert "command c0" in reasons[0]


def test_a_repeated_draft_is_dropped_only_when_the_wake_is_fast() -> None:
    """#405 F4: the within-decision dedup is the early wake's alone. Every other wake keeps the
    behaviour receipts did not change — an exact repeat is issued, as it was before them — so the
    default path stays byte-for-byte what it was."""
    draft = _draft()
    kept, reasons = receipts.withheld([draft, draft], {})
    assert len(kept) == 2, "a normal wake still issues an exact duplicate"
    assert reasons == ()
    fast_kept, fast_reasons = receipts.withheld([draft, draft], {}, fast=True)
    assert len(fast_kept) == 1
    assert len(fast_reasons) == 1
    assert "repeated in the same decision" in fast_reasons[0]


def test_a_different_effect_of_the_same_event_is_not_a_duplicate() -> None:
    already = _receipts(_draft())
    kept, reasons = receipts.withheld([_draft(body="something else")], already)
    assert [draft.args["body"] for draft in kept] == ["something else"]
    assert reasons == ()


def test_the_lookup_is_by_effect_alone_so_the_reader_scopes_by_event() -> None:
    """One digest is the whole lookup: ``withheld`` cannot tell which event wrote a receipt.

    So the mapping it is handed must already be the waking events' — ``facade/wake.py`` reads
    ``receipts/<event_id>/`` per event on the wake records, which the facade test covers. A receipt
    of an unrelated event slipped in here would withhold, which is why nothing else builds it.
    """
    already = _receipts(_draft(), event_ids=(EVENT2,))
    kept, _reasons = receipts.withheld([_draft()], already)
    assert kept == ()


def test_a_record_that_does_not_parse_reads_as_no_receipt() -> None:
    assert receipts.parse({"event_id": EVENT}) is None
    assert receipts.parse("not a record") is None
