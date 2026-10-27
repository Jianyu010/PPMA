"""Tests for the stdlib JSON-Schema checker in ``ppma.hyper_agent.adapters.agents._schema``."""

from typing import Any, Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field

from ppma.hyper_agent.adapters.agents._schema import validate


class _Record(BaseModel):
    category: str
    text: str
    data: dict[str, Any] = {}


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Literal["digest", "noise"]
    records: list[_Record]
    reason: str | None = None
    score: float = Field(0.5, ge=0, le=1)
    pair: tuple[str, int] = ("a", 1)


SCHEMA = _Answer.model_json_schema()


def test_valid_pydantic_instance_passes() -> None:
    value = {
        "verdict": "digest",
        "records": [{"category": "fact", "text": "t", "data": {"k": 1}}],
        "reason": None,
        "score": 0.9,
        "pair": ["x", 2],
    }
    assert validate(SCHEMA, value) == []
    assert _Answer.model_validate(value).verdict == "digest"


def test_missing_required_names_the_path() -> None:
    assert validate(SCHEMA, {"verdict": "digest"}) == ["$: missing required property 'records'"]


def test_enum_violation_names_the_path_and_options() -> None:
    problems = validate(SCHEMA, {"verdict": "maybe", "records": []})
    assert problems == ["$.verdict: 'maybe' is not one of ['digest', 'noise']"]


def test_ref_into_defs_and_array_index_in_path() -> None:
    problems = validate(SCHEMA, {"verdict": "noise", "records": [{"category": "fact"}]})
    assert problems == ["$.records[0]: missing required property 'text'"]


def test_additional_properties_false_rejects_unknown_keys() -> None:
    problems = validate(SCHEMA, {"verdict": "noise", "records": [], "extra": 1})
    assert problems == ["$: unexpected property 'extra'"]


def test_additional_properties_schema_is_applied() -> None:
    schema = {"type": "object", "additionalProperties": {"type": "integer"}}
    assert validate(schema, {"a": 1}) == []
    assert validate(schema, {"a": "x"}) == ["$.a: expected integer, got 'x'"]


def test_nullable_via_any_of() -> None:
    assert validate(SCHEMA, {"verdict": "noise", "records": [], "reason": "r"}) == []
    assert validate(SCHEMA, {"verdict": "noise", "records": [], "reason": None}) == []
    problems = validate(SCHEMA, {"verdict": "noise", "records": [], "reason": 5})
    assert problems == ["$.reason: 5 matches none of string | null"]


def test_minimum_and_maximum() -> None:
    assert validate(SCHEMA, {"verdict": "noise", "records": [], "score": 1.5}) == [
        "$.score: 1.5 is above the maximum 1"
    ]
    assert validate(SCHEMA, {"verdict": "noise", "records": [], "score": -0.1}) == [
        "$.score: -0.1 is below the minimum 0"
    ]
    assert validate({"type": "integer", "exclusiveMinimum": 0}, 0) == [
        "$: 0 is at or below the exclusive minimum 0"
    ]


def test_prefix_items_and_item_counts() -> None:
    assert validate(SCHEMA, {"verdict": "noise", "records": [], "pair": ["a", "b"]}) == [
        "$.pair[1]: expected integer, got 'b'"
    ]
    assert validate(SCHEMA, {"verdict": "noise", "records": [], "pair": ["a"]}) == [
        "$.pair: expected at least 2 items, got 1"
    ]


def test_type_list_and_bool_is_not_a_number() -> None:
    schema = {"type": ["integer", "null"]}
    assert validate(schema, 3) == []
    assert validate(schema, None) == []
    assert validate(schema, 3.0) == []
    assert validate(schema, True) == ["$: expected integer|null, got True"]
    assert validate({"type": "number"}, False) == ["$: expected number, got False"]
    assert validate({"type": "integer"}, 2.5) == ["$: expected integer, got 2.5"]


def test_const_and_enum_distinguish_bool_from_int() -> None:
    assert validate({"const": "x"}, "y") == ["$: 'y' is not the constant 'x'"]
    assert validate({"enum": [1, 2]}, True) == ["$: True is not one of [1, 2]"]
    assert validate({"enum": [1, 2]}, 1) == []


def test_one_of_requires_exactly_one_match() -> None:
    schema = {"oneOf": [{"type": "integer"}, {"type": "number"}]}
    assert validate(schema, 1.5) == []
    assert validate(schema, 1) == ["$: 1 matches more than one of integer | number"]


def test_all_of_checks_every_branch() -> None:
    schema = {"allOf": [{"type": "integer"}, {"minimum": 5}]}
    assert validate(schema, 7) == []
    assert validate(schema, 3) == ["$: 3 is below the minimum 5"]


def test_string_lengths() -> None:
    assert validate({"type": "string", "minLength": 2}, "a") == [
        "$: expected at least 2 characters"
    ]
    assert validate({"type": "string", "maxLength": 1}, "ab") == [
        "$: expected at most 1 characters"
    ]


def test_unknown_ref_fails_closed_but_empty_schema_accepts_anything() -> None:
    assert validate({}, {"anything": [1, 2]}) == []
    assert validate({"$ref": "#/$defs/Missing"}, 42) == ["$: unresolved JSON Schema $ref"]
    assert validate({"$ref": "https://example.invalid/schema"}, 42) == [
        "$: unresolved JSON Schema $ref"
    ]
    assert validate({"$defs": {"Loop": {"$ref": "#/$defs/Loop"}}, "$ref": "#/$defs/Loop"}, 42) == [
        "$: unresolved JSON Schema $ref"
    ]


def test_ref_keeps_sibling_keywords() -> None:
    schema = {
        "$defs": {"Count": {"type": "integer"}},
        "properties": {"n": {"$ref": "#/$defs/Count", "minimum": 1}},
    }
    assert validate(schema, {"n": 0}) == ["$.n: 0 is below the minimum 1"]


@pytest.mark.parametrize(
    ("loop", "problem"),
    [
        ({"allOf": [{"$ref": "#/$defs/Loop"}]}, "$: cyclic JSON Schema $ref"),
        ({"anyOf": [{"$ref": "#/$defs/Loop"}]}, "$: 1 matches none of Loop"),
        ({"oneOf": [{"$ref": "#/$defs/Loop"}]}, "$: 1 matches none of Loop"),
    ],
)
def test_a_ref_cycle_through_a_combinator_fails_closed(loop: dict[str, Any], problem: str) -> None:
    schema = {"$defs": {"Loop": loop}, "$ref": "#/$defs/Loop"}
    assert validate(schema, 1) == [problem]


def test_a_recursive_ref_that_descends_into_the_value_terminates() -> None:
    schema = {
        "$defs": {
            "Node": {
                "type": "object",
                "properties": {"next": {"anyOf": [{"$ref": "#/$defs/Node"}, {"type": "null"}]}},
            }
        },
        "$ref": "#/$defs/Node",
    }
    assert validate(schema, {"next": {"next": None}}) == []
    assert validate(schema, {"next": {"next": 7}}) == [
        "$.next: {'next': 7} matches none of Node | null"
    ]


@pytest.mark.parametrize("value", [None, "x", 1, [], {}])
def test_wrong_top_level_type(value: Any) -> None:
    problems = validate({"type": "boolean"}, value)
    assert len(problems) == 1
    assert problems[0].startswith("$: expected boolean, got ")


def test_boolean_subschemas_validate_without_crashing() -> None:
    schema = {"type": "object", "properties": {"allowed": True, "blocked": False}}
    assert validate(schema, {"allowed": {"arbitrary": [1, 2]}}) == []
    assert validate(schema, {"blocked": "value"}) == ["$.blocked: rejected by false JSON Schema"]
    assert validate({"anyOf": [False, {"type": "integer"}]}, 1) == []
    assert validate({"anyOf": [False, {"type": "string"}]}, 1) == [
        "$: 1 matches none of schema | string"
    ]
    assert validate({"type": "array", "prefixItems": [False]}, [0]) == [
        "$[0]: rejected by false JSON Schema"
    ]


@pytest.mark.parametrize("value", [[1], [1, 2], (1,)])
def test_items_false_rejects_nonempty_array_without_prefix(
    value: list[int] | tuple[int, ...],
) -> None:
    schema = {"type": "array", "items": False}
    assert validate(schema, value) == [
        f"$[{index}]: unexpected extra item" for index in range(len(value))
    ]


def test_items_false_allows_empty_arrays_with_or_without_prefix() -> None:
    assert validate({"type": "array", "items": False}, []) == []
    assert validate({"type": "array", "prefixItems": [], "items": False}, []) == []
    assert validate({"type": "array", "prefixItems": [], "items": False}, [1]) == [
        "$[0]: unexpected extra item"
    ]


def test_items_false_allows_declared_prefix_only() -> None:
    schema = {"type": "array", "prefixItems": [{"type": "integer"}], "items": False}
    assert validate(schema, [7]) == []
    assert validate(schema, [7, "extra"]) == ["$[1]: unexpected extra item"]
    assert validate(schema, ["bad"]) == ["$[0]: expected integer, got 'bad'"]


def test_items_false_preserves_unspecified_and_schema_items() -> None:
    assert validate({"type": "array"}, [1]) == []
    assert validate({"type": "array", "items": True}, [1]) == []
    assert validate({"type": "array", "items": {"type": "integer"}}, [1]) == []
    assert validate({"type": "array", "items": {"type": "integer"}}, ["bad"]) == [
        "$[0]: expected integer, got 'bad'"
    ]


def test_items_false_propagates_nested_array_path() -> None:
    schema = {"type": "object", "properties": {"events": {"type": "array", "items": False}}}
    assert validate(schema, {"events": [1]}) == ["$.events[0]: unexpected extra item"]


def test_negation_can_distinguish_a_known_verb_from_an_unknown_one() -> None:
    schema = {"type": "string", "not": {"enum": ["observe", "reinforce"]}}
    assert validate(schema, "unknown") == []
    assert validate(schema, "observe")
    assert validate({"not": {"$ref": "#/$defs/missing"}}, "anything")
