"""Intake filter records and checks (ADR-0042): patterns, roots, probes, and filter ops."""

from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.core import filters
from ppma.core.commander.answers import CommanderAnswer
from ppma.core.commander.filter_ops import FilterView, render_filters, validate
from ppma.core.flow.labels import SENSITIVE, Labeller
from ppma.core.surface.entry import EventSource
from ppma.core.triggers import BACKGROUND
from ppma.runtime.filter import IntakeFilters
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import AppManifest, EventTypeDecl

_NOW = datetime(2026, 10, 21, 9, tzinfo=UTC)
_BASE = "gmail:gmail.message_received"


def _message(app: str, type_: str, payload: dict[str, Any]) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=type_,
        space="me",
        source=Source(app=app, app_version="1"),
        occurred_at=_NOW,
        payload=payload,
    )


def _tally(pattern: str, noise: int, digest: int = 0) -> filters.PatternTally:
    return filters.PatternTally(pattern=pattern, noise=noise, digest=digest)


def test_patterns_group_by_sender_list_labels_and_repo() -> None:
    mail = _message(
        "gmail",
        "gmail.message_received",
        {
            "headers": {"from": "Deals <Deals@Shop.Example>", "list-id": "<news.shop.example>"},
            "labels": ["CATEGORY_PROMOTIONS"],
        },
    )
    assert filters.patterns_of(mail) == (
        _BASE,
        f"{_BASE}|sender=deals@shop.example",
        f"{_BASE}|sender_domain=shop.example",
        f"{_BASE}|list=<news.shop.example>",
        f"{_BASE}|label=CATEGORY_PROMOTIONS",
    )
    check = _message("code", "code.check_finished", {"repo": "Jianyu010/PPMA"})
    assert "code:code.check_finished|repo=Jianyu010/PPMA" in filters.patterns_of(check)


def test_the_users_words_outcomes_and_ppma_are_never_filtered() -> None:
    assert filters.patterns_of(_message("notes", "user.request", {"text": "hi"})) == ()
    assert filters.patterns_of(_message("notes", "command.outcome", {})) == ()
    assert filters.patterns_of(_message("inbox", "inbox.read", {})) == ()
    assert filters.patterns_of(_message("ppma", "ppma.stream_status", {})) == ()


def test_a_filter_matches_its_pattern_but_not_its_exceptions() -> None:
    item = filters.IntakeFilter(
        filter_id="mail",
        match=_BASE,
        exceptions=(f"{_BASE}|sender_domain=github.com",),
        reason="r",
        installed_at=_NOW,
        installed_by="d",
        root=filters.Root(noise=20, digest=0),
    )
    assert item.matches((_BASE, f"{_BASE}|sender_domain=shop.example"))
    assert not item.matches((_BASE, f"{_BASE}|sender_domain=github.com"))


def test_a_root_needs_enough_noise_at_a_high_share_after_exceptions() -> None:
    github = f"{_BASE}|sender_domain=github.com"
    patterns = {_BASE: _tally(_BASE, 30, 12), github: _tally(github, 2, 11)}
    assert filters.root_of(_BASE, (), patterns) is None  # 30 of 42 is not 90%
    root = filters.root_of(_BASE, (github,), patterns)
    assert root is not None
    assert (root.noise, root.digest) == (28, 1)
    assert filters.root_of(_BASE, (), {_BASE: _tally(_BASE, filters.ROOT_NOISE - 1)}) is None


def test_one_match_in_probe_every_is_let_through() -> None:
    tally: filters.HeldTally | None = None
    held = 0
    for seq in range(1, 2 * filters.PROBE_EVERY + 1):
        probe = filters.is_probe(tally)
        tally = filters.held_update(tally, "f", event_id=f"e{seq}", seq=seq, at=_NOW, probe=probe)
        held += 0 if probe else 1
    assert tally is not None
    assert tally.probes == 2
    assert tally.held == held == 2 * filters.PROBE_EVERY - 2


def test_validate_installs_only_on_a_root_and_lifts_only_active_filters() -> None:
    shop = f"{_BASE}|sender_domain=shop.example"
    view = FilterView(patterns={shop: _tally(shop, 25), _BASE: _tally(_BASE, 25, 25)})
    answer = CommanderAnswer.model_validate(
        {
            "filters": [
                {"op": "install", "filter_id": "shop", "match": shop, "reason": "no shopping"},
                {"op": "install", "filter_id": "all", "match": _BASE, "reason": "all mail"},
                {"op": "install", "match": "never:seen", "reason": "made up"},
                {"op": "lift", "filter_id": "gone", "reason": "x"},
            ]
        }
    )
    ops, unmet = validate(answer.filters, view, ids=lambda: "generated")
    assert [(op.op, op.filter_id) for op in ops] == [("install", "shop")]
    notes = " | ".join(str(ref.note) for ref in unmet)
    assert "no root" in notes
    assert "not a pattern PPMA has seen" in notes
    assert "no active filter" in notes


def test_candidates_skip_patterns_an_active_filter_covers() -> None:
    shop = f"{_BASE}|sender_domain=shop.example"
    patterns = {shop: _tally(shop, 25), _BASE: _tally(_BASE, 40)}
    item = filters.IntakeFilter(
        filter_id="all",
        match=_BASE,
        reason="r",
        installed_at=_NOW,
        installed_by="d",
        root=filters.Root(noise=40, digest=0),
    )
    assert [tally.pattern for tally in filters.candidates(patterns, ())] == [_BASE, shop]
    assert filters.candidates(patterns, (item,)) == []


def _filter(filter_id: str, match: str) -> filters.IntakeFilter:
    return filters.IntakeFilter(
        filter_id=filter_id,
        match=match,
        reason="r",
        installed_at=_NOW,
        installed_by="d",
        root=filters.Root(noise=25, digest=0),
    )


def test_a_rejected_lift_does_not_free_its_pattern_for_an_install() -> None:
    """Review F8: a lift with no reason is dropped, so its filter still holds the pattern."""
    shop = f"{_BASE}|sender_domain=shop.example"
    view = FilterView(filters={"old": _filter("old", shop)}, patterns={shop: _tally(shop, 25)})
    answer = CommanderAnswer.model_validate(
        {
            "filters": [
                {"op": "lift", "filter_id": "old", "reason": ""},
                {"op": "install", "filter_id": "new", "match": shop, "reason": "promos"},
            ]
        }
    )
    ops, unmet = validate(answer.filters, view, ids=lambda: "generated")
    assert ops == ()
    assert any("already holds" in str(ref.note) for ref in unmet)


class _Core:
    def __init__(self, active: list[filters.IntakeFilter], results: dict[str, str]) -> None:
        self.active = active
        self.results = results
        self.asked: list[str] = []

    async def intake_filters(self, space: str) -> list[filters.IntakeFilter]:
        return self.active

    async def hold(
        self, space: str, seq: int, message: Message, filter_id: str
    ) -> filters.HoldResult:
        self.asked.append(filter_id)
        result = self.results[filter_id]
        assert result in ("held", "probe", "gone")
        return result  # type: ignore[return-value]  # one of the three, checked above


@pytest.mark.anyio
async def test_screen_hands_an_event_on_only_when_a_filter_was_lifted_under_it() -> None:
    """Review F9: a lifted first match lets the next filter hold; a probe still goes through."""
    mail = _message("gmail", "gmail.message_received", {"headers": {"from": "a@shop.example"}})
    both = [_filter("first", _BASE), _filter("second", f"{_BASE}|sender_domain=shop.example")]
    gone = _Core(both, {"first": "gone", "second": "held"})
    assert await IntakeFilters(gone).screen("me", 1, mail, BACKGROUND.name) is True
    assert gone.asked == ["first", "second"]
    probe = _Core(both, {"first": "probe", "second": "held"})
    assert await IntakeFilters(probe).screen("me", 1, mail, BACKGROUND.name) is False
    assert probe.asked == ["first"]


@pytest.mark.anyio
async def test_a_users_filter_holds_before_a_learned_filters_probe() -> None:
    """Review F7: an older learned filter's probe never lets through what the user's holds."""
    mail = _message("gmail", "gmail.message_received", {"headers": {"from": "a@shop.example"}})
    learned = _filter("a-learned", f"{_BASE}|sender_domain=shop.example")
    pinned = _filter("z-mine", "gmail:*").model_copy(update={"set_by": "user", "root": None})
    core = _Core([learned, pinned], {"a-learned": "probe", "z-mine": "held"})
    assert await IntakeFilters(core).screen("me", 1, mail, BACKGROUND.name) is True
    assert core.asked == ["z-mine"]


def test_an_exception_must_be_finer_and_an_install_is_once_per_answer() -> None:
    """Review F10 and F11."""
    shop = f"{_BASE}|sender=a@shop.example"
    other = f"{_BASE}|sender=b@other.example"
    view = FilterView(
        patterns={shop: _tally(shop, 30, 12), other: _tally(other, 0, 11), _BASE: _tally(_BASE, 40)}
    )
    answer = CommanderAnswer.model_validate(
        {
            "filters": [
                # F10: a one-field match has no finer pattern; this would fake 30/31 noise.
                {
                    "op": "install",
                    "filter_id": "a",
                    "match": shop,
                    "except": [other],
                    "reason": "r",
                },
                {"op": "install", "filter_id": "b", "match": _BASE, "reason": "r"},
                {"op": "install", "filter_id": "b", "match": _BASE, "reason": "again"},
                {"op": "install", "filter_id": "c", "match": _BASE, "reason": "same match"},
            ]
        }
    )
    ops, unmet = validate(answer.filters, view, ids=lambda: "generated")
    assert [op.filter_id for op in ops] == ["b"]
    notes = [str(ref.note) for ref in unmet]
    assert any("is not a finer pattern" in note for note in notes)
    assert any("installed twice" in note for note in notes)
    assert len(unmet) == 3


def test_a_filter_is_lifted_once_and_a_repeated_exception_counts_once() -> None:
    """Review F13 and F14."""
    github = f"{_BASE}|sender_domain=github.com"
    active = _filter("old", f"{_BASE}|sender_domain=shop.example")
    view = FilterView(
        filters={"old": active},
        patterns={_BASE: _tally(_BASE, 30, 2), github: _tally(github, 6, 1)},
    )
    answer = CommanderAnswer.model_validate(
        {
            "filters": [
                {"op": "lift", "filter_id": "old", "reason": "shopping", "reread": 5},
                {"op": "lift", "filter_id": "old", "reason": "shopping", "reread": 5},
                # 30 - 6 = 24 noise once; subtracted twice it would fall below the root.
                {
                    "op": "install",
                    "filter_id": "mail",
                    "match": _BASE,
                    "except": [github, github],
                    "reason": "r",
                },
            ]
        }
    )
    ops, unmet = validate(answer.filters, view, ids=lambda: "generated")
    assert [(op.op, op.filter_id) for op in ops] == [("lift", "old"), ("install", "mail")]
    assert ops[1].exceptions == (github,)
    assert ops[1].root is not None
    assert ops[1].root.noise == 24
    assert [str(ref.note) for ref in unmet] == ["filter 'old' is lifted twice in this answer"]


_ALL_CODE = "code:*"
_NIGHTLY = "code:*|label=nightly-failure"


def _requested(match: str, *exceptions: str, filter_id: str = "mine") -> dict[str, Any]:
    return {
        "op": "install",
        "filter_id": filter_id,
        "match": match,
        "except": list(exceptions),
        "reason": "the user asked",
        "requested": True,
    }


def test_an_app_wide_pattern_matches_every_type_of_its_app() -> None:
    review = _message("code", "code.review_submitted", {"repo": "o/r", "kind": "pr"})
    nightly = _message("code", "code.issue_opened", {"labels": ["nightly-failure"]})
    mail = _message("gmail", "gmail.message_received", {})
    assert filters.hit(_ALL_CODE, filters.patterns_of(review))
    assert not filters.hit(_ALL_CODE, filters.patterns_of(mail))
    assert filters.hit(_NIGHTLY, filters.patterns_of(nightly))
    assert not filters.hit(_NIGHTLY, filters.patterns_of(review))
    item = _filter("mine", _ALL_CODE).model_copy(
        update={"exceptions": (_NIGHTLY,), "set_by": "user", "root": None}
    )
    assert item.matches(filters.patterns_of(review))
    assert not item.matches(filters.patterns_of(nightly))
    assert filters.covered("code:code.pr_updated|repo=o/r", (item,))
    assert filters.describe(_NIGHTLY) == "code events labelled nightly-failure"


def test_a_requested_filter_installs_only_on_the_users_word_and_needs_no_root() -> None:
    """#1116: the user's request is the filter's ground; a learned wake cannot claim it."""
    answer = CommanderAnswer.model_validate({"filters": [_requested(_ALL_CODE, _NIGHTLY)]})
    ops, unmet = validate(answer.filters, FilterView(), ids=lambda: "generated")
    assert ops == ()
    assert "only on the user's own request" in str(unmet[0].note)
    ops, unmet = validate(answer.filters, FilterView(), ids=lambda: "generated", by_user=True)
    assert unmet == ()
    (op,) = ops
    assert op.set_by == "user"
    assert op.root is None
    assert op.exceptions == (_NIGHTLY,)


@pytest.mark.parametrize(
    ("match", "exceptions", "problem"),
    [
        ("inbox:*", (), "always reach PPMA"),
        ("notes:user.request", (), "always reach PPMA"),
        ("code", (), "is not a pattern"),
        ("code:*|colour=red", (), "unknown field"),
        (_ALL_CODE, ("gmail:*|label=x",), "not a narrower pattern"),
        # #1130: an exception over the whole match would leave a filter that holds nothing
        ("code:code.pr_updated", (_ALL_CODE,), "covers every event"),
        ("code:code.pr_updated|label=x", ("code:code.pr_updated",), "covers every event"),
    ],
)
def test_a_requested_filter_still_needs_a_well_formed_pattern(
    match: str, exceptions: tuple[str, ...], problem: str
) -> None:
    answer = CommanderAnswer.model_validate({"filters": [_requested(match, *exceptions)]})
    ops, unmet = validate(answer.filters, FilterView(), ids=lambda: "generated", by_user=True)
    assert ops == ()
    assert problem in str(unmet[0].note)


def test_a_users_filter_is_lifted_only_on_their_word() -> None:
    """Invariant 11: learning (a noise or probe wake) never lifts what the user set."""
    pinned = _filter("mine", _ALL_CODE).model_copy(update={"set_by": "user", "root": None})
    view = FilterView(filters={"mine": pinned})
    answer = CommanderAnswer.model_validate(
        {"filters": [{"op": "lift", "filter_id": "mine", "reason": "probes digested"}]}
    )
    ops, unmet = validate(answer.filters, view, ids=lambda: "generated")
    assert ops == ()
    assert "only their word lifts it" in str(unmet[0].note)
    ops, _ = validate(answer.filters, view, ids=lambda: "generated", by_user=True)
    assert [(op.op, op.filter_id) for op in ops] == [("lift", "mine")]
    assert filters.gate_block_rows((pinned,), {}, _NOW)[0]["set_by"] == "user"


@pytest.mark.parametrize(
    "pattern",
    [
        "code:code.*",  # a wildcard inside a type
        "code:pr_updated",  # the type without its app's namespace
        " code:*",
        "code:*|repo=o/r|label=x",  # two fields
        "code:*|label= nightly-failure",
    ],
)
def test_a_requested_pattern_that_could_never_match_is_refused(pattern: str) -> None:
    """Review F2: `patterns_of` yields only full types with one field, so these hold nothing."""
    assert filters.user_pattern_problem(pattern) is not None
    assert filters.user_pattern_problem("code:code.pr_updated|label=good first issue") is None


def test_covered_reads_wildcards_in_the_match_and_the_exceptions() -> None:
    """Review F3: a field wildcard covers its finer patterns, a wildcard exception keeps them."""
    item = _filter("mine", "code:*|label=dependabot").model_copy(
        update={"set_by": "user", "root": None}
    )
    assert filters.covered("code:code.pr_updated|label=dependabot", (item,))
    assert not filters.covered("code:code.pr_updated|label=other", (item,))
    kept = _filter("all", _ALL_CODE).model_copy(
        update={"set_by": "user", "root": None, "exceptions": (_NIGHTLY,)}
    )
    assert filters.covered("code:code.pr_updated|repo=o/r", (kept,))
    assert not filters.covered("code:code.issue_opened|label=nightly-failure", (kept,))


def test_a_users_filter_reports_no_verdicts_since_install() -> None:
    """Review F4: no root and no probe, so a lifetime tally is not "since install"."""
    pattern = "code:code.pr_updated"
    pinned = _filter("mine", pattern).model_copy(update={"set_by": "user", "root": None})
    view = FilterView(filters={"mine": pinned}, patterns={pattern: _tally(pattern, 30, 4)})
    (row,) = render_filters(view)
    assert row["since_install"] == {"noise": 0, "digest": 0}


@pytest.mark.parametrize(
    ("lifted", "installed"),
    [
        ("code:*|label=dependabot", "code:*"),
        ("code:code.pr_updated|label=x", "code:code.pr_updated"),
        ("code:code.pr_updated", "code:*"),
    ],
)
def test_a_broader_filter_holds_every_event_of_the_narrower(lifted: str, installed: str) -> None:
    """Review F5: a change to a broader filter never tells the user they will hear again."""
    assert filters.holds_all(installed, (), lifted)
    assert not filters.holds_all(lifted, (), installed)
    assert not filters.holds_all(installed, (lifted,), lifted)


_DECLARED: dict[str, Any] = {"description": "d", "payload_schema": {"type": "object"}}


def test_an_app_wide_source_carries_what_the_app_declares() -> None:
    """Review F6: `code:*` is labelled from the code app's declared events, not as unknown."""
    manifest = AppManifest.model_validate(
        {
            "app": "code",
            "version": "1",
            "display_name": "Code",
            "emits": [
                {"type": "code.pr_updated", "sensitivity": "general", **_DECLARED},
                {"type": "code.issue_opened", "sensitivity": "general", **_DECLARED},
            ],
        }
    )
    labeller = Labeller(manifests={"code": manifest}, owner_labels={})
    assert labeller.labels(filters.source_of("code:*")) == frozenset({"general"})
    unknown = Labeller(manifests={}, owner_labels={})
    assert unknown.labels(EventSource(app="code", type="*")) == SENSITIVE


_CODE_TYPES = (
    "code.pr_updated",
    "code.issue_opened",
    "code.check_finished",
    "code.review_submitted",
)


def _code_manifest(*types: str) -> AppManifest:
    return AppManifest.model_validate(
        {
            "app": "code",
            "version": "1",
            "display_name": "Code",
            "emits": [{"type": name, **_DECLARED} for name in types],
        }
    )


def test_exceptions_that_together_cover_a_requested_match_are_refused() -> None:
    """#1138: one narrow exception per declared type leaves `code:*` holding nothing."""
    manifests = {"code": _code_manifest(*_CODE_TYPES)}
    every = [f"code:{name}" for name in _CODE_TYPES]
    answer = CommanderAnswer.model_validate({"filters": [_requested(_ALL_CODE, *every)]})
    ops, unmet = validate(
        answer.filters, FilterView(), ids=lambda: "generated", by_user=True, manifests=manifests
    )
    assert ops == ()
    assert "the exceptions together cover every event of 'code:*'" in str(unmet[0].note)
    # One type left over still has something to hold, and so does a field exception.
    for kept in (every[:-1], [_NIGHTLY]):
        answer = CommanderAnswer.model_validate({"filters": [_requested(_ALL_CODE, *kept)]})
        ops, unmet = validate(
            answer.filters, FilterView(), ids=lambda: "generated", by_user=True, manifests=manifests
        )
        assert unmet == ()
        assert [op.match for op in ops] == [_ALL_CODE]


def test_holds_nothing_reads_only_what_is_decidable() -> None:
    """A field-grouped `app:*` match expands per type; one type, or no manifest, stays open."""
    labelled = [f"code:{name}|label=x" for name in _CODE_TYPES]
    assert filters.holds_nothing("code:*|label=x", labelled, _CODE_TYPES)
    assert not filters.holds_nothing("code:*|label=x", labelled[:-1], _CODE_TYPES)
    assert not filters.holds_nothing("code:*", [f"code:{n}" for n in _CODE_TYPES], ())
    assert not filters.holds_nothing(
        "code:code.pr_updated", ["code:code.pr_updated|label=x"], _CODE_TYPES
    )
    # Standard and `user.*` types always reach PPMA: a filter never held them anyway.
    assert filters.holds_nothing(
        "code:*", ["code:code.pr_updated"], ("code.pr_updated", "user.request")
    )
    assert filters.holds_nothing("code:*", (), ("user.request",))
    assert not filters.holds_nothing("code:*", (), ())


def test_app_filter_on_standard_only_manifest_refused_no_manifest_installs() -> None:
    """#1157: app:* on an app declaring only standard types holds nothing and is refused;
    an app without a manifest is undecidable and installs."""
    standard_only = AppManifest.model_construct(
        app="code",
        version="1",
        display_name="Code",
        emits=(
            EventTypeDecl.model_construct(
                type="user.request",
                description="A user request.",
                payload_schema={"type": "object"},
            ),
        ),
    )
    answer = CommanderAnswer.model_validate({"filters": [_requested("code:*")]})
    ops, unmet = validate(
        answer.filters,
        FilterView(),
        ids=lambda: "generated",
        by_user=True,
        manifests={"code": standard_only},
    )
    assert ops == ()
    assert len(unmet) == 1
    assert "code declares no filterable event types (code declares only user.request)" in str(
        unmet[0].note
    )

    # An app with no manifest at all still installs
    ops_no_manifest, unmet_no_manifest = validate(
        answer.filters,
        FilterView(),
        ids=lambda: "generated",
        by_user=True,
        manifests={},
    )
    assert unmet_no_manifest == ()
    assert len(ops_no_manifest) == 1
    assert ops_no_manifest[0].match == "code:*"
