"""Tests for the stdlib JSON-Schema checker in ``ppma.hyper_agent.adapters.agents._schema``."""

from datetime import datetime
from typing import Any, Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field

from ppma.hyper_agent.adapters.agents._schema import validate, verifiable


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


# --- #2117: what "no problems" is allowed to mean -------------------------------------------


class _Dated(BaseModel):
    """The two keywords Pydantic's schema writes and its ``model_validate`` really enforces."""

    at: datetime
    slug: str = Field(pattern="^[a-z]+$")


def test_a_schema_the_owner_enforces_is_one_this_file_verifies() -> None:
    """The point of the pair: everything Pydantic asserts, this file now checks (#2117).

    Before, ``validate`` said "conforms" for an answer ``model_validate`` then refused, so the
    router returned a wrong shape as a good answer and the mission failed instead of the local leg
    being re-asked once. The claim is exact: ``verifiable`` empty means the two agree.
    """
    schema = _Dated.model_json_schema()
    assert verifiable(schema) == ()
    assert validate(schema, {"at": "2026-10-30T12:00:00Z", "slug": "abc"}) == []
    assert _Dated.model_validate({"at": "2026-10-30T12:00:00Z", "slug": "abc"})
    # And the two reject the same values, which is the direction that used to be missing.
    assert validate(schema, {"at": "yesterday", "slug": "abc"}) != []
    assert validate(schema, {"at": "2026-10-30T12:00:00Z", "slug": "ABC"}) != []


def test_a_shape_with_only_covered_keywords_needs_no_room_for_doubt() -> None:
    assert verifiable(SCHEMA) == (), "the model every other test uses asserts nothing unchecked"
    assert verifiable({"type": "string", "format": "date-time"}) == ()
    assert verifiable({}) == ()


@pytest.mark.parametrize(
    ("subschema", "keyword"),
    [
        ({"type": "array", "uniqueItems": True}, "uniqueItems"),
        ({"type": "object", "minProperties": 1}, "minProperties"),
        ({"type": "object", "maxProperties": 3}, "maxProperties"),
        ({"type": "object", "propertyNames": {"pattern": "^[a-z]+$"}}, "propertyNames"),
        ({"type": "object", "dependentRequired": {"a": ["b"]}}, "dependentRequired"),
        ({"type": "array", "contains": {"type": "integer"}}, "contains"),
        ({"type": "integer", "multipleOf": 2}, "multipleOf"),
        ({"type": "string", "format": "duration"}, "format"),
        ({"type": "string", "format": "binary"}, "format"),
        ({"type": "string", "pattern": "("}, "pattern"),
    ],
)
def test_an_asserted_keyword_this_file_cannot_check_is_reported(
    subschema: dict[str, Any], keyword: str
) -> None:
    """One schema per unchecked keyword, so the report names it rather than "something"."""
    schema = {"type": "object", "properties": {"x": subschema}}
    assert verifiable(schema) == (keyword,)


@pytest.mark.parametrize(
    ("schema", "reported"),
    [
        ({"type": "array", "items": {"type": "string", "format": "duration"}}, ("format",)),
        ({"type": "array", "prefixItems": [{"format": "duration"}]}, ("format",)),
        ({"type": "object", "additionalProperties": {"format": "duration"}}, ("format",)),
        ({"anyOf": [{"type": "integer"}, {"format": "duration"}]}, ("format",)),
        ({"allOf": [{"type": "integer"}, {"multipleOf": 3}]}, ("multipleOf",)),
        ({"oneOf": [{"type": "integer"}, {"format": "duration"}]}, ("format",)),
        ({"not": {"format": "duration"}}, ("format",)),
        ({"$defs": {"At": {"format": "duration"}}, "$ref": "#/$defs/At"}, ("format",)),
        (
            {"properties": {"b": {"format": "duration"}, "a": {"multipleOf": 2}}},
            ("format", "multipleOf"),
        ),
    ],
    ids=[
        "items",
        "prefixItems",
        "additionalProperties",
        "anyOf",
        "allOf",
        "oneOf",
        "not",
        "$defs",
        "sorted",
    ],
)
def test_a_doubtful_keyword_is_found_wherever_a_schema_nests_one(
    schema: dict[str, Any], reported: tuple[str, ...]
) -> None:
    assert verifiable(schema) == reported


def test_a_schema_that_refers_to_itself_is_walked_once_and_terminates() -> None:
    schema = {
        "$defs": {
            "Node": {
                "type": "object",
                "properties": {"next": {"anyOf": [{"$ref": "#/$defs/Node"}, {"type": "null"}]}},
            }
        },
        "$ref": "#/$defs/Node",
    }
    assert verifiable(schema) == ()


def test_an_uncompilable_pattern_is_not_evidence_against_a_value() -> None:
    """A pattern nobody can compile is reported as uncheckable, not enforced by a guess."""
    schema = {"type": "string", "pattern": "("}
    assert verifiable(schema) == ("pattern",)
    assert validate(schema, "anything") == []


def test_an_unimplemented_format_is_left_to_the_owner_rather_than_the_checker() -> None:
    schema = {"type": "string", "format": "binary"}
    assert verifiable(schema) == ("format",)
    assert validate(schema, "anything") == []


@pytest.mark.parametrize(
    ("kind", "good", "bad"),
    [
        ("date-time", "2026-10-30T12:00:00Z", "yesterday"),
        ("date-time", "2026-10-30T12:00:00+08:00", "2026-13-01T00:00:00"),
        ("date", "2026-10-30", "2026-02-30"),
        ("time", "12:00:00", "25:00:00"),
        ("uuid", "b3f0f2f4-3a4d-4c1e-9c0a-1f3e5d7a9b2c", "not-a-uuid"),
        ("email", "owner@example.invalid", "owner"),
        ("email", "owner@example.invalid", "owner@example"),
    ],
)
def test_the_owner_enforced_formats_are_read(kind: str, good: str, bad: str) -> None:
    schema = {"type": "string", "format": kind}
    assert validate(schema, good) == []
    (problem,) = validate(schema, bad)
    assert problem.startswith("$: ")
    assert kind in problem, "the problem names the format it is about"


def test_a_pattern_is_searched_for_anywhere_in_the_string() -> None:
    """JSON Schema's ``pattern`` is a search, not a full match; the owner parses it that way."""
    schema = {"type": "string", "pattern": "[0-9]+"}
    assert validate(schema, "item 12") == []
    assert validate(schema, "item") == ["$: 'item' does not match '[0-9]+'"]


def test_a_dollar_anchor_is_the_very_end_the_way_the_owner_reads_it() -> None:
    """#2117 review F1: Python's ``$`` also matches before one trailing newline; ECMA's does not.

    A model answer ending in ``\\n`` passed this checker as conforming and was then refused by
    the owning model — the accept-then-fail this gate exists to replace with a local re-ask.
    """
    schema = {"type": "string", "pattern": "^[a-z]+$"}
    assert validate(schema, "abc") == []
    assert validate(schema, "abc\n") == ["$: 'abc\\n' does not match '^[a-z]+$'"]

    # A character class and an escaped dollar keep their meaning: neither is an anchor.
    classed = {"type": "string", "pattern": "^[$a-z]+$"}
    assert validate(classed, "a$b") == []
    escaped = {"type": "string", "pattern": "^\\$5$"}
    assert validate(escaped, "$5") == []
    assert validate(escaped, "$5\n") == ["$: '$5\\n' does not match '^\\\\$5$'"]


def test_annotations_cannot_make_a_value_invalid() -> None:
    schema = {
        "type": "string",
        "title": "Slug",
        "description": "a lower-case word",
        "default": "abc",
        "examples": ["abc"],
        "$comment": "not asserted",
        "deprecated": True,
        "readOnly": False,
    }
    assert verifiable(schema) == ()
    assert validate(schema, "anything") == []
