"""#877: ingest.intake remaps every *typed* record argument of a plugin verb."""

import pytest

from ppma.core import records as core_records
from ppma.core.decisions import Delta
from ppma.core.ingestor.intake import _remap
from ppma.core.plugins.records import PluginKind, PluginRecord
from ppma.core.surface.bindings import BindingError, bind_args
from ppma.core.surface.verb_types import ArgSpec, Effect, ExtractRecord, Verb, VerbApplication
from tests.core.ingestor.helpers import (
    DECISION,
    SPACE,
    build,
    entries_of,
    intake,
    record,
    tasks,
    user_request,
    write,
)


def _verb(*names: str, record_is_number: bool = False) -> Verb:
    """Plugin verb with caller-selected record-typed argument names."""
    args = tuple(
        ArgSpec(
            name=name,
            type="number" if record_is_number else "record",
            description=f"{name} index",
        )
        for name in names
    )
    return Verb(
        name="health.observe_item",
        namespace="health",
        description="Record an extracted item",
        args=args,
        effects=(
            Effect(
                primitive="create_entry",
                args={
                    "category": "fact",
                    "text": f"${names[-1]}.text" if not record_is_number else "A numeric value",
                    "confidence": 0.8,
                },
            ),
            Effect(
                primitive="add_evidence",
                args={"entry_id": "$new", "summary": "$application.reason|added"},
            ),
        ),
    )


def _records() -> list[ExtractRecord]:
    return [
        ExtractRecord(category="missing", text="filtered"),
        ExtractRecord(category="fact", text="first"),
        ExtractRecord(category="fact", text="second"),
    ]


def test_remaps_plugin_alternate_argument_without_changing_source() -> None:
    source = _records()
    verb = _verb("item")
    original = VerbApplication(verb=verb.name, args={"item": 2})
    mapped, notes = _remap([original], source, source[1:], {verb.name: verb})
    assert notes == []
    assert mapped[0].args == {"item": 1}
    assert bind_args(verb, mapped[0], source[1:])["item"].text == "second"
    assert original.args == {"item": 2}, "the model answer must remain untouched"


def test_removed_middle_record_does_not_retarget_a_survivor() -> None:
    source = [
        ExtractRecord(category="fact", text="first"),
        ExtractRecord(category="missing", text="filtered"),
        ExtractRecord(category="fact", text="second"),
    ]
    verb = _verb("item")
    target_kept = VerbApplication(verb=verb.name, args={"item": 2})
    target_removed = VerbApplication(verb=verb.name, args={"item": 1})
    kept = [source[0], source[2]]
    mapped, notes = _remap([target_kept, target_removed], source, kept, {verb.name: verb})
    assert [application.args for application in mapped] == [{"item": 1}]
    assert notes == ["dropped health.observe_item: its record was of an unknown category"]
    assert bind_args(verb, mapped[0], kept)["item"].text == "second"


def test_two_typed_record_arguments_are_remapped_together() -> None:
    source = _records()
    verb = _verb("from_item", "to_item")
    application = VerbApplication(
        verb=verb.name, args={"from_item": 1, "to_item": 2}
    )
    mapped, notes = _remap([application], source, source[1:], {verb.name: verb})
    assert notes == []
    assert mapped[0].args == {"from_item": 0, "to_item": 1}
    bound = bind_args(verb, mapped[0], source[1:])
    assert (bound["from_item"].text, bound["to_item"].text) == ("first", "second")


def test_removed_any_of_two_record_arguments_drops_entire_application() -> None:
    source = _records()
    verb = _verb("from_item", "to_item")
    application = VerbApplication(verb=verb.name, args={"from_item": 0, "to_item": 2})
    mapped, notes = _remap([application], source, source[1:], {verb.name: verb})
    assert mapped == []
    assert notes == ["dropped health.observe_item: its record was of an unknown category"]


def test_non_record_field_named_record_is_not_remapped() -> None:
    source = _records()
    verb = _verb("record", record_is_number=True)
    application = VerbApplication(verb=verb.name, args={"record": 2})
    mapped, notes = _remap([application], source, source[1:], {verb.name: verb})
    assert notes == []
    assert mapped[0].args == {"record": 2}
    assert bind_args(verb, mapped[0], source[1:])["record"] == 2.0


def test_unknown_or_invalid_record_arguments_preserve_normal_validation() -> None:
    source = _records()
    verb = _verb("item")
    unknown = VerbApplication(verb="unknown", args={"record": 2})
    invalid = VerbApplication(verb=verb.name, args={"item": True})
    out_of_range = VerbApplication(verb=verb.name, args={"item": 99})
    mapped, notes = _remap(
        [unknown, invalid, out_of_range], source, source[1:], {verb.name: verb}
    )
    assert notes == []
    assert mapped == [unknown, invalid, out_of_range]
    for item in (invalid, out_of_range):
        with pytest.raises(BindingError):
            bind_args(verb, item, source[1:])


@pytest.mark.anyio
async def test_user_event_plugin_verb_uses_remapped_record_without_a_second_ask() -> None:
    """Exercise the registry -> intake -> verb binding and resulting user memory entry."""
    verb = _verb("item")
    ingestor, agent, state = build(
        {
            "ingest.intake": intake(
                record("missing", "drop"),
                record("fact", "kept in memory"),
                apply=({"verb": verb.name, "args": {"item": 1}, "reason": "user"},),
            )
        }
    )
    stored = PluginRecord(
        kind=PluginKind.VERB,
        name=verb.name,
        namespace="health",
        version=1,
        registered_by="health",
        body=verb.model_dump(mode="json"),
    )
    await write(
        state,
        core_records.SYSTEM_SPACE,
        (Delta(stored.key, stored.model_dump(mode="json")),),
    )
    proposal = await ingestor.ingest(
        SPACE, user_request("keep the valid record"), skip_gate=True, decision_id=DECISION
    )
    assert tasks(agent) == ["ingest.intake"]
    assert proposal.cost.calls == 1
    assert any(entry.claim.text == "kept in memory" for entry in entries_of(proposal).values())
    assert "dropped health.observe_item" not in proposal.rationale
