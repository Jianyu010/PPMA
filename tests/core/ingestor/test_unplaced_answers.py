"""A model's "no" written into ``unplaced`` names no presupposition (#1278)."""

import pytest

from ppma.core.ingestor.answers import BurstJurisdictionAnswer, JurisdictionAnswer, presupposes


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
        "no record needed",
        "not applicable",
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
