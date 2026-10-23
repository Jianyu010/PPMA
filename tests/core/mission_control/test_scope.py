"""A: deterministic scope-subset checks (handoff doc §10.1, §21.3 A01-A07).

These tests exercise the checker as a pure function. The companion Core tests drive the same
verdicts through the message handler, so a regression in either the algebra or its wiring fails.
"""

import pytest

from ppma.common.mission_protocol import (
    MatchClause,
    MissionMatcher,
    RouteOperation,
    RouteRequestPayload,
)
from ppma.core.mission_control import scope as scope_module
from ppma.core.mission_control.scope import (
    GrantLimits,
    ScopeVerdict,
    check_matcher_subset,
    check_route_limits,
)
from ppma_contracts.flow import Sensitivity
from tests.mission_contract.fixtures import AT

CI = MatchClause(app="ci", event_type="build")


def _matcher(*clauses: MatchClause, excepts: tuple[MatchClause, ...] = ()) -> MissionMatcher:
    """A matcher from clauses and exceptions."""
    return MissionMatcher(clauses=clauses, except_=excepts)


def _route(**kwargs: object) -> RouteRequestPayload:
    """A minimal install request; only the limit fields under test vary."""
    fields: dict[str, object] = {
        "scope_id": "S1",
        "operation": RouteOperation.INSTALL,
        "reason": "test",
        "matcher": MissionMatcher(clauses=(CI,)),
    }
    fields.update(kwargs)
    return RouteRequestPayload.model_validate(fields)


def test_a01_narrower_route_inside_broader_grant_is_in_scope() -> None:
    """A route that pins more than its grant is provably inside it."""
    grant = _matcher(CI)
    requested = _matcher(MatchClause(app="ci", event_type="build", work_uri="repo:A/PR42"))

    decision = check_matcher_subset(grant, requested)

    assert decision.verdict is ScopeVerdict.IN_SCOPE
    assert decision.in_scope is True
    assert decision.exceeds_grant is False
    assert decision.witness is None


def test_a01_identical_matcher_is_in_scope() -> None:
    """Reflexivity: a grant admitted its own matcher."""
    assert check_matcher_subset(_matcher(CI), _matcher(CI)).in_scope


def test_a03_exception_is_not_covered_without_the_matching_route_exception() -> None:
    """A route that admits a grant-excepted object is refused, with a point witness."""
    grant = _matcher(
        CI, excepts=(MatchClause(app="ci", event_type="build", work_uri="repo:A/PR9"),)
    )
    requested = _matcher(CI)

    decision = check_matcher_subset(grant, requested)

    assert decision.verdict is ScopeVerdict.OUT_OF_SCOPE
    assert decision.exceeds_grant
    assert decision.witness is not None
    assert decision.witness.value("work_uri") == "repo:A/PR9"


def test_a03_adding_the_matching_exception_proves_the_subset() -> None:
    """Once the route subtracts the same object, the subset proof succeeds."""
    grant = _matcher(
        CI, excepts=(MatchClause(app="ci", event_type="build", work_uri="repo:A/PR9"),)
    )
    requested = _matcher(CI, excepts=(MatchClause(work_uri="repo:A/PR9"),))

    assert check_matcher_subset(grant, requested).in_scope


def test_a04_or_clauses_are_checked_individually() -> None:
    """One out-of-grant clause makes the whole disjunction exceed the grant."""
    grant = _matcher(MatchClause(app="ci", work_uri="repo:A/PR42"))
    inside = MatchClause(app="ci", work_uri="repo:A/PR42", event_type="build")
    outside = MatchClause(app="ci", work_uri="repo:B/PR1", event_type="build")

    assert check_matcher_subset(grant, _matcher(inside)).in_scope
    assert check_matcher_subset(grant, _matcher(inside, outside)).exceeds_grant


def test_a04_and_grouping_and_multi_value_labels_stay_separate() -> None:
    """Labels are a contains over the whole set, not another identity dimension."""
    grant = _matcher(MatchClause(app="ci", labels=(Sensitivity.HEALTH,)))
    narrower = _matcher(MatchClause(app="ci", labels=(Sensitivity.HEALTH, Sensitivity.PERSONAL)))
    no_label_requirement = _matcher(MatchClause(app="ci"))

    assert check_matcher_subset(grant, narrower).in_scope
    assert check_matcher_subset(grant, no_label_requirement).exceeds_grant


def test_a04_wildcard_exception_does_not_swallow_a_different_clause() -> None:
    """An exception on one grouping field cannot excuse a point in another clause's cell."""
    grant = _matcher(
        MatchClause(app="ci"),
        MatchClause(app="mail", group="inbox"),
        excepts=(MatchClause(group="noisy"),),
    )
    requested = _matcher(MatchClause(app="mail", group="inbox"))

    assert check_matcher_subset(grant, requested).in_scope
    assert check_matcher_subset(grant, _matcher(MatchClause(app="mail"))).exceeds_grant


def test_a05_missing_identity_is_refused_not_heuristically_matched() -> None:
    """A route that does not pin the work identity admits every work URI and is refused."""
    grant = _matcher(MatchClause(app="ci", work_uri="repo:A/PR42"))
    missing_work = _matcher(MatchClause(app="ci"))

    decision = check_matcher_subset(grant, missing_work)

    assert decision.verdict is ScopeVerdict.OUT_OF_SCOPE
    assert decision.witness is not None
    assert decision.witness.value("work_uri") == "\x00other"


@pytest.mark.parametrize(
    ("grant_clause", "route_clause"),
    [
        (MatchClause(app="ci"), MatchClause(app="mail")),
        (MatchClause(app="ci", event_type="build"), MatchClause(app="ci", event_type="deploy")),
        (MatchClause(resource_id="R1"), MatchClause(resource_id="R2")),
        (MatchClause(resource_version="v1"), MatchClause(resource_version="v2")),
    ],
)
def test_a05_a_different_exact_value_is_out_of_scope(
    grant_clause: MatchClause, route_clause: MatchClause
) -> None:
    """Every identity dimension is compared by exact value, never by prefix."""
    assert check_matcher_subset(_matcher(grant_clause), _matcher(route_clause)).exceeds_grant


def test_unprovable_expression_is_unsupported_not_out_of_scope() -> None:
    """A checker that cannot finish says so; it never reports a refusal as a proven excess."""
    grant = _matcher(CI)
    requested = _matcher(MatchClause(app="ci"))

    decision = check_matcher_subset(grant, requested, max_points=1)

    assert decision.verdict is ScopeVerdict.UNSUPPORTED
    assert not decision.exceeds_grant
    assert "cap" in decision.reason


def test_a_capped_matcher_is_refused_before_its_points_are_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The cap is compared against an arithmetic size, never after materialising the points.

    A ``route.request`` is model-free, so a clause that pins nothing but sits beside a wide domain
    reaches this checker with no engine involved. Counting the cell first (121 app values times
    121 event types times every label subset) is what makes the cap a refusal instead of a
    post-allocation observation on the Runtime's event loop; the previous shape built all 200k+
    points and only then compared the total.
    """

    def refuses_to_build(*args: object, **kwargs: object) -> object:
        raise AssertionError("an over-cap matcher must be refused before a point is built")

    # Whichever helper builds points is patched out, so a refusal that still calls it fails here:
    # the guard is behavioural, not a check on the wording of the reason.
    for name in ("_cube", "_points"):
        if hasattr(scope_module, name):
            monkeypatch.setattr(scope_module, name, refuses_to_build)

    grant = _matcher(*(MatchClause(app=f"app-{n}", event_type=f"event-{n}") for n in range(120)))
    requested = _matcher(MatchClause())

    decision = check_matcher_subset(grant, requested)

    assert decision.verdict is ScopeVerdict.UNSUPPORTED
    assert not decision.exceeds_grant
    assert "before enumerating" in decision.reason


def test_the_point_count_is_a_product_never_a_built_cube() -> None:
    """The size of a cell is arithmetic; only a cell inside the cap is enumerated (§10.1)."""
    # Imported here so the behavioural test above still collects against the shape before the
    # counting helpers existed: a module-level import would only ever report the ImportError.
    from ppma.core.mission_control.scope import (
        FIELD_NAMES,
        _cube_size,
        _label_options,
        _points,
    )

    domains: dict[str, tuple[str, ...]] = {name: ("a", "b", "c") for name in FIELD_NAMES}
    clause = MatchClause()

    size = _cube_size(clause, domains)

    assert size == 3 ** len(FIELD_NAMES) * len(_label_options(clause))
    # The same cell, enumerated: no point exists until it is asked for.
    assert len(tuple(_points(clause, {"app": ("a",), **{n: ("a",) for n in FIELD_NAMES}}))) == len(
        _label_options(clause)
    )


def test_an_unconstrained_route_is_out_of_scope_for_a_pinned_grant() -> None:
    """An empty clause admits everything, so it cannot sit inside a pinned grant."""
    assert check_matcher_subset(_matcher(CI), _matcher(MatchClause())).exceeds_grant


def test_grant_exception_wider_than_the_route_clause_is_still_a_subset() -> None:
    """Only points the route actually admits matter, not the exception's own breadth."""
    grant = _matcher(CI, excepts=(MatchClause(group="noisy"),))
    requested = _matcher(MatchClause(app="ci", event_type="build", group="quiet"))

    assert check_matcher_subset(grant, requested).in_scope


def test_a06_requested_expiry_beyond_the_grant_is_out_of_scope() -> None:
    """A route cannot outlive its grant."""
    later = AT.replace(year=AT.year + 1)
    grant = GrantLimits(expiry=AT)

    assert check_route_limits(grant, _route(requested_expiry=later)).exceeds_grant
    assert check_route_limits(grant, _route(requested_expiry=AT)).in_scope
    assert check_route_limits(grant, _route()).in_scope


def test_a06_backfill_requires_an_explicit_historical_permit() -> None:
    """No historical grant means no backfill; an unknown permit is unsupported, not allowed."""
    window = {"backfill_start_sequence": 10, "backfill_end_sequence": 20}

    assert check_route_limits(GrantLimits(history_permitted=False), _route(**window)).exceeds_grant
    unknown = check_route_limits(GrantLimits(history_permitted=None), _route(**window))
    assert unknown.verdict is ScopeVerdict.UNSUPPORTED
    permitted = GrantLimits(
        history_permitted=True, history_start_sequence=10, history_end_sequence=20
    )
    assert check_route_limits(permitted, _route(**window)).in_scope
    assert check_route_limits(
        permitted, _route(**{**window, "backfill_end_sequence": 21})
    ).exceeds_grant
    assert check_route_limits(
        permitted, _route(**{**window, "backfill_start_sequence": 9})
    ).exceeds_grant


def test_a06_no_backfill_request_is_in_scope_without_historical_access() -> None:
    """The historical permit is only consulted when the request asks for one."""
    assert check_route_limits(GrantLimits(history_permitted=False), _route()).in_scope
