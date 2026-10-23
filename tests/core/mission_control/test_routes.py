"""Which committed ledger events a route's matcher registers as mission input (ADR-0044 §6.3).

The matcher is the only thing that decides whether an installed route receives an event, so these
tests pin the two things that could silently widen it: the facts an event is matched on, and the
composition of clauses. A widened matcher delivers input nobody authorized and — unlike a missed
match — that cannot be undone, so every case that the envelope cannot answer fails closed.

The grouping field is read through :func:`ppma.core.filters.grouping_fields`, the repo's one
definition of how an event is grouped, and one test pins that a route and an intake filter group
the same event identically. The §21.10 story-1 shape (a CI grant pinning ``repo=A`` and
``resource_id=42``) is tested as the fixture the handoff itself uses.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from ppma.common.mission_protocol import MatchClause, MissionMatcher
from ppma.core.filters import grouping_fields, patterns_of
from ppma.core.mission_control import routes
from ppma.core.mission_control.routes import (
    EventFacts,
    clause_matches,
    excludes_on_labels,
    facts_of,
    matcher_matches,
    requires_labels,
)
from ppma_contracts.envelope import Kind, Message, ResourceRef, Source
from ppma_contracts.flow import Sensitivity
from ppma_contracts.ids import new_ulid

AT = datetime(2026, 10, 22, 12, 0, 0, tzinfo=UTC)
SPACE = "me"

CI_PAYLOAD: dict[str, Any] = {
    "repo": "A",
    "pull": 42,
    "sha": "0" * 40,
    "conclusion": "failure",
    "resource_id": "42",
}
"""The payload of the CI event the handoff's story 1 uses (§21.10)."""


def _event(
    *,
    app: str = "code",
    event_type: str = "code.ci_finished",
    kind: Kind = Kind.EVENT,
    payload: dict[str, Any] | None = None,
    resources: tuple[ResourceRef, ...] = (),
) -> Message:
    """One committed ledger message with the fields a route may match on."""
    return Message(
        id=new_ulid(),
        kind=kind,
        type=event_type,
        space=SPACE,
        source=Source(app=app, app_version="0.1.0"),
        occurred_at=AT,
        payload={} if payload is None else payload,
        resources=resources,
    )


def _matcher(*clauses: MatchClause, except_: tuple[MatchClause, ...] = ()) -> MissionMatcher:
    return MissionMatcher(clauses=clauses, except_=except_)


def test_the_facts_are_the_envelope_and_the_fields_the_event_itself_declares() -> None:
    facts = facts_of(
        _event(payload={**CI_PAYLOAD, "work_uri": "work://thesis", "resource_version": "7"})
    )

    assert facts.app == "code"
    assert facts.event_type == "code.ci_finished"
    assert facts.kind is Kind.EVENT
    assert facts.groups == frozenset({"repo=A"})
    assert facts.work_uri == "work://thesis"
    assert facts.resource_id == "42"
    assert facts.resource_version == "7"
    # Nothing on a raw ledger message says how sensitive the flow is, so the fact is empty.
    assert facts.labels == frozenset()


def test_a_clause_pins_only_the_fields_it_names() -> None:
    facts = facts_of(_event(event_type="code.pr_updated", payload=CI_PAYLOAD))

    assert matcher_matches(_matcher(MatchClause(app="code")), facts)
    assert not matcher_matches(
        _matcher(MatchClause(app="code", event_type="code.ci_finished")), facts
    )


def test_one_matching_clause_is_enough() -> None:
    facts = facts_of(_event(payload=CI_PAYLOAD))
    matcher = _matcher(
        MatchClause(app="gmail"),
        MatchClause(event_type="code.ci_finished"),
        MatchClause(app="calendar"),
    )

    # The event matches the second clause only, and the OR does not need the others.
    assert matcher_matches(matcher, facts)


def test_an_exception_is_subtracted_after_the_or() -> None:
    facts = facts_of(_event(payload=CI_PAYLOAD))
    clause = MatchClause(app="code", event_type="code.ci_finished")

    assert matcher_matches(_matcher(clause), facts)
    assert not matcher_matches(
        _matcher(clause, except_=(MatchClause(group="repo=A"),)),
        facts,
    )


def test_an_exception_that_does_not_match_leaves_the_match_standing() -> None:
    facts = facts_of(_event(payload=CI_PAYLOAD))
    matcher = _matcher(
        MatchClause(app="code"),
        except_=(MatchClause(group="repo=B"),),
    )

    assert matcher_matches(matcher, facts)


def test_an_event_no_clause_describes_is_not_registered() -> None:
    facts = facts_of(_event(app="gmail", event_type="gmail.message_received", payload={}))

    assert not matcher_matches(
        _matcher(MatchClause(app="code", event_type="code.ci_finished")), facts
    )
    assert not matcher_matches(_matcher(MatchClause(app="code")), facts)
    assert not matcher_matches(_matcher(MatchClause(event_type="calendar.event.created")), facts)


def test_an_empty_clause_is_the_universal_clause() -> None:
    matcher = _matcher(MatchClause())

    assert matcher_matches(matcher, facts_of(_event(payload={})))
    assert matcher_matches(
        matcher, facts_of(_event(app="gmail", event_type="gmail.message_received"))
    )


def test_the_ci_story_matcher_matches_the_ci_event_it_was_granted_for() -> None:
    """The §21.10 story-1 shape: a grant pinning the repo and the pull/issue id."""
    matcher = _matcher(
        MatchClause(app="code", event_type="code.ci_finished", group="repo=A", resource_id="42")
    )
    facts = facts_of(_event(payload=CI_PAYLOAD))

    assert matcher_matches(matcher, facts)


def test_a_resource_id_the_event_does_not_declare_is_a_mismatch() -> None:
    matcher = _matcher(MatchClause(app="code", resource_id="42"))
    declared = {name: value for name, value in CI_PAYLOAD.items() if name != "resource_id"}

    assert not matcher_matches(matcher, facts_of(_event(payload=declared)))
    assert not matcher_matches(
        matcher, facts_of(_event(payload={**CI_PAYLOAD, "resource_id": "43"}))
    )


def test_a_group_the_event_does_not_carry_is_a_mismatch() -> None:
    matcher = _matcher(MatchClause(app="code", group="repo=A"))

    assert not matcher_matches(matcher, facts_of(_event(payload={"pull": 42})))
    # The bare value is not the rendered form: a pattern groups by ``name=value``.
    assert matcher_matches(matcher, facts_of(_event(payload={"repo": "A"})))


def test_a_clause_requiring_labels_matches_nothing() -> None:
    """Flow sensitivity is Core policy, not an app fact: with no source, it fails closed."""
    matcher = _matcher(MatchClause(app="code", labels=(Sensitivity.PERSONAL,)))

    assert not matcher_matches(matcher, facts_of(_event(payload=CI_PAYLOAD)))


def test_a_clause_requiring_a_work_uri_the_event_does_not_declare_matches_nothing() -> None:
    matcher = _matcher(MatchClause(app="code", work_uri="work://thesis"))

    assert not matcher_matches(matcher, facts_of(_event(payload=CI_PAYLOAD)))
    assert matcher_matches(
        matcher, facts_of(_event(payload={**CI_PAYLOAD, "work_uri": "work://thesis"}))
    )


def test_the_work_uri_is_the_envelope_resource_first_reference_first() -> None:
    """A revision pin is a real contract field, so a story never has to guess an app's own names.

    ``Message.resources`` is where the contract puts "app-owned content this message refers to",
    so the fact is read from there before any payload entry — and its first non-empty reference
    is the one a clause compares against.
    """
    facts = facts_of(
        _event(
            payload=CI_PAYLOAD,
            resources=(
                ResourceRef(uri="code://repo/A/pull/42/commit/" + "1" * 40),
                ResourceRef(uri="code://repo/A/pull/42/commit/" + "2" * 40),
            ),
        )
    )

    assert facts.work_uri == "code://repo/A/pull/42/commit/" + "1" * 40
    assert matcher_matches(_matcher(MatchClause(app="code", work_uri=facts.work_uri)), facts)


def test_the_envelope_resource_outranks_a_payload_work_uri() -> None:
    """Two sources, one answer: the envelope is the contract's field and is never overridden."""
    facts = facts_of(
        _event(
            payload={**CI_PAYLOAD, "work_uri": "work://from-payload"},
            resources=(ResourceRef(uri="work://from-envelope"),),
        )
    )

    assert facts.work_uri == "work://from-envelope"
    assert not matcher_matches(
        _matcher(MatchClause(app="code", work_uri="work://from-payload")), facts
    )


def test_the_payload_work_uri_still_answers_when_the_envelope_carries_none() -> None:
    """An event whose schema declares the work stays matchable; the envelope wins, not gags."""
    facts = facts_of(_event(payload={**CI_PAYLOAD, "work_uri": "work://from-payload"}))

    assert facts.work_uri == "work://from-payload"


def test_a_revision_pin_excludes_the_other_revision() -> None:
    """The story-1 negative: one commit is inside the grant, the other is not, all else equal."""
    current = "1" * 40
    old = "2" * 40
    matcher = _matcher(MatchClause(app="code", work_uri="code://repo/A/pull/42/commit/" + current))

    def one(sha: str) -> EventFacts:
        return facts_of(
            _event(
                payload=CI_PAYLOAD,
                resources=(ResourceRef(uri="code://repo/A/pull/42/commit/" + sha),),
            )
        )

    assert matcher_matches(matcher, one(current))
    assert not matcher_matches(matcher, one(old))


def test_requires_labels_says_which_subscriptions_can_never_fire() -> None:
    """The predicate answers honestly; this is how a caller says so out loud instead of silently."""
    assert requires_labels(_matcher(MatchClause(app="code", labels=(Sensitivity.PERSONAL,))))
    assert not requires_labels(_matcher(MatchClause(app="code")))
    assert not requires_labels(_matcher(MatchClause(app="code", labels=())))


def test_a_labels_clause_makes_a_route_inert_only_when_every_clause_pins_labels() -> None:
    """Clauses are alternatives, so one labels clause does not stop the matcher from firing.

    Reporting such a route as "can never register input" would be false about a route that works,
    and the operator would go looking for the wrong mistake: the labels clause is simply a dead
    alternative next to the clause that does match (§6.3).
    """
    mixed = _matcher(
        MatchClause(app="code", labels=(Sensitivity.PERSONAL,)),
        MatchClause(app="code", event_type="code.ci_finished"),
    )
    dead = _matcher(MatchClause(app="code", labels=(Sensitivity.PERSONAL,)))

    assert not requires_labels(mixed)
    assert matcher_matches(mixed, facts_of(_event(payload=CI_PAYLOAD)))
    assert requires_labels(dead)
    assert not matcher_matches(dead, facts_of(_event(payload=CI_PAYLOAD)))


def test_a_dead_exception_is_not_reported_for_a_route_that_cannot_fire_at_all() -> None:
    """Warning that an inert route over-delivers would misreport it; the two mistakes are distinct.

    A route whose every clause pins labels registers nothing, so its labels exception cannot let
    anything extra through: the one honest report is that the subscription is inert (§6.3).
    """
    both = _matcher(
        MatchClause(app="code", labels=(Sensitivity.PERSONAL,)),
        except_=(MatchClause(labels=(Sensitivity.FINANCIAL,)),),
    )

    assert requires_labels(both)
    assert excludes_on_labels(both), "the exception is still dead; a caller must not lean on it"
    assert not matcher_matches(both, facts_of(_event(payload=CI_PAYLOAD)))


def test_a_labels_exception_is_reported_as_a_dead_exception_not_a_dead_route() -> None:
    """An exception on labels cannot subtract, so the route fires on what it meant to skip.

    That is the opposite mistake from a labels *clause*: reporting both as "can never register
    input" would tell the operator the route is inert when it is in fact too broad.
    """
    dead_exception = _matcher(
        MatchClause(app="code"), except_=(MatchClause(labels=(Sensitivity.FINANCIAL,)),)
    )

    assert excludes_on_labels(dead_exception)
    assert not requires_labels(dead_exception)
    assert matcher_matches(dead_exception, facts_of(_event(payload=CI_PAYLOAD)))


def test_a_non_string_payload_field_is_absent_not_stringified() -> None:
    """A number is not a matchable identity; stringifying it would invent a fact."""
    facts = facts_of(_event(payload={**CI_PAYLOAD, "resource_id": 42}))

    assert facts.resource_id is None
    assert not matcher_matches(_matcher(MatchClause(app="code", resource_id="42")), facts)


def test_a_route_and_an_intake_filter_group_one_event_identically() -> None:
    """Both read :func:`grouping_fields`, so the rendered group is literally the filter's field."""
    message = _event(payload=CI_PAYLOAD)

    rendered = {f"{name}={value}" for name, value in grouping_fields(message.payload)}

    assert facts_of(message).groups == rendered
    assert "code:code.ci_finished|repo=A" in patterns_of(message)


def test_the_grouping_field_is_the_filter_vocabulary() -> None:
    """``group`` is the pattern field, so a field a filter may not group by never matches either."""
    facts = facts_of(_event(payload={"repo": "A", "list_id": "ppma@example.test"}))

    assert facts.groups == frozenset({"repo=A", "list=ppma@example.test"})


def test_a_command_still_matches_because_the_caller_gates_on_kind() -> None:
    """The predicate answers from clause fields only; a command is the call site's to refuse."""
    command = Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type="code.run_tests",
        space=SPACE,
        source=Source(app="code", app_version="0.1.0"),
        target="code",
        occurred_at=AT,
        payload=CI_PAYLOAD,
        confidence=0.9,
        rationale="the user asked for it",
        decision_id=new_ulid(),
        expires_at=AT + timedelta(hours=1),
    )
    facts = facts_of(command)

    assert facts.kind is Kind.COMMAND
    assert matcher_matches(_matcher(MatchClause(app="code")), facts)


def test_every_clause_field_can_be_answered_from_the_facts() -> None:
    """A clause field the facts cannot answer would silently match nothing forever."""
    # ``group`` is the one clause field answered by a plural fact: an event groups many ways.
    answerable = set(MatchClause.model_fields) - {"group"}
    declared = set(EventFacts.__dataclass_fields__)

    assert answerable <= declared
    assert "group" in MatchClause.model_fields
    assert "groups" in declared
    assert set(routes.PAYLOAD_FIELDS) <= declared


def test_the_payload_fields_are_read_exactly_as_named() -> None:
    facts = facts_of(
        _event(
            payload={
                "work_uri": "work://thesis",
                "resource_id": "42",
                "resource_version": "7",
            }
        )
    )

    for name in routes.PAYLOAD_FIELDS:
        assert getattr(facts, name) is not None
    assert clause_matches(
        MatchClause(work_uri="work://thesis", resource_id="42", resource_version="7"), facts
    )
