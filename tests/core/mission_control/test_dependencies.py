"""Typed refs and dependency routing (handoff doc §16, rows I02, I03, I05, I06, I11).

These tests treat the routing module as the pure function it is: every case feeds explicit evidence
in and asserts the dependency verdict out, so a reference that is held, unresolved, invisible to
review or failed can never be read as satisfied.
"""

import pytest

from ppma.core.mission_control.dependencies import (
    REF_SCHEMES,
    CommitRef,
    RefEvidence,
    dependency_state,
    is_commit_ref,
    parse_commit_ref,
    progress,
)
from ppma.core.mission_control.models import (
    CommitRefKind,
    DecisionStatus,
    DependencyState,
    MissionDependency,
)

ALL_KINDS = (CommitRefKind.LEDGER, CommitRefKind.DECISION, CommitRefKind.ENTRY)


def _dependency(ref: str, state: DependencyState) -> MissionDependency:
    """A dependency record carrying an already-computed state."""
    return MissionDependency(ref=ref, state=state)


def test_ref_schemes_are_the_three_core_owned_sources() -> None:
    """The routing surface stays limited to the schemes Core owns."""
    assert REF_SCHEMES == ("ledger", "decision", "entry")


@pytest.mark.parametrize(
    ("kind", "value"),
    [
        (CommitRefKind.LEDGER, "42"),
        (CommitRefKind.DECISION, "01HZX9WQ4M7T2V0K8P3N6R5S1A"),
        (CommitRefKind.ENTRY, "01HZX9X2B4C6D8E0F2G4H6J8K0"),
    ],
)
def test_i02_render_parse_round_trip(kind: CommitRefKind, value: str) -> None:
    """I02: ``render`` is the inverse of ``parse`` for all three schemes."""
    ref = CommitRef(kind=kind, value=value)

    assert ref.render() == f"{kind.value}:{value}"
    assert parse_commit_ref(ref.render()) == ref
    assert is_commit_ref(ref.render()) is True


@pytest.mark.parametrize(
    "raw",
    ["", "nope:1", "ledger:", "ledger:0", "ledger:-1", "ledger: 1", "ledger:1:2"],
)
def test_i02_malformed_refs_raise_and_are_not_refs(raw: str) -> None:
    """I02: a malformed or unknown ref raises, and ``is_commit_ref`` says so without raising."""
    with pytest.raises(ValueError, match="commit ref"):
        parse_commit_ref(raw)

    assert is_commit_ref(raw) is False


def test_i02_value_may_contain_colons_after_the_scheme() -> None:
    """I02: only the first colon splits, so an opaque decision id keeps its own colons."""
    ref = parse_commit_ref("decision:a:b")

    assert ref.kind is CommitRefKind.DECISION
    assert ref.value == "a:b"
    assert ref.render() == "decision:a:b"


@pytest.mark.parametrize("kind", ALL_KINDS)
@pytest.mark.parametrize(
    ("evidence", "expected"),
    [
        pytest.param(
            RefEvidence(found=True, held=True), DependencyState.PENDING, id="held-never-satisfies"
        ),
        pytest.param(
            RefEvidence(found=True, failed=True), DependencyState.FAILED, id="failed-ingestion"
        ),
        pytest.param(RefEvidence(found=False), DependencyState.PENDING, id="unresolved-reference"),
    ],
)
def test_i03_hold_unresolved_and_failure_never_satisfy(
    evidence: RefEvidence, expected: DependencyState, kind: CommitRefKind
) -> None:
    """I03: a hold, an unresolved reference or a failed ingestion never satisfies a dependency."""
    assert dependency_state(evidence, kind=kind) is expected


def test_i03_failure_outranks_every_other_signal() -> None:
    """I03: a failure is terminal even when the reference is also held and cross-space."""
    evidence = RefEvidence(found=True, same_space=False, held=True, failed=True)

    assert dependency_state(evidence, kind=CommitRefKind.LEDGER) is DependencyState.FAILED


@pytest.mark.parametrize("kind", ALL_KINDS)
def test_same_space_false_is_unavailable(kind: CommitRefKind) -> None:
    """A cross-space reference can never resolve here, however complete the rest looks."""
    evidence = RefEvidence(
        found=True, resolved=True, ingested=True, review_visible=True, same_space=False
    )

    assert dependency_state(evidence, kind=kind) is DependencyState.UNAVAILABLE


@pytest.mark.parametrize(
    ("evidence", "expected"),
    [
        pytest.param(RefEvidence(found=True), DependencyState.PENDING, id="recorded-not-answered"),
        pytest.param(
            RefEvidence(found=True, resolved=True), DependencyState.SATISFIED, id="answered"
        ),
    ],
)
def test_i05_decision_needs_an_answer_not_a_record(
    evidence: RefEvidence, expected: DependencyState
) -> None:
    """I05: a found ``decision:`` ref stays PENDING until the decision is resolved."""
    assert dependency_state(evidence, kind=CommitRefKind.DECISION) is expected


def test_i05_decision_ignores_ingestion_flags() -> None:
    """I05: only ``resolved`` answers a decision dependency; ledger/entry flags are irrelevant."""
    evidence = RefEvidence(found=True, ingested=True, review_visible=True)

    assert dependency_state(evidence, kind=CommitRefKind.DECISION) is DependencyState.PENDING


@pytest.mark.parametrize(
    ("ingested", "review_visible"),
    [(True, False), (False, True), (False, False)],
)
def test_i06_entry_needs_both_ingestion_and_review(ingested: bool, review_visible: bool) -> None:
    """I06: an ``entry:`` ref is PENDING unless it was ingested *and* is visible to review."""
    evidence = RefEvidence(found=True, ingested=ingested, review_visible=review_visible)

    assert dependency_state(evidence, kind=CommitRefKind.ENTRY) is DependencyState.PENDING


def test_i06_entry_satisfied_when_ingested_and_review_visible() -> None:
    """I06: both signals together satisfy an entry dependency."""
    evidence = RefEvidence(found=True, ingested=True, review_visible=True)

    assert dependency_state(evidence, kind=CommitRefKind.ENTRY) is DependencyState.SATISFIED


def test_i11_progress_ready_only_when_every_dependency_is_satisfied() -> None:
    """I11: an all-satisfied request is READY and buckets every ref."""
    result = progress(
        [
            _dependency("ledger:1", DependencyState.SATISFIED),
            _dependency("entry:e1", DependencyState.SATISFIED),
        ]
    )

    assert result.ready is True
    assert result.status() is DecisionStatus.READY
    assert result.satisfied == ("ledger:1", "entry:e1")
    assert result.pending == ()
    assert result.failed == ()
    assert result.unavailable == ()


def test_i11_progress_ready_for_no_dependencies() -> None:
    """I11: a request with no dependencies is ready by construction."""
    result = progress([])

    assert result.ready is True
    assert result.status() is DecisionStatus.READY


def test_i11_progress_mix_of_satisfied_and_pending_is_not_ready() -> None:
    """I11: anything still pending keeps the request unready, so it stays only RECORDED."""
    result = progress(
        [
            _dependency("ledger:1", DependencyState.SATISFIED),
            _dependency("decision:d1", DependencyState.PENDING),
        ]
    )

    assert result.ready is False
    assert result.status() is DecisionStatus.RECORDED
    assert result.satisfied == ("ledger:1",)
    assert result.pending == ("decision:d1",)


@pytest.mark.parametrize(
    ("state", "bucket"),
    [
        (DependencyState.FAILED, "failed"),
        (DependencyState.UNAVAILABLE, "unavailable"),
    ],
)
def test_i11_progress_failed_or_unavailable_is_blocked(state: DependencyState, bucket: str) -> None:
    """I11: a failed or unavailable dependency blocks the request even with satisfied peers."""
    result = progress(
        [
            _dependency("ledger:1", DependencyState.SATISFIED),
            _dependency("entry:e1", state),
            _dependency("decision:d1", DependencyState.PENDING),
        ]
    )

    assert result.ready is False
    assert result.status() is DecisionStatus.BLOCKED
    assert getattr(result, bucket) == ("entry:e1",)
    assert result.satisfied == ("ledger:1",)
    assert result.pending == ("decision:d1",)


def test_progress_buckets_preserve_input_order() -> None:
    """Each bucket keeps the order its refs appeared in, across interleaved states."""
    result = progress(
        [
            _dependency("ledger:3", DependencyState.PENDING),
            _dependency("ledger:1", DependencyState.SATISFIED),
            _dependency("entry:b", DependencyState.FAILED),
            _dependency("ledger:4", DependencyState.PENDING),
            _dependency("entry:a", DependencyState.SATISFIED),
            _dependency("decision:z", DependencyState.UNAVAILABLE),
            _dependency("decision:y", DependencyState.FAILED),
        ]
    )

    assert result.satisfied == ("ledger:1", "entry:a")
    assert result.pending == ("ledger:3", "ledger:4")
    assert result.failed == ("entry:b", "decision:y")
    assert result.unavailable == ("decision:z",)
    assert result.status() is DecisionStatus.BLOCKED
