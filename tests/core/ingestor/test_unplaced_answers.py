"""A model's "no" written into ``unplaced`` names no presupposition (#1278)."""

from types import SimpleNamespace

import pytest

from ppma.core.ingestor.answers import BurstJurisdictionAnswer, JurisdictionAnswer, presupposes
from ppma.core.ingestor.runner import Runner
from ppma_contracts.envelope import Message


@pytest.mark.parametrize(
    "text",
    [
        "",
        "  ",
        "nothing",
        "Nothing.",
        "none",
        "N/A",
        "n/a — a connector status change",
        "nothing — the user opened the PR himself",
        "nothing beyond the already-recorded gcal degraded status",
        "none — a connector status change presupposes no earlier PPMA action",
        "not applicable",
        # #1282 F1: placeholders and filler sentences
        "-",
        "—",
        "...",
        "N.A.",
        "There is nothing unplaced",
        "I found nothing.",
        "no",
        "No unplaced items",
        # #1305 review: filler by vocabulary, every negation with its reason, symbol placeholders
        "None detected.",
        "None was found",
        "None observed",
        "There's nothing unplaced.",
        "nothing was found",
        "null — the user did it",
        "nil: nothing to place",
        "NA — nothing to place",
        "_",
        "__",
        "''",
        # #1305 review F5: more filler after a "no"
        "no record needed",
        "Nothing changed",
        "No change",
        "None of the above",
        "No pending items",
        "No issues found",
        # #1313 F6: a reason after a comma, colon or bracket that names no PPMA action
        "none, the user opened the PR himself",
        "no (a status change)",
        "nothing; the user's own push",
        # #1322 review F1: a tail that says PPMA did nothing is still a reason
        "none: a connector status change presupposes no earlier PPMA action",
        "nil: nothing to place, PPMA has no record",
        "no, PPMA didn't send anything",
        # #1313 F7: "other" still points at what is on record
        "nothing other than the recorded status",
        # #1313 F8: more leads before a "no"
        "It's nothing",
        "It is nothing.",
        "That's none",
        "This is not applicable",
        "I see nothing",
        "It's nothing — the user's own push",
    ],
)
def test_a_nothing_names_no_presupposition(text: str) -> None:
    assert not presupposes(text)


@pytest.mark.parametrize(
    "text",
    [
        "an invitation sent on the user's behalf",
        "a question PPMA asked about Saturday",
        "notes PPMA shared with Alex",
        "nonexistent booking PPMA confirmed",
        # #1282 F2: a finding phrased negatively still names what PPMA did not do
        "no invitation from PPMA was sent, yet Alex accepted one",
        "none of the messages PPMA sent reached Alex",
        "no record of a booking PPMA made",
        # #1305 review F1: a "nothing" that names what PPMA did is a finding too
        "nothing PPMA sent reached Alex",
        "nothing in PPMA's record explains why Alex accepted",
        "nothing was sent to Alex yet he replied",
        # #1313 F6: the tail after a comma, colon or bracket is read
        "no, Alex never received the invitation PPMA sent",
        "none: the booking PPMA confirmed is not on record",
        # #1313 F7: "none other than" names someone
        "none other than Alex accepted PPMA's invitation",
    ],
)
def test_a_real_presupposition_is_kept(text: str) -> None:
    assert presupposes(text)


def test_both_answers_drop_the_nothings() -> None:
    single = JurisdictionAnswer.model_validate({"unplaced": ["none", "an invitation PPMA sent"]})
    assert single.unplaced == ["an invitation PPMA sent"]
    burst = BurstJurisdictionAnswer.model_validate(
        {
            "unplaced": [
                {"event_id": "e1", "what": "nothing — the user's own push"},
                {"event_id": "e2", "what": "a reply PPMA sent"},
            ]
        }
    )
    assert [item.event_id for item in burst.unplaced] == ["e2"]


class _State:
    """A ``StateReader`` stand-in holding one manifest record value."""

    def __init__(self, value: object) -> None:
        self.value = value

    async def get(self, space: str, key: str) -> object:
        return SimpleNamespace(value=self.value)


@pytest.mark.anyio
@pytest.mark.parametrize("value", ["not a manifest", ["a", "list"], 42, {"app": 1}])
async def test_a_manifest_that_does_not_parse_may_respond(value: object) -> None:
    """#1282 F3: a stored manifest that is not one fails open instead of aborting the replay."""
    runner = SimpleNamespace(state=_State(value))
    message = Message.model_validate(
        {
            "id": "01M5KPY7MZATAD12G0000007B3",
            "kind": "event",
            "type": "code.pr_updated",
            "space": "me",
            "source": {"app": "code", "app_version": "0.1.0"},
            "occurred_at": "2026-10-23T06:24:37Z",
            "payload": {},
        }
    )
    assert await Runner.may_respond(runner, message)  # type: ignore[arg-type]  # a stand-in
