"""GitHub: polled items become events once; the tools write only to PPMA's own pending review."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma_code.changes import compare
from ppma_code.github import GitHubError, Item
from ppma_code.sensor import Sensor
from ppma_code.tools import Tools

NOW = datetime(2026, 10, 19, 9, 0, tzinfo=UTC)
ME = "owner"


def pr(**changes: Any) -> Item:
    fields: dict[str, Any] = {
        "repo": "o/r",
        "number": 7,
        "kind": "pr",
        "title": "T",
        "url": "u",
        "state": "open",
        "author": ME,
        "updated_at": "1",
        "comments": 0,
        "head": "a",
        "checks": "pending",
    }
    return Item(**{**fields, **changes})


def kinds(before: Item | None, after: Item) -> list[str]:
    return [c.type.removeprefix("code.") for c in compare(before, after, ME, NOW)]


def test_transitions() -> None:
    assert kinds(None, pr()) == ["pr_opened"]  # history
    old = pr(created_at="2026-10-01T00:00:00Z")
    assert [c.type for c in compare(None, old, ME, NOW, new_since="2026-10-19T08:00:00Z")] == [
        "code.pr_updated"  # first seen, but not new
    ]
    assert kinds(None, pr(requested=True)) == ["pr_opened", "review_requested"]
    assert kinds(pr(), pr(state="merged")) == ["pr_merged"]
    assert kinds(pr(state="closed"), pr()) == ["pr_reopened"]
    assert kinds(pr(), pr(title="New")) == ["pr_updated"]
    assert kinds(pr(), pr(checks="failing", failing=("lint",))) == ["checks_failed"]
    assert kinds(pr(checks="failing"), pr(checks="passing")) == ["checks_passed"]
    assert kinds(pr(), pr(comments=2)) == ["commented"]
    assert kinds(pr(), pr(reviews=((1, "alice", "APPROVED"),))) == ["review_submitted"]
    assert kinds(pr(), pr(reviews=((1, ME, "COMMENTED"),))) == []  # the user's own review
    assert kinds(pr(), pr(updated_at="2")) == []
    reviewed = pr(reviews=((1, "alice", "APPROVED"),))
    assert kinds(pr(state="closed", reviews=()), reviewed) == ["pr_reopened"]  # not new reviews
    approved = reviewed
    assert kinds(approved, pr(reviews=((1, "alice", "DISMISSED"),))) == ["review_submitted"]


def test_a_change_is_dated_by_github_unless_only_checks_moved() -> None:
    stamp = "2026-10-18T07:30:00Z"
    (change,) = compare(pr(), pr(title="New", updated_at=stamp), ME, NOW)
    assert change.occurred_at == datetime(2026, 10, 18, 7, 30, tzinfo=UTC)
    (change,) = compare(pr(updated_at=stamp), pr(updated_at=stamp, checks="passing"), ME, NOW)
    assert change.occurred_at == NOW


def test_every_event_of_one_item_names_it_the_same_way() -> None:
    """ADR-0046: the payload's id is the handle that keeps one repository item on one entry.

    Two events about the same pull request carry the same id, so the Core updates the entry it
    already holds instead of adding one per event (#1279).
    """
    opened = compare(None, pr(), ME, NOW)
    failed = compare(pr(), pr(checks="failing", failing=("lint",)), ME, NOW)
    other = compare(None, pr(number=8), ME, NOW)

    assert {change.payload["id"] for change in (*opened, *failed)} == {"o/r#7"}
    assert {change.payload["id"] for change in other} == {"o/r#8"}


def test_a_failing_payload_names_the_checks() -> None:
    (change,) = compare(pr(), pr(checks="failing", failing=("lint", "test")), ME, NOW)
    assert change.payload["failing"] == ["lint", "test"]
    assert change.payload["mine"] is True


def test_a_payload_carries_the_labels_ppma_groups_by() -> None:
    """A nightly failure is told apart from other issues by its label (#1116)."""
    issue = pr(kind="issue", labels=("nightly-failure",))
    (change,) = compare(None, issue, ME, NOW)
    assert change.payload["labels"] == ["nightly-failure"]
    (plain,) = compare(None, pr(), ME, NOW)
    assert "labels" not in plain.payload


@pytest.mark.anyio
async def test_poll_reports_history_then_updates_and_check_results(
    github: Any, tmp_path: Path
) -> None:
    github.hit(7, title="Add thing")
    github.hit(8, pr=False, title="Bug", author="alice")
    github.hit(9, state="closed", merged=True)
    watch = Sensor([], github.client(), lambda: NOW)
    changes, adopt = await watch.observe(first=True)
    adopt()
    assert sorted((c.payload["number"], c.type, c.payload["state"]) for c in changes) == [
        (7, "code.pr_opened", "open"),
        (8, "code.issue_opened", "open"),
        (9, "code.pr_updated", "merged"),  # history of a merged PR: read from the hit alone
    ]

    assert (await watch.observe(first=False))[0] == []  # nothing updated
    github.checks["sha7"] = [{"name": "lint", "status": "completed", "conclusion": "failure"}]
    changes, adopt = await watch.observe(first=False)  # CI changed, updated_at did not
    adopt()
    assert [(c.type, c.payload["failing"]) for c in changes] == [("code.checks_failed", ["lint"])]

    github.hit(
        8, pr=False, title="Bug", author="alice", state="closed", updated="2026-10-19T09:00:00Z"
    )
    changes, _ = await watch.observe(first=False)
    assert [c.type for c in changes] == ["code.issue_closed"]


@pytest.mark.anyio
async def test_drafts_go_into_ppmas_own_pending_review_only(github: Any) -> None:
    github.hit(7)
    tools = Tools(github.client())
    args = {"repo": "o/r", "number": 7, "body": "Consider a test for the empty case."}
    status, result = await tools.run("draft_review_comment", args)
    assert (status, result["pending"]) == ("executed", True)
    status, _ = await tools.run(
        "draft_review_comment", {**args, "body": "Line note.", "path": "a.py", "line": 3}
    )
    assert status == "executed"
    assert [w[0] for w in github.writes] == ["start", "thread"]
    assert github.writes[1][2]["side"] == "RIGHT"
    assert github.reviews[7][0]["state"] == "PENDING"  # never submitted

    status, _ = await tools.run("discard_draft_review", {"repo": "o/r", "number": 7})
    assert status == "executed"
    assert github.reviews[7] == []


@pytest.mark.anyio
async def test_the_users_own_pending_review_is_left_alone(github: Any) -> None:
    github.hit(7)
    github.reviews[7].append(
        {"id": 5, "node_id": "R5", "state": "PENDING", "user": {"login": ME}, "body": "my notes"}
    )
    tools = Tools(github.client())
    status, reason = await tools.run(
        "draft_review_comment", {"repo": "o/r", "number": 7, "body": "x"}
    )
    assert status == "rejected"
    assert "your own pending review" in reason
    status, _ = await tools.run("discard_draft_review", {"repo": "o/r", "number": 7})
    assert status == "rejected"
    assert github.writes == []


@pytest.mark.anyio
async def test_pr_status_reads(github: Any) -> None:
    github.hit(7)
    github.checks["sha7"] = [{"name": "test", "status": "in_progress", "conclusion": None}]
    status, result = await Tools(github.client()).run("pr_status", {"repo": "o/r", "number": 7})
    assert (status, result["checks"], result["state"]) == ("executed", "pending", "open")


@pytest.mark.anyio
async def test_public_repository_search_is_bounded_and_normalized(github: Any) -> None:
    github.repository_hits = [
        {
            "full_name": "org/agent",
            "html_url": "https://github.com/org/agent",
            "description": "An agent",
            "stargazers_count": 1234,
            "forks_count": 56,
            "language": "Python",
            "topics": ["agents", "llm"],
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-10-19T00:00:00Z",
        }
    ]
    status, result = await Tools(github.client()).run(
        "search_repositories",
        {"query": "agent topic:llm", "min_stars": 100, "sort": "updated", "limit": 5},
    )
    assert status == "executed"
    assert result["count"] == 1
    assert result["repositories"][0]["stars"] == 1234
    assert github.repository_search == {
        "q": "agent topic:llm is:public stars:>=100",
        "sort": "updated",
        "order": "desc",
        "per_page": "5",
        "page": "1",
    }
    assert github.writes == []


@pytest.mark.anyio
async def test_public_repository_search_failure_is_not_an_empty_result(github: Any) -> None:
    github.fail_repository_search = True
    with pytest.raises(GitHubError):
        await Tools(github.client()).run("search_repositories", {"query": "agent"})


@pytest.mark.anyio
async def test_public_repository_search_rejects_incomplete_results(github: Any) -> None:
    github.repository_hits = [{"full_name": "org/partial"}]
    github.incomplete_repository_search = True
    with pytest.raises(GitHubError, match="incomplete repository search result"):
        await Tools(github.client()).run("search_repositories", {"query": "agent"})
    assert github.writes == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    "query",
    ["agent is:private", "agent IS:PRIVATE", "agent visibility:private", "agent -is:public"],
)
async def test_public_repository_search_rejects_visibility_overrides(
    github: Any, query: str
) -> None:
    status, reason = await Tools(github.client()).run("search_repositories", {"query": query})
    assert status == "rejected"
    assert "public only" in reason
    assert github.repository_search == {}


@pytest.mark.anyio
async def test_public_repository_search_validates_bounds(github: Any) -> None:
    status, reason = await Tools(github.client()).run(
        "search_repositories", {"query": "agent", "limit": 31}
    )
    assert status == "rejected"
    assert "limit" in reason
    assert github.repository_search == {}


@pytest.mark.anyio
async def test_history_skips_long_closed_items(github: Any) -> None:
    github.hit(1, state="closed", updated="2026-10-02T00:00:00Z")  # closed 17 days ago
    github.hit(2, state="closed", updated="2026-10-18T00:00:00Z")
    watch = Sensor([], github.client(), lambda: NOW)
    changes, _ = await watch.observe(first=True)
    assert [c.payload["number"] for c in changes] == [2]


@pytest.mark.anyio
async def test_own_review_survives_a_restart_and_a_failed_delete(github: Any) -> None:
    github.hit(7)
    first = Tools(github.client())
    await first.run("draft_review_comment", {"repo": "o/r", "number": 7, "body": "x"})
    again = Tools(github.client())  # a restart: the runtime loads what it saved
    again.load(first.dump())
    status, _ = await again.run("draft_review_comment", {"repo": "o/r", "number": 7, "body": "y"})
    assert status == "executed"
    github.fail_delete = True
    with pytest.raises(GitHubError):
        await again.run("discard_draft_review", {"repo": "o/r", "number": 7})
    github.fail_delete = False
    status, _ = await again.run("discard_draft_review", {"repo": "o/r", "number": 7})
    assert status == "executed"
    assert github.reviews[7] == []


@pytest.mark.anyio
async def test_a_pending_review_past_the_first_page_is_found(github: Any) -> None:
    github.hit(7)
    github.reviews[7] += [
        {"id": i, "state": "COMMENTED", "user": {"login": "alice"}} for i in range(1, 151)
    ]
    github.reviews[7].append({"id": 999, "state": "PENDING", "user": {"login": ME}})
    status, reason = await Tools(github.client()).run(
        "draft_review_comment", {"repo": "o/r", "number": 7, "body": "x"}
    )
    assert (status, "your own pending review" in reason) == ("rejected", True)


@pytest.mark.anyio
async def test_stale_checks_are_not_a_pass(github: Any) -> None:
    github.checks["sha"] = [{"name": "t", "status": "completed", "conclusion": "stale"}]
    assert await github.client().checks("o/r", "sha") == ("pending", ())


@pytest.mark.anyio
async def test_a_failing_check_past_the_first_page_is_seen(github: Any) -> None:
    ok = {"status": "completed", "conclusion": "success"}
    github.checks["sha"] = [{"name": f"j{i}", **ok} for i in range(150)]
    github.checks["sha"].append({"name": "late", "status": "completed", "conclusion": "failure"})
    assert await github.client().checks("o/r", "sha") == ("failing", ("late",))


@pytest.mark.anyio
async def test_an_empty_path_is_refused(github: Any) -> None:
    github.hit(7)
    args = {"repo": "o/r", "number": 7, "body": "x", "path": "", "line": 3}
    status, _ = await Tools(github.client()).run("draft_review_comment", args)
    assert status == "rejected"
    assert github.writes == []


@pytest.mark.anyio
async def test_history_includes_old_open_items_and_forgets_old_closed_ones(github: Any) -> None:
    github.hit(3, updated="2026-08-01T00:00:00Z")  # open, untouched for 79 days
    github.hit(4, state="closed", updated="2026-10-18T00:00:00Z")
    watch = Sensor([], github.client(), lambda: NOW)
    changes, adopt = await watch.observe(first=True)
    adopt()
    assert sorted(c.payload["number"] for c in changes) == [3, 4]
    later = NOW + timedelta(days=8)
    watch.clock = lambda: later
    _, adopt = await watch.observe(first=False)
    adopt()
    assert sorted(watch.items) == ["o/r#3"]


def test_assignee_changes_are_reported_but_unknown_ones_are_not() -> None:
    (change,) = compare(pr(assignees=()), pr(assignees=("bob", ME)), ME, NOW)
    assert change.type == "code.assignees_changed"
    assert (change.payload["added"], change.payload["removed"]) == (["bob", ME], [])
    assert change.payload["assigned_to_me"] is True
    (change,) = compare(pr(assignees=(ME,)), pr(assignees=()), ME, NOW)
    assert (change.payload["removed"], change.payload["assigned_to_me"]) == ([ME], False)
    assert kinds(pr(), pr(assignees=(ME,))) == []  # state saved before #717: unknown, not none
    assert "assignees" not in compare(None, pr(), ME, NOW)[0].payload


def test_a_review_carries_its_text() -> None:
    after = pr(reviews=((1, "alice", "CHANGES_REQUESTED"),), review_text=((1, "x" * 2500),))
    (change,) = compare(pr(), after, ME, NOW)
    assert (len(change.payload["body"]), change.payload["truncated"]) == (2000, True)
    assert change.payload["review_id"] == 1


@pytest.mark.anyio
async def test_assignees_comments_and_line_comments_are_read(github: Any) -> None:
    github.hit(7, assignees=("alice",))
    github.hit(8, pr=False, author="alice")
    watch = Sensor([], github.client(), lambda: NOW)
    changes, adopt = await watch.observe(first=True)
    adopt()
    assert {c.payload["number"]: c.payload["assignees"] for c in changes} == {7: ["alice"], 8: []}

    later = "2026-10-19T09:00:00Z"
    github.comment(8, "old", at="2026-10-19T07:00:00Z")  # before the last view
    github.comment(8, "Can you take this?", at=later)
    github.hit(8, pr=False, author="alice", updated=later, comments=2, assignees=(ME,))
    github.comment(7, "Off by one here.", at=later, line=12)  # moves updated_at, not the count
    github.hit(7, updated=later, assignees=("alice",))
    github.reviews[7].append(
        {"id": 55, "state": "CHANGES_REQUESTED", "user": {"login": "alice"}, "body": "See line 12."}
    )
    changes, adopt = await watch.observe(first=False)
    adopt()
    seen = {(c.payload["number"], c.type): c.payload for c in changes}
    assert sorted(seen) == [
        (7, "code.commented"),
        (7, "code.review_submitted"),
        (8, "code.assignees_changed"),
        (8, "code.commented"),
    ]
    assert seen[(8, "code.assignees_changed")]["added"] == [ME]
    assert [c["body"] for c in seen[(8, "code.commented")]["comments"]] == ["Can you take this?"]
    (line,) = seen[(7, "code.commented")]["comments"]
    assert (line["kind"], line["path"], line["line"], line["review"]) == (
        "review_comment",
        "a.py",
        12,
        55,
    )
    assert seen[(7, "code.review_submitted")]["body"] == "See line 12."
    assert watch.dump()["items"]["o/r#7"]["review_text"] == []


@pytest.mark.anyio
async def test_pr_status_lists_assignees_and_review_text(github: Any) -> None:
    github.hit(7, assignees=(ME,))
    review = {"id": 3, "state": "APPROVED", "user": {"login": "bob"}, "body": "LGTM"}
    github.reviews[7].append(review)
    _, result = await Tools(github.client()).run("pr_status", {"repo": "o/r", "number": 7})
    assert (result["assignees"], result["assigned_to_me"]) == ([ME], True)
    assert result["reviews"] == [
        {"reviewer": "bob", "state": "APPROVED", "body": "LGTM", "truncated": False}
    ]


def test_new_comments_counts_more_than_the_text_kept() -> None:
    shown = [{"id": i} for i in range(20)]
    (change,) = compare(pr(), pr(comments=25), ME, NOW, comments=shown, read=25)
    assert (change.payload["new_comments"], len(change.payload["comments"])) == (25, 20)


@pytest.mark.anyio
async def test_a_failed_comment_read_is_read_again_next_poll(github: Any) -> None:
    github.hit(7)
    watch = Sensor([], github.client(), lambda: NOW)
    _, adopt = await watch.observe(first=True)
    adopt()
    later = "2026-10-19T09:00:00Z"
    github.comment(7, "Off by one here.", at=later, line=12)  # count unchanged
    github.hit(7, updated=later)
    github.fail_comments = True
    github.hit(8, pr=False, updated=later, title="Other")  # other items still go out
    watch.clock = lambda: NOW + timedelta(hours=1)  # the next search starts after #7 moved
    changes, adopt = await watch.observe(first=False)
    adopt()
    assert [(c.payload["number"], c.type) for c in changes] == [(8, "code.issue_updated")]
    assert watch.unread == {"o/r#7": 1}
    github.fail_comments = False
    github.fetched.clear()
    changes, adopt = await watch.observe(first=False)  # #7 is fetched by number
    adopt()
    assert github.fetched == [7]
    assert [c["body"] for c in changes[0].payload["comments"]] == ["Off by one here."]
    assert watch.unread == {}


@pytest.mark.anyio
async def test_a_held_item_that_cannot_be_fetched_never_stops_the_poll(github: Any) -> None:
    github.hit(8, pr=False)
    watch = Sensor([], github.client(), lambda: NOW + timedelta(hours=1))
    watch.since = NOW
    watch.unread = {"o/r#99": 1}  # gone: its fetch is a 404
    # closed long ago: kept only because it is held
    watch.items["o/r#99"] = pr(number=99, state="closed", updated_at="2026-10-01T00:00:00Z")
    github.hit(8, pr=False, updated=(NOW + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    changes, adopt = await watch.observe(first=False)
    adopt()
    assert [c.payload["number"] for c in changes] == [8]  # the poll went on
    for tries in range(3, 5):
        _, adopt = await watch.observe(first=False)
        adopt()
        assert watch.unread == {"o/r#99": tries}
    changes, adopt = await watch.observe(first=False)
    adopt()
    assert watch.unread == {}
    assert [(c.payload["number"], c.payload["unread"]) for c in changes] == [(99, True)]


@pytest.mark.anyio
async def test_line_comments_that_never_read_still_go_out(github: Any) -> None:
    github.hit(7)
    watch = Sensor([], github.client(), lambda: NOW)
    _, adopt = await watch.observe(first=True)
    adopt()
    github.hit(7, updated="2026-10-19T09:00:00Z")  # a line comment: no count
    github.fail_comments = True
    for _ in range(5):
        changes, adopt = await watch.observe(first=False)
        adopt()
    assert [(c.type, c.payload["unread"]) for c in changes] == [("code.commented", True)]


@pytest.mark.anyio
async def test_comments_that_never_read_go_out_as_a_count(github: Any) -> None:
    github.hit(8, pr=False)
    watch = Sensor([], github.client(), lambda: NOW)
    _, adopt = await watch.observe(first=True)
    adopt()
    github.hit(8, pr=False, updated="2026-10-19T09:00:00Z", comments=1)
    github.fail_comments = True
    for _ in range(4):
        changes, adopt = await watch.observe(first=False)
        adopt()
        assert changes == []
    changes, adopt = await watch.observe(first=False)
    adopt()
    assert [(c.type, c.payload["new_comments"]) for c in changes] == [("code.commented", 1)]
    assert "comments" not in changes[0].payload


@pytest.mark.anyio
async def test_the_users_own_comments_are_not_news(github: Any) -> None:
    github.hit(8, pr=False)
    watch = Sensor([], github.client(), lambda: NOW)
    _, adopt = await watch.observe(first=True)
    adopt()
    later = "2026-10-19T09:00:00Z"
    github.comment(8, "I'll look.", at=later, author=ME)
    github.hit(8, pr=False, updated=later, comments=1)
    changes, _ = await watch.observe(first=False)
    assert changes == []


@pytest.mark.anyio
async def test_a_checks_refresh_keeps_a_held_item_held(github: Any) -> None:
    github.hit(7)
    watch = Sensor([], github.client(), lambda: NOW)
    _, adopt = await watch.observe(first=True)
    adopt()
    github.hit(7, updated="2026-10-19T09:00:00Z")  # a line comment
    github.fail_comments = True
    watch.clock = lambda: NOW + timedelta(hours=1)
    _, adopt = await watch.observe(first=False)
    adopt()
    github.hits = []  # the by-number fetch fails (404), the checks refresh runs
    github.checks["sha7"] = [{"name": "t", "status": "completed", "conclusion": "success"}]
    changes, adopt = await watch.observe(first=False)
    adopt()
    assert [c.type for c in changes] == ["code.checks_passed"]
    assert watch.unread == {"o/r#7": 2}
