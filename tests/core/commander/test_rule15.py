"""Rule 15's edge paths (ADR-0039): releases, URI binding, telling the user, a firing step."""

from datetime import UTC, datetime, timedelta

import pytest

from ppma.core.commander.holding import (
    CLAIM_RETRY,
    Rule15,
    Wanted,
    ask_question,
    can_tell,
    fire_hold,
    names,
    work_in_words,
)
from ppma.core.commander.work import WorkRecord
from ppma.core.surface.entry import Claim, Entry, Hold, Origin, Tier, Times
from ppma_contracts.manifest import AppManifest, ToolDecl

T0 = datetime(2026, 10, 19, 9, 0, tzinfo=UTC)
WORK = "code://github/acme/app/issues/7"


def _tool(name: str, *, effect: str = "create", holding: str | None = None) -> ToolDecl:
    return ToolDecl(
        name=name,
        description=name,
        input_schema={"type": "object"},
        effect=effect,
        reversible=True,
        holding=holding,
    )


MANIFEST = AppManifest(
    app="code",
    version="1.0.0",
    display_name="Code",
    tools=(
        _tool("code.fix_issue"),
        _tool("code.claim_issue", effect="update", holding="claim"),
        _tool("code.release_claim", effect="update", holding="release"),
    ),
    ui_commands=("ui.notify",),
)


def _entry(holder: str, *, claim: str | None = None, state: str | None = None) -> Entry:
    return Entry(
        entry_id="c1",
        category="commitment",
        claim=Claim(text="Crash", data={"work": WORK}),
        origin=Origin.APP,
        source_app="code",
        confidence=1.0,
        tier=Tier.SITUATION,
        times=Times(first_seen=T0, last_seen=T0, last_changed=T0),
        hold=Hold(
            work=WORK,
            holder=holder,
            event_id="e1",
            held_since=T0,
            claim=claim,
            claim_state=state,
        ),
    )


def _rule(entry: Entry, space: str = "s1") -> Rule15:
    return Rule15(
        space=space, entries={"c1": entry}, manifests={"code": MANIFEST}, take_open={}, now=T0
    )


@pytest.mark.parametrize("outcome", ["failed", "stopped", "budget_exceeded"])
def test_every_unfinished_mission_outcome_releases_the_work(outcome: str) -> None:
    rule = _rule(_entry("ppma", claim="k1", state="won"))
    record = WorkRecord(
        kind="dispatch", id="d1", about=("c1",), issued_at=T0, answer={"outcome": outcome}
    )
    (owed,) = rule.releases([record], ())
    assert isinstance(owed, Wanted)
    assert owed.type == "code.release_claim"
    done = WorkRecord(
        kind="dispatch", id="d2", about=("c1",), issued_at=T0, answer={"outcome": "completed"}
    )
    assert rule.releases([done], ()) == []


def test_a_release_command_never_erases_someone_elses_hold() -> None:
    assert _rule(_entry("user")).released_by("code", "code.release_claim", ["c1"]) == []
    mine = _rule(_entry("ppma", claim="k1", state="won"))
    assert mine.released_by("code", "code.release_claim", ["c1"]) == ["c1"]


def test_an_unconfirmed_claim_waits_before_it_is_tried_again() -> None:
    """#2109: a failed claim is not believed, and a failing app is not hammered either."""

    def check(at: datetime) -> tuple[Rule15, str | None]:
        unconfirmed = Hold(
            work=WORK, holder="none", event_id="o1", held_since=T0, claim="k1", claimed_at=T0
        )
        rule = Rule15(
            space="s1",
            entries={"c1": _entry("none").model_copy(update={"hold": unconfirmed})},
            manifests={"code": MANIFEST},
            take_open={},
            now=at,
        )
        return rule, rule.check(["c1"], confidence=0.9)

    _, waiting = check(T0 + timedelta(minutes=1))
    assert waiting is not None
    assert "unconfirmed claim" in waiting
    made, again = check(T0 + CLAIM_RETRY + timedelta(seconds=1))
    assert again is not None, "well after the failure, the work is claimed again"
    assert "is claimed first" in again
    assert made.wanted["c1"].type == "code.claim_issue"


def test_a_repeat_claim_waits_while_ppmas_claim_is_unconfirmed() -> None:
    """#2109: while the app has not settled PPMA's claim, a second claim is needless too."""
    unconfirmed = Hold(
        work=WORK, holder="none", event_id="o1", held_since=T0, claim="k1", claimed_at=T0
    )

    def repeat(at: datetime) -> str | None:
        rule = Rule15(
            space="s1",
            entries={"c1": _entry("none").model_copy(update={"hold": unconfirmed})},
            manifests={"code": MANIFEST},
            take_open={},
            now=at,
        )
        return rule.repeat_claim("code", "code.claim_issue", ["c1"])

    waiting = repeat(T0 + timedelta(minutes=1))
    assert waiting is not None
    assert "wait" in waiting
    assert repeat(T0 + CLAIM_RETRY + timedelta(seconds=1)) is None


def test_a_work_uri_binds_only_itself_not_a_longer_uri() -> None:
    assert names(WORK, f"fix {WORK} today")
    assert names(WORK, f"{WORK}.")
    assert not names(WORK, f"{WORK}0")
    assert not names(WORK, f"{WORK}/files")
    rule = _rule(_entry("user"))
    assert rule.bound([], ({"issue": f"{WORK}0"},)) == []
    assert rule.bound([], ({"issue": WORK},)) == ["c1"]


def test_an_app_that_cannot_ask_is_not_asked() -> None:
    assert can_tell("me", "code", "ui.ask", {"code": MANIFEST}), "the inbox asks"
    assert not can_tell("s1", "code", "ui.ask", {"code": MANIFEST})
    rule = _rule(_entry("user").model_copy(update={"hold": _soft()}))
    reason = rule.check(["c1"], confidence=0.9)
    assert reason is not None
    assert "cannot ask" in reason
    assert rule.wanted == {}


def _soft() -> Hold:
    return Hold(work=WORK, holder="user", strength="soft", event_id="e1", held_since=T0)


def test_a_firing_step_is_held_unless_ppma_holds_the_work() -> None:
    args = {"issue": WORK}
    assert (
        fire_hold(
            _rule(_entry("ppma", claim="k1", state="won")), (), "code", "code.fix_issue", args
        )
        is None
    )
    taken = _rule(_entry("user"))
    assert fire_hold(taken, (), "code", "code.fix_issue", args) is not None
    assert taken.refs, "a holder_hold basis ref"
    open_work = _rule(_entry("none"))
    held = fire_hold(open_work, (), "code", "code.fix_issue", args)
    assert held is not None
    assert "claimed first" in held
    assert fire_hold(_rule(_entry("user")), (), "code", "ui.notify", {}) is None


def test_the_ask_is_phrased_from_the_apps_own_title_not_the_claim_text() -> None:
    # #1048: the claim text is PPMA's internal wording and may be jargon; the app's own title
    # for the work is what the user reads.
    entry = _entry("user").model_copy(
        update={
            "claim": Claim(
                text="The v0 memory model review (internal jargon)",
                data={"work": WORK, "what": "Core review: surface, plug-ins and the skeleton"},
            ),
            "hold": _soft(),
        }
    )
    assert work_in_words(entry) == "Core review: surface, plug-ins and the skeleton"
    assert ask_question(entry, "Code") == (
        "You seem to be working on Core review: surface, plug-ins and the skeleton. "
        "Shall PPMA take it?"
    )
    rule = _rule(entry, space="me")
    assert rule.check(["c1"], confidence=0.9) is not None
    (wanted,) = rule.wanted.values()
    assert wanted.args["question"] == ask_question(entry, "Code")
    assert "v0 memory model" not in wanted.args["question"], "no internal wording"


def test_the_ask_stays_generic_without_the_apps_own_title() -> None:
    # no `what` the app reported: a short generic phrasing, never the claim text or the URI
    bare = _entry("user").model_copy(
        update={"claim": Claim(text="v0 memory model", data={"work": WORK}), "hold": _soft()}
    )
    assert work_in_words(bare) == ""
    assert ask_question(bare, "Code") == (
        "You seem to be working on something in Code. Shall PPMA take it?"
    )
    as_uri = _entry("user").model_copy(
        update={"claim": Claim(text="whatever", data={"work": WORK, "what": WORK}), "hold": _soft()}
    )
    assert work_in_words(as_uri) == "", "the work URI is an identifier, not words"
