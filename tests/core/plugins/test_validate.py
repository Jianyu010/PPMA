"""Every rule of ``ppma.core.plugins.validate.problems``: accepts, and each rejection."""

from typing import Any

import pytest

from ppma.core.plugins.records import PluginKind, bumped
from ppma.core.plugins.validate import problems, verb_problems
from ppma.core.surface.verbs import BUILTIN_VERBS
from tests.core.plugins.helpers import (
    APP,
    GUIDE_BODY,
    LOG_MEAL_BODY,
    MEAL_BODY,
    NOW,
    USAGE_BODY,
)


def _check(
    kind: PluginKind, name: str, body: dict[str, Any], *, by: str = APP, existing: Any = None
) -> list[str]:
    return problems(kind, name, body, existing=existing, registered_by=by)


# ------------------------------------------------------------------ accepted
def test_a_suite_category_verb_usage_and_guide_are_accepted() -> None:
    assert _check(PluginKind.CATEGORY, "health.meal", MEAL_BODY) == []
    assert _check(PluginKind.VERB, "health.log_meal", LOG_MEAL_BODY) == []
    assert _check(PluginKind.USAGE, APP, USAGE_BODY) == []
    assert _check(PluginKind.GUIDE, "guide", GUIDE_BODY, by="config") == []
    assert _check(PluginKind.GUIDE, "guide", GUIDE_BODY, by="megaentrance") == []


def test_re_registration_by_the_same_app_is_accepted() -> None:
    existing = bumped(
        None,
        kind=PluginKind.CATEGORY,
        name="health.meal",
        body=MEAL_BODY,
        registered_by=APP,
        at=NOW,
    )
    assert _check(PluginKind.CATEGORY, "health.meal", MEAL_BODY, existing=existing) == []


@pytest.mark.parametrize("verb", BUILTIN_VERBS, ids=lambda verb: verb.name)
def test_every_built_in_verb_uses_only_what_the_checker_accepts(verb: Any) -> None:
    assert verb_problems(verb) == []


# ------------------------------------------------------------------ names and ownership
def test_a_built_in_name_is_rejected() -> None:
    body = {**MEAL_BODY, "name": "fact", "namespace": None}
    assert any("built-in" in p for p in _check(PluginKind.CATEGORY, "fact", body))
    verb = {**LOG_MEAL_BODY, "name": "observe", "namespace": None}
    assert any("built-in" in p for p in _check(PluginKind.VERB, "observe", verb))


def test_another_apps_namespace_is_rejected() -> None:
    body = {**MEAL_BODY, "name": "diet.meal", "namespace": "diet"}
    found = _check(PluginKind.CATEGORY, "diet.meal", body, by=APP)
    assert found == ["'diet.meal' is in the namespace of 'diet', not of 'health'"]


@pytest.mark.parametrize("name", ["meal", "Health.meal", "health.", "health.Meal", ".meal"])
def test_an_unnamespaced_or_malformed_name_is_rejected(name: str) -> None:
    body = {**MEAL_BODY, "name": name}
    assert any("<app>.<name>" in p for p in _check(PluginKind.CATEGORY, name, body))


def test_a_record_registered_by_another_app_is_rejected() -> None:
    existing = bumped(
        None, kind=PluginKind.USAGE, name="diet", body=USAGE_BODY, registered_by="diet", at=NOW
    )
    found = _check(PluginKind.USAGE, "diet", USAGE_BODY, by="diet", existing=existing)
    assert found == []
    hijack = bumped(
        None, kind=PluginKind.GUIDE, name="guide", body=GUIDE_BODY, registered_by="config", at=NOW
    )
    found = _check(PluginKind.GUIDE, "guide", GUIDE_BODY, by="diet", existing=hijack)
    assert found == ["guide 'guide' is registered by 'config', not 'diet'"]


def test_registered_by_must_be_an_app_id() -> None:
    assert _check(PluginKind.USAGE, "Health", USAGE_BODY, by="Health") == [
        "registered_by 'Health' is not an app id"
    ]


def test_usage_is_per_app_and_the_guide_is_one_record() -> None:
    assert _check(PluginKind.USAGE, "diet", USAGE_BODY, by=APP) == [
        "usage is per app: name must be 'health', not 'diet'"
    ]
    assert _check(PluginKind.GUIDE, "health", GUIDE_BODY, by=APP) == [
        "the guide is one record named 'guide', not 'health'"
    ]


# ------------------------------------------------------------------ bodies
def test_a_body_that_is_not_the_m2_model_is_rejected() -> None:
    no_description = {k: v for k, v in MEAL_BODY.items() if k != "description"}
    found = _check(PluginKind.CATEGORY, "health.meal", no_description)
    assert len(found) == 1
    assert found[0].startswith("body is not a Category: description:")
    found = _check(PluginKind.VERB, "health.log_meal", {"name": "health.log_meal"})
    assert len(found) == 1
    assert found[0].startswith("body is not a Verb:")
    found = _check(PluginKind.VERB, "health.log_meal", {**LOG_MEAL_BODY, "effects": "retire"})
    assert len(found) == 1
    assert found[0].startswith("body is not a Verb: effects")


def test_a_body_whose_identity_differs_is_rejected() -> None:
    renamed = {**MEAL_BODY, "name": "health.snack"}
    assert _check(PluginKind.CATEGORY, "health.meal", renamed) == [
        "body.name 'health.snack' differs from the category name 'health.meal'"
    ]
    unscoped = {**LOG_MEAL_BODY, "namespace": None}
    assert _check(PluginKind.VERB, "health.log_meal", unscoped) == [
        "body.namespace None must be 'health'"
    ]


def test_a_category_threshold_outside_the_unit_interval_is_rejected() -> None:
    found = _check(PluginKind.CATEGORY, "health.meal", {**MEAL_BODY, "threshold": 1.5})
    assert found == ["body.threshold 1.5 is not between 0 and 1"]


@pytest.mark.parametrize(
    "body", [{}, {"text": 3}, {"text": "  "}, {"text": "ok", "extra": 1}, {"txt": "ok"}]
)
def test_usage_and_guide_bodies_are_one_text(body: dict[str, Any]) -> None:
    assert _check(PluginKind.USAGE, APP, body) != []
    assert _check(PluginKind.GUIDE, "guide", body, by="config") != []


# ------------------------------------------------------------------ verb effects and bindings
def _verb(effects: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {**LOG_MEAL_BODY, "effects": effects, **extra}


def test_an_effect_naming_an_unknown_primitive_is_rejected() -> None:
    body = _verb([{"primitive": "delete_entry", "args": {"entry_id": "$new"}}])
    assert _check(PluginKind.VERB, "health.log_meal", body) == [
        "effect 0 (delete_entry): unknown primitive 'delete_entry'"
    ]


def test_an_effect_missing_a_primitives_required_args_is_rejected() -> None:
    body = _verb([{"primitive": "create_entry", "args": {"text": "$record.text"}}])
    assert _check(PluginKind.VERB, "health.log_meal", body) == [
        "effect 0 (create_entry): missing args ['category', 'confidence']"
    ]


def test_an_effect_without_any_is_rejected() -> None:
    assert _check(PluginKind.VERB, "health.log_meal", _verb([])) == [
        "a verb needs at least one effect"
    ]


@pytest.mark.parametrize(
    ("value", "problem"),
    [
        ("$nope", "'$nope' names no argument of the verb"),
        ("$record.flavour", "'$record.flavour' reads a field 'record' does not have"),
        ("$record.text.more", "'$record.text.more' reads below a field that is not an object"),
        ("$confidence.value", "'$confidence.value' reads a field 'confidence' does not have"),
        ("$application.verb", "'$application.verb'; only $application.reason is readable"),
        ("$new.evidence", "'$new.evidence' reads a field 'new' does not have"),
        ("$record.text|$ghost|fallback", "'$ghost' names no argument of the verb"),
    ],
)
def test_an_unknown_binding_is_rejected(value: str, problem: str) -> None:
    body = _verb([{"primitive": "retire", "args": {"entry_id": "$new", "reason": value}}])
    found = _check(PluginKind.VERB, "health.log_meal", body)
    assert found == [f"effect 0 (retire) arg 'reason': {problem}"]


def test_bindings_the_scope_resolves_are_accepted() -> None:
    body = _verb(
        [
            {
                "primitive": "retire",
                "args": {
                    "entry_id": "$new",
                    "reason": "$record.data.note|$application.reason|$new.text|literal",
                },
                "when": "$record.data.note",
            }
        ],
        args=[
            *LOG_MEAL_BODY["args"],
            {"name": "extra", "type": "object", "description": "Anything."},
        ],
    )
    assert _check(PluginKind.VERB, "health.log_meal", body) == []
    deep = _verb([{"primitive": "retire", "args": {"entry_id": "$new", "reason": "$extra.a.b"}}])
    deep["args"] = body["args"]
    assert _check(PluginKind.VERB, "health.log_meal", deep) == []


def test_when_must_name_a_binding() -> None:
    body = _verb(
        [{"primitive": "retire", "args": {"entry_id": "$new", "reason": "x"}, "when": "yes"}]
    )
    assert _check(PluginKind.VERB, "health.log_meal", body) == [
        "effect 0 (retire): when must name a binding, not 'yes'"
    ]
    body = _verb(
        [{"primitive": "retire", "args": {"entry_id": "$new", "reason": "x"}, "when": "$missing"}]
    )
    assert _check(PluginKind.VERB, "health.log_meal", body) == [
        "effect 0 (retire) when: '$missing' names no argument of the verb"
    ]


def test_preconditions_use_the_three_names_over_bindings() -> None:
    body = _verb(
        LOG_MEAL_BODY["effects"], preconditions=["fresh:$record", "active:new", "exists:$x"]
    )
    assert _check(PluginKind.VERB, "health.log_meal", body) == [
        "precondition 0 ('fresh:$record'): unknown precondition 'fresh'",
        "precondition 1 ('active:new'): must name a binding, not 'new'",
        "precondition 2 ('exists:$x'): '$x' names no argument of the verb",
    ]
