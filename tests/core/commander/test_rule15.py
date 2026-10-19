"""Rule 15's edge paths (ADR-0039): releases, URI binding, telling the user, a firing step."""

from datetime import UTC, datetime

import pytest

from ppma.core.commander.holding import Rule15, Wanted, can_tell, fire_hold, names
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
