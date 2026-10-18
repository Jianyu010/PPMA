"""Who holds an issue or pull request (ADR-0039): each mapping row, dedupe and local activity."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma_code.github import Item
from ppma_code.holders import Claim, holder, last_activity, named_for, report, track
from ppma_code.sensor import Sensor
from ppma_contracts.standard import AppHolderPayload

NOW = datetime(2026, 10, 19, 9, 0, tzinfo=UTC)
H = timedelta(hours=1)
ME = "owner"
NOW_ISO = "2026-10-19T09:00:00Z"
BOT = "ppma-bot"


def issue(**changes: Any) -> Item:
    fields: dict[str, Any] = {
        "repo": "o/r",
        "number": 7,
        "kind": "issue",
        "title": "Bug",
        "url": "https://github.com/o/r/issues/7",
        "state": "open",
        "author": "alice",
        "updated_at": "2026-10-19T08:00:00Z",
        "comments": 0,
        "assignees": (),
    }
    return Item(**{**fields, **changes})


def held(item: Item, **kwargs: Any) -> tuple[dict[str, Any], str | None]:
    args: dict[str, Any] = {"login": ME, "acting": None, "claim": None, "activity": "", "now": NOW}
    payload, cause = holder(item, **{**args, **kwargs})
    AppHolderPayload.model_validate(payload)  # every row is a valid app.holder
    return payload, cause


def who(payload: dict[str, Any]) -> tuple[str, str, str | None]:
    return payload["holder"], payload.get("strength", "hard"), payload.get("who")


def test_assigned_to_the_user_or_to_someone_else_is_a_hard_hold() -> None:
    assert who(held(issue(assignees=(ME,)))[0]) == ("user", "hard", None)
    assert who(held(issue(assignees=("bob", ME)))[0]) == ("user", "hard", None)
    assert who(held(issue(assignees=("bob", "carol")))[0]) == ("other", "hard", "bob, carol")


def test_a_pull_request_is_its_authors() -> None:
    assert who(held(issue(kind="pr", author=ME))[0]) == ("user", "hard", None)
    assert who(held(issue(kind="pr", author="bob"))[0]) == ("other", "hard", "bob")
    assert who(held(issue(kind="pr", author=BOT), acting=BOT)[0]) == ("ppma", "hard", None)
    payload, _ = held(issue(kind="pr", author=ME))
    assert payload["work"] == "code://github/o/r/pulls/7"


def test_an_open_pull_request_that_closes_the_issue_holds_it() -> None:
    assert who(held(issue(closing=((9, "bob"),)))[0]) == ("other", "hard", "bob")
    assert who(held(issue(closing=((9, ME),)))[0]) == ("user", "hard", None)
    ours = held(issue(closing=((9, BOT),)), acting=BOT)[0]
    assert who(ours) == ("ppma", "hard", None)


def test_ppmas_account_assigned_to_a_pull_request_is_ppmas() -> None:
    payload, cause = held(issue(kind="pr", author="bob", assignees=(BOT,)), acting=BOT)
    assert (who(payload), cause) == (("ppma", "hard", None), None)


def test_ppmas_claim_carries_its_command() -> None:
    label = Claim("cmd1", "label", 55)
    payload, cause = held(issue(labels=("status/claimed",)), claim=label)
    assert (who(payload), cause) == (("user", "hard", None), "cmd1")
    payload, cause = held(issue(), claim=label)  # the label is gone: no hold of PPMA's
    assert (payload["holder"], cause) == ("none", None)

    assign = Claim("cmd2", "assign")
    payload, cause = held(issue(assignees=(BOT,)), acting=BOT, claim=assign)
    assert (who(payload), cause) == (("ppma", "hard", None), "cmd2")
    # PPMA's account assigned by someone, no claim on record: still PPMA's, no causation
    payload, cause = held(issue(assignees=(BOT,)), acting=BOT)
    assert (who(payload), cause) == (("ppma", "hard", None), None)


def test_a_hold_ppmas_claim_did_not_make_has_no_causation() -> None:
    claim = Claim("cmd1", "label", 55)
    payload, cause = held(issue(assignees=(ME,), labels=("status/claimed",)), claim=claim)
    assert (who(payload), cause) == (("user", "hard", None), None)
    payload, cause = held(issue(assignees=("bob",), labels=("status/claimed",)), claim=claim)
    assert (who(payload), cause) == (("other", "hard", "bob"), None)


def test_the_claim_label_without_ppmas_claim_is_the_users() -> None:
    assert who(held(issue(labels=("status/claimed",)))[0]) == ("user", "hard", None)


def test_recent_local_work_or_a_comment_is_a_soft_hold_for_a_day() -> None:
    payload, _ = held(issue(), activity=(NOW - 2 * H).isoformat())
    assert who(payload) == ("user", "soft", None)
    assert payload["until"] == (NOW + 22 * H).isoformat()
    payload, _ = held(issue(mine_at="2026-10-19T08:00:00Z"))
    assert who(payload) == ("user", "soft", None)
    assert datetime.fromisoformat(payload["until"]) == NOW - H + 24 * H
    lapsed, _ = held(issue(mine_at="2026-10-18T08:00:00Z"))
    assert lapsed["holder"] == "none"


def test_nobody_offered_and_closed() -> None:
    payload, cause = held(issue())
    assert payload == {
        "work": "code://github/o/r/issues/7",
        "title": "Bug",
        "offered": False,
        "holder": "none",
    }
    assert cause is None
    assert held(issue(labels=("agent/ok",)))[0]["offered"] is True
    assert held(issue(labels=("agent/ok",), assignees=(ME,)))[0]["offered"] is True
    closed, _ = held(issue(state="closed", assignees=(ME,)))
    assert (closed["holder"], closed["closed"]) == ("none", True)
    merged, _ = held(issue(kind="pr", state="merged"))
    assert merged["closed"] is True


@pytest.mark.parametrize(
    ("name", "named"),
    [
        ("fix/734-code-holders", True),
        ("claude/734-code-holders-ebc26f", True),
        ("734-code-holders-ebc26f", True),
        ("734", True),
        ("issue-734", True),
        ("gh-734", True),
        ("#734", True),
        ("fix/7340-x", False),
        ("fix/x-734", False),
        ("fix/2026-10-17-734", False),
        ("v734.1", False),
    ],
)
def test_a_branch_named_for_an_issue(name: str, named: bool) -> None:
    assert named_for(name, 734) is named


def test_activity_matches_the_repo_by_github_name_or_folder() -> None:
    item = issue(number=734, repo="Jianyu010/PPMA")
    at = "2026-10-19T08:00:00+00:00"
    assert last_activity(item, {"Jianyu010/PPMA": {"fix/734-x": at}}) == at
    assert last_activity(item, {"ppma": {"734-x": at}}) == at  # a folder without a remote
    assert last_activity(item, {"other/PPMA2": {"fix/734-x": at}}) == ""
    assert last_activity(item, {"Jianyu010/PPMA": {"fix/735-x": at}}) == ""


def test_report_says_each_holder_once_and_a_close_once() -> None:
    items = {"o/r#7": issue(), "o/r#8": issue(number=8, state="closed")}
    args: dict[str, Any] = {"login": ME, "acting": None, "claims": {}, "activity": {}, "now": NOW}
    changes, state = report(items, {}, **args)
    assert [c.payload["work"] for c in changes] == ["code://github/o/r/issues/7"]  # 8: never seen
    assert report(items, state, **args)[0] == []  # unchanged: nothing
    items["o/r#7"] = issue(assignees=("bob",))
    changes, state = report(items, state, **args)
    assert [(c.type, c.payload["holder"], c.causation_id) for c in changes] == [
        ("app.holder", "other", None)
    ]
    items["o/r#7"] = issue(state="closed")
    changes, state = report(items, state, **args)
    assert [c.payload.get("closed") for c in changes] == [True]
    assert report(items, state, **args)[0] == []
    assert report({}, state, **args) == ([], {})  # forgotten with its item


def test_report_names_the_claim_command() -> None:
    items = {"o/r#7": issue(labels=("status/claimed",))}
    changes, _ = report(
        items,
        {"o/r#7": {"holder": "none"}},
        login=ME,
        acting=None,
        claims={"o/r#7": Claim("cmd1", "label", 55)},
        activity={},
        now=NOW,
    )
    assert [(c.payload["holder"], c.causation_id) for c in changes] == [("user", "cmd1")]


def test_track_keeps_a_day_of_branch_and_worktree_moves() -> None:
    from ppma_code.changes import Change

    def move(branch: str, worktree: str, at: datetime) -> Change:
        payload = {
            "repo": "proj",
            "worktree": worktree,
            "branch": branch,
            "sha": "a",
            "subject": "",
        }
        return Change("code.commit_made", payload, at)

    old = {"o/proj": {"fix/1-x": (NOW - 30 * H).isoformat()}}
    moves = [move("fix/2-x", "main", NOW - H), move("main", "3-tree", NOW - 2 * H)]
    assert track(old, moves, {"proj": "o/proj"}, NOW) == {
        "o/proj": {"fix/2-x": (NOW - H).isoformat(), "3-tree": (NOW - 2 * H).isoformat()}
    }
    assert track({}, moves, {"proj": None}, NOW).keys() == {"proj"}


@pytest.mark.anyio
async def test_a_local_branch_named_for_an_issue_holds_it_softly(repo: Any, github: Any) -> None:
    repo.git("remote", "add", "origin", "git@github.com:o/r.git")
    repo.commit("start")
    repo.git("checkout", "-q", "-b", "fix/8-bug")
    repo.commit("work on it")
    github.hit(8, pr=False, title="Bug", author="alice")
    now = datetime.now(UTC)
    watch = Sensor([repo.root], github.client(), lambda: now)
    _, adopt = await watch.observe(first=True)
    adopt()
    [change] = watch.report_holders(now)
    assert (change.payload["holder"], change.payload["strength"]) == ("user", "soft")
    assert watch.report_holders(now) == []
    later = now + timedelta(hours=25)
    watch.clock = lambda: later
    _, adopt = await watch.observe(first=False)
    adopt()
    [lapsed] = watch.report_holders(later)
    assert lapsed.payload["holder"] == "none"


@pytest.mark.anyio
async def test_closing_pull_requests_are_read_each_poll_and_kept_on_failure(
    github: Any, tmp_path: Path
) -> None:
    github.hit(8, pr=False, title="Bug", author="alice")
    watch = Sensor([], github.client(), lambda: NOW)
    _, adopt = await watch.observe(first=True)
    adopt()
    assert [c.payload["holder"] for c in watch.report_holders(NOW)] == ["none"]
    github.closing[8] = [{"number": 9, "state": "OPEN", "author": {"login": "bob"}}]
    rolled_back = Sensor([], github.client(), lambda: NOW)
    await rolled_back.observe(first=True)  # never adopted: a commit that rolled back
    assert rolled_back.closing_at is None  # so the next poll reads them all again
    before = rolled_back.dump()
    _, adopt = await rolled_back.observe(first=True)
    adopt()  # adopted, then the app's commit failed and put the saved state back
    assert rolled_back.closing_at == NOW
    rolled_back.load(before)
    assert rolled_back.closing_at is None
    assert watch.dump()["closing_at"] == NOW.isoformat()  # saved with the sensor
    _, adopt = await watch.observe(first=False)  # within five minutes: not read again
    adopt()
    assert watch.report_holders(NOW) == []
    later = NOW + timedelta(minutes=5)
    watch.clock = lambda: later
    _, adopt = await watch.observe(first=False)  # the issue did not move; its closer did
    adopt()
    assert [c.payload.get("who") for c in watch.report_holders(later)] == ["bob"]
    github.fail_closing = True
    watch.clock = lambda: later + timedelta(minutes=5)
    _, adopt = await watch.observe(first=False)
    adopt()
    assert watch.report_holders(later) == []  # the last view stands
    assert watch.items["o/r#8"].closing == ((9, "bob"),)


@pytest.mark.anyio
async def test_ppmas_claim_comment_is_not_the_users_work(github: Any) -> None:
    github.hit(8, pr=False, title="Bug", author="alice")
    watch = Sensor([], github.client(), lambda: NOW)
    _, adopt = await watch.observe(first=True)
    adopt()
    github.comment(
        8, "PPMA is working on this issue.\n\n<!-- ppma-claim command=c1 -->", at=NOW_ISO, author=ME
    )
    github.hit(8, pr=False, title="Bug", author="alice", comments=1, updated=NOW_ISO)
    changes, adopt = await watch.observe(first=False)
    adopt()
    assert watch.items["o/r#8"].mine_at == ""
    assert [c for c in changes if c.payload.get("comments")] == []  # and no news either


@pytest.mark.anyio
async def test_the_users_own_comment_is_a_soft_hold(github: Any) -> None:
    github.hit(8, pr=False, title="Bug", author="alice")
    watch = Sensor([], github.client(), lambda: NOW)
    _, adopt = await watch.observe(first=True)
    adopt()
    watch.report_holders(NOW)
    github.comment(8, "on it", at="2026-10-19T08:59:00Z", author=ME)
    github.hit(8, pr=False, title="Bug", author="alice", comments=1, updated="2026-10-19T09:00:00Z")
    _, adopt = await watch.observe(first=False)
    adopt()
    [change] = watch.report_holders(NOW)
    assert (change.payload["holder"], change.payload["strength"]) == ("user", "soft")
    # the state survives a restart
    again = Sensor([], github.client(), lambda: NOW)
    again.load(watch.dump())
    assert again.items["o/r#8"].mine_at == "2026-10-19T08:59:00Z"
    assert again.holders == watch.holders
