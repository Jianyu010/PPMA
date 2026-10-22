"""Offline regressions for $ref sibling composition and JSON const typing."""

import pytest

from ppma.hyper_agent.adapters.agents._schema import validate


def test_ref_and_sibling_same_keyword_are_both_enforced() -> None:
    schema = {
        "$defs": {"Strict": {"type": "string", "minLength": 5}},
        "$ref": "#/$defs/Strict",
        "minLength": 1,
    }
    assert validate(schema, "ab") == ["$: expected at least 5 characters"]
    assert validate(schema, "abcde") == []


def test_ref_and_sibling_conflicting_types_reject_every_value() -> None:
    schema = {
        "$defs": {"Strict": {"type": "integer"}},
        "$ref": "#/$defs/Strict",
        "type": "string",
    }
    assert validate(schema, 1) == ["$: expected string, got 1"]
    assert validate(schema, "x") == ["$: expected integer, got 'x'"]


def test_ref_and_sibling_required_fields_accumulate() -> None:
    schema = {
        "$defs": {"Strict": {"type": "object", "required": ["left"]}},
        "$ref": "#/$defs/Strict",
        "required": ["right"],
    }
    assert validate(schema, {"left": 1}) == ["$: missing required property 'right'"]
    assert validate(schema, {"right": 1}) == ["$: missing required property 'left'"]
    assert validate(schema, {"left": 1, "right": 1}) == []


def test_ref_chain_preserves_sibling_constraints_and_cycles_fail_closed() -> None:
    schema = {
        "$defs": {
            "A": {"$ref": "#/$defs/B", "minLength": 3},
            "B": {"type": "string", "minLength": 5},
        },
        "$ref": "#/$defs/A",
        "minLength": 1,
    }
    assert validate(schema, "abcd") == ["$: expected at least 5 characters"]
    assert validate(schema, "abcde") == []
    cyclic = {"$defs": {"Loop": {"$ref": "#/$defs/Loop", "minLength": 1}}, "$ref": "#/$defs/Loop"}
    assert validate(cyclic, "abc") == ["$: unresolved JSON Schema $ref"]


@pytest.mark.parametrize(("constant", "value"), [(1, True), (True, 1), (0, False), (False, 0)])
def test_const_rejects_boolean_number_aliases(constant: object, value: object) -> None:
    assert validate({"const": constant}, value) == [
        f"$: {value!r} is not the constant {constant!r}"
    ]


def test_const_keeps_numeric_equivalence_and_boolean_identity() -> None:
    assert validate({"const": 1}, 1.0) == []
    assert validate({"const": True}, True) == []
    assert validate({"oneOf": [{"const": 1}, {"const": True}]}, True) == []


@pytest.mark.parametrize(
    ("constant", "value"),
    [
        ([1], [True]),
        ({"nested": 1}, {"nested": True}),
        ([{"values": [0]}], [{"values": [False]}]),
        ({"nested": [True]}, {"nested": [1]}),
    ],
)
def test_const_rejects_nested_boolean_number_aliases(constant: object, value: object) -> None:
    assert validate({"const": constant}, value)


@pytest.mark.parametrize(
    ("allowed", "value"),
    [
        ([[1]], [True]),
        ([{"nested": 1}], {"nested": True}),
        ([[{"values": [0]}]], [{"values": [False]}]),
    ],
)
def test_enum_rejects_nested_boolean_number_aliases(allowed: object, value: object) -> None:
    assert validate({"enum": allowed}, value)


def test_nested_numeric_equivalence_remains_valid() -> None:
    assert validate({"const": [1, {"score": 2.0}]}, [1.0, {"score": 2}]) == []
    assert validate({"enum": [{"x": [1]}]}, {"x": [1.0]}) == []


def test_one_of_nested_const_boolean_and_number_are_distinct() -> None:
    schema = {"oneOf": [{"const": [1]}, {"const": [True]}]}
    assert validate(schema, [1]) == []
    assert validate(schema, [True]) == []


def test_identical_ref_and_sibling_constraint_reports_once() -> None:
    schema = {"$defs": {"S": {"type": "string"}}, "$ref": "#/$defs/S", "type": "string"}
    assert validate(schema, 1) == ["$: expected string, got 1"]


def test_ref_to_boolean_schema() -> None:
    assert validate({"$defs": {"Any": True}, "$ref": "#/$defs/Any"}, 42) == []
    assert validate({"$defs": {"Never": False}, "$ref": "#/$defs/Never"}, 42) == [
        "$: rejected by false JSON Schema"
    ]
    assert validate({"$defs": {"Any": True}, "$ref": "#/$defs/Any", "minLength": 2}, "a") == [
        "$: expected at least 2 characters"
    ]


def test_ref_sibling_additional_properties_is_scoped_to_its_own_branch() -> None:
    schema = {
        "$defs": {"X": {"type": "object", "properties": {"a": {}}}},
        "$ref": "#/$defs/X",
        "additionalProperties": False,
    }
    assert validate(schema, {"a": 1}) == ["$: unexpected property 'a'"]


def test_ref_chain_ending_in_boolean_schema_keeps_sibling_constraints() -> None:
    schema = {
        "$defs": {"A": {"$ref": "#/$defs/Any", "minLength": 3}, "Any": True},
        "$ref": "#/$defs/A",
    }
    assert validate(schema, "ab") == ["$: expected at least 3 characters"]
    assert validate(schema, "abc") == []
