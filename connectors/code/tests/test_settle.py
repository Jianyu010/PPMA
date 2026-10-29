"""Settling a work item's changes into one report (#1147): pure folding, timing, and the app."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import jsonschema
import pytest
from ppma_bridge.client import ContractClient
from ppma_bridge.sdk import AppRuntime, ManualClock

from ppma_code import replay
from ppma_code.app import CodeApp
from ppma_code.changes import Change
from ppma_code.github import GitHub
from ppma_code.manifest import APP, MANIFEST
from ppma_code.sensor import Sensor
from ppma_code.settle import MAX_ALSO, MAX_HOLD, QUIET, Settler, fold

from .conftest import Repo
from .test_app import ME, FakeAsker, North

T0 = datetime(2026, 10, 22, 9, 0, tzinfo=UTC)
M = timedelta(minutes=1)
URL = "https://github.com/o/r/pull/7"


def pr(type_: str, at: int, *, head: str = "h1", checks: str | None = None, **extra: Any) -> Change:
    payload = {
        # The item's own id (ADR-0046 point 2, #1279): the manifest requires it on every event.
        "id": "o/r#7",
        "repo": "o/r",
        "number": 7,
        "kind": "pr",
        "title": "Add thing",
        "url": URL,
        "state": extra.pop("state", "open"),
        "author": ME,
        "mine": True,
        "assignees": [],
        "assigned_to_me": False,
        "draft": False,
        "head": head,
        "checks": checks,
        **extra,
    }
    return Change(f"{APP}.{type_}", payload, T0 + at * M)


def review(at: int, review_id: int, *, head: str, verdict: str) -> Change:
    return pr(
        "review_submitted",
        at,
        head=head,
        reviewer="github-actions[bot]",
        review="COMMENTED",
        review_id=review_id,
        body=verdict,
        truncated=False,
    )


def comment(at: int, n: int, *, head: str = "h1", checks: str | None = None) -> Change:
    texts = [
        {
            "id": at * 100 + i,
            "kind": "review_comment",
            "author": "bot",
            "created_at": "x",
            "body": "f",
        }
        for i in range(n)
    ]
    return pr("commented", at, head=head, checks=checks, new_comments=n, comments=texts)


def local(type_: str, at: int, sha: str, subject: str, **extra: Any) -> Change:
    payload = {"repo": "PPMA", "worktree": "wt", "branch": "feat/x", "sha": sha, "subject": subject}
    return Change(f"{APP}.{type_}", {**payload, **extra}, T0 + at * M)


def declared(type_: str) -> dict[str, Any]:
    return next(e.payload_schema for e in MANIFEST.emits if e.type == type_)


def test_one_change_is_reported_unchanged() -> None:
    change = pr("checks_failed", 0, checks="failing", failing=["test"])
    assert fold([change]).report is change


def test_a_review_round_is_one_report_with_only_the_newest_of_each_kind() -> None:
    round_ = [
        pr("pr_updated", 0, head="h1", checks="pending"),
        pr("checks_failed", 4, head="h1", checks="failing", failing=["test"]),
        review(5, 1, head="h1", verdict="must-fix: F1"),
        comment(5, 2),
        pr("pr_updated", 8, head="h2", checks="pending"),
        pr("checks_passed", 12, head="h2", checks="passing"),
        review(13, 2, head="h2", verdict="no blocking findings"),
        comment(13, 1, head="h2", checks="passing"),
    ]
    folded = fold(round_)
    report = folded.report
    assert report.type == f"{APP}.review_submitted"
    assert report.payload["body"] == "no blocking findings"
    assert (report.payload["head"], report.payload["checks"]) == ("h2", "passing")
    assert report.occurred_at == T0 + 13 * M
    also = report.payload["also"]
    assert [a["type"] for a in also] == [
        f"{APP}.pr_updated",
        f"{APP}.checks_passed",
        f"{APP}.commented",
    ]
    assert also[2]["new_comments"] == 3
    assert len(also[2]["comments"]) == 3
    assert "head" not in also[0]  # the item's view is the report's
    stale = {(c.type, c.payload.get("head"), c.payload.get("review_id")) for c in folded.dropped}
    assert stale == {
        (f"{APP}.pr_updated", "h1", None),
        (f"{APP}.checks_failed", "h1", None),
        (f"{APP}.review_submitted", "h1", 1),
    }
    jsonschema.validate(report.payload, declared(report.type))


def test_a_merge_names_the_report_and_drops_the_older_update() -> None:
    folded = fold(
        [
            pr("pr_updated", 0, head="h2"),
            pr("checks_passed", 3, head="h2", checks="passing"),
            pr("pr_merged", 5, head="h2", checks="passing", state="merged"),
        ]
    )
    assert folded.report.type == f"{APP}.pr_merged"
    assert [a["type"] for a in folded.report.payload["also"]] == [f"{APP}.checks_passed"]
    assert [c.type for c in folded.dropped] == [f"{APP}.pr_updated"]


def test_a_failure_still_failing_names_the_report() -> None:
    report = fold(
        [
            pr("pr_updated", 0, head="h2"),
            pr("checks_failed", 4, head="h2", checks="failing", failing=["lint"]),
        ]
    ).report
    assert report.type == f"{APP}.checks_failed"
    assert report.payload["failing"] == ["lint"]


def test_local_commits_fold_into_the_newest_with_their_subjects() -> None:
    report = fold(
        [
            local("commit_made", 0, "a1", "first"),
            local("commit_made", 2, "a2", "second"),
            local("branch_switched", 3, "a2", "checkout", **{"from": "main", "to": "feat/x"}),
        ]
    ).report
    assert report.type == f"{APP}.commit_made"
    assert report.payload["sha"] == "a2"
    assert [(a["type"], a["sha"]) for a in report.payload["also"]] == [
        (f"{APP}.commit_made", "a1"),
        (f"{APP}.branch_switched", "a2"),
    ]
    jsonschema.validate(report.payload, declared(report.type))


def test_a_report_over_the_also_cap_says_how_many_it_left_out() -> None:
    changes = [local("commit_made", i, f"a{i}", f"subject {i}") for i in range(26)]
    folded = fold(changes)
    report = folded.report
    assert len(report.payload["also"]) == MAX_ALSO
    assert report.payload["also_omitted"] == 5
    assert [a["sha"] for a in report.payload["also"]] == [f"a{i}" for i in range(5, 25)]
    assert [c.payload["sha"] for c in folded.omitted] == [f"a{i}" for i in range(5)]
    jsonschema.validate(report.payload, declared(report.type))


def test_a_github_report_over_the_cap_counts_its_omitted_too() -> None:
    round_ = [
        pr(
            "review_submitted",
            i,
            reviewer=f"r{i}",
            review="COMMENTED",
            review_id=i,
            body="note",
            truncated=False,
        )
        for i in range(26)
    ]
    report = fold(round_).report
    assert len(report.payload["also"]) == MAX_ALSO
    assert report.payload["also_omitted"] == 5
    jsonschema.validate(report.payload, declared(report.type))


def test_a_fold_within_the_also_cap_leaves_nothing_out() -> None:
    changes = [local("commit_made", i, f"a{i}", f"subject {i}") for i in range(21)]
    folded = fold(changes)
    report = folded.report
    assert len(report.payload["also"]) == MAX_ALSO
    assert "also_omitted" not in report.payload
    assert folded.omitted == ()
    jsonschema.validate(report.payload, declared(report.type))


def test_a_refold_keeps_the_settled_leads_recorded_omissions() -> None:
    settled = fold([local("commit_made", i, f"a{i}", f"subject {i}") for i in range(26)]).report
    assert settled.payload["also_omitted"] == 5
    folded = fold([local("commit_made", 10, "z1", "older"), settled])
    report = folded.report
    assert report.type == f"{APP}.commit_made"
    assert [a["sha"] for a in report.payload["also"]] == ["z1"]
    assert report.payload["also_omitted"] == 5
    assert report.payload["also_omitted_types"] == {f"{APP}.commit_made": 5}
    assert folded.omitted == ()
    jsonschema.validate(report.payload, declared(report.type))


def test_a_settled_non_lead_change_keeps_no_report_keys_and_counts_its_omissions() -> None:
    settled = fold([local("commit_made", i, f"a{i}", f"subject {i}") for i in range(26)]).report
    assert settled.payload["also_omitted"] == 5
    report = fold([settled, local("merged", 30, "m1", "merge main into feat/x")]).report
    assert report.type == f"{APP}.merged"  # a merge out-ranks the settled report
    [item] = report.payload["also"]
    assert item["type"] == f"{APP}.commit_made"
    assert {"also", "also_omitted", "also_omitted_types"}.isdisjoint(item)
    assert report.payload["also_omitted"] == 5
    assert report.payload["also_omitted_types"] == {f"{APP}.commit_made": 5}
    jsonschema.validate(report.payload, declared(report.type))


def test_a_settled_lead_folded_with_a_newer_change_keeps_its_omissions() -> None:
    settled = fold([local("commit_made", i, f"a{i}", f"subject {i}") for i in range(26)]).report
    assert settled.payload["also_omitted"] == 5
    newer = local("branch_switched", 30, "a25", "checkout", **{"from": "main", "to": "feat/y"})
    report = fold([settled, newer]).report
    assert report.type == f"{APP}.commit_made"  # the settled report still out-ranks it
    assert [a["type"] for a in report.payload["also"]] == [f"{APP}.branch_switched"]
    assert report.payload["also_omitted"] == 5
    assert report.payload["also_omitted_types"] == {f"{APP}.commit_made": 5}
    jsonschema.validate(report.payload, declared(report.type))


def test_the_settler_holds_until_quiet_or_too_long_and_lets_urgent_through() -> None:
    settler = Settler()
    settler.add([pr("pr_updated", 0)], T0)
    assert settler.due(T0 + QUIET - M) == []
    settler.add([pr("checks_passed", 14, checks="passing")], T0 + 14 * M)
    assert settler.due(T0 + 14 * M + QUIET - M) == []
    [folded] = settler.due(T0 + 14 * M + QUIET)
    assert folded.report.type == f"{APP}.checks_passed"
    assert settler.held == {}

    busy = Settler()
    for minute in range(0, 61, 5):
        busy.add([pr("pr_updated", minute, head=f"h{minute}")], T0 + minute * M)
        due = busy.due(T0 + minute * M)
        if minute * M < MAX_HOLD:
            assert due == []
    assert due[0].report.payload["head"] == "h60"

    urgent = Settler()
    urgent.add([pr("pr_updated", 0)], T0)
    urgent.add([pr("pr_merged", 1, state="merged")], T0 + M)
    [merged] = urgent.due(T0 + M)
    assert merged.report.type == f"{APP}.pr_merged"


def test_held_changes_survive_a_dump() -> None:
    settler = Settler()
    settler.add([pr("pr_updated", 0), local("commit_made", 1, "a1", "x")], T0)
    again = Settler()
    again.load(settler.dump())
    assert [f.report for f in again.due(T0 + QUIET)] == [f.report for f in settler.due(T0 + QUIET)]


def test_a_change_held_before_the_item_id_still_reports_one() -> None:
    """F3: a change the settler held before #1279 dump names no id; load backfills it, so the
    report still satisfies ``ITEM`` instead of losing the held activity."""
    settler = Settler()
    settler.add([pr("pr_updated", 0)], T0)
    stored = settler.dump()
    for entry in stored.values():
        for change in entry["changes"]:
            del change["payload"]["id"]
    again = Settler()
    again.load(stored)
    [folded] = again.due(T0 + QUIET)
    assert folded.report.payload["id"] == "o/r#7"
    jsonschema.validate(folded.report.payload, declared(folded.report.type))


def build(tmp_path: Path, repos: list[Path], github: GitHub | None, clock: ManualClock) -> Any:
    north = North()
    client = ContractClient(
        "http://127.0.0.1:8765",
        "app-token",
        space="me",
        app=APP,
        transport=httpx.MockTransport(north.reply),
    )
    runtime = AppRuntime(MANIFEST, client, tmp_path / "app.db", clock=clock)
    sensor = Sensor(repos, github, clock.now)
    app = CodeApp(runtime, sensor, None, FakeAsker(), clock, settler=Settler())
    return north, client, runtime, app


@pytest.mark.anyio
async def test_the_app_reports_a_burst_of_commits_once_quiet_even_after_a_restart(
    tmp_path: Path, repo: Repo
) -> None:
    clock = ManualClock(T0)
    repo.commit("init")
    north, client, runtime, app = build(tmp_path, [repo.root], None, clock)
    await app.poll_once()  # the history import
    repo.commit("one")
    clock.advance(M)
    assert await app.poll_once() == 0
    repo.commit("two")
    clock.advance(M)
    assert await app.poll_once() == 0
    await runtime.deliver_outbox()
    assert [m["type"] for m in north.messages.values() if "also" in m["payload"]] == []
    runtime.close()
    await client.aclose()

    north, client, runtime, app = build(tmp_path, [repo.root], None, clock)
    try:
        clock.advance(QUIET)
        assert await app.poll_once() == 1
        await runtime.deliver_outbox()
        [message] = [m for m in north.messages.values() if m["type"].startswith(f"{APP}.")]
        assert message["type"] == f"{APP}.commit_made"
        assert message["payload"]["subject"] == "two"
        assert [a["subject"] for a in message["payload"]["also"]] == ["one"]
        assert await app.poll_once() == 0
    finally:
        runtime.close()
        await client.aclose()


@pytest.mark.anyio
async def test_the_app_reports_an_opened_issue_at_once(tmp_path: Path, github: Any) -> None:
    clock = ManualClock(datetime(2026, 10, 19, 9, 0, tzinfo=UTC))
    north, client, runtime, app = build(tmp_path, [], github.client(), clock)
    try:
        await app.poll_once()  # the history import
        north.messages.clear()
        github.hit(
            8,
            pr=False,
            title="Bug",
            author="alice",
            updated="2026-10-19T09:00:00Z",
            created="2026-10-19T09:00:00Z",
        )
        await app.poll_once()
        await runtime.deliver_outbox()
        assert f"{APP}.issue_opened" in north.types()
    finally:
        runtime.close()
        await client.aclose()


def test_a_comment_review_never_stands_in_for_a_change_request() -> None:
    asks = pr("review_submitted", 0, reviewer="alice", review="CHANGES_REQUESTED", review_id=1)
    notes = pr("review_submitted", 3, reviewer="alice", review="COMMENTED", review_id=2)
    folded = fold([asks, notes])
    assert folded.dropped == ()
    assert folded.report.payload["review"] == "CHANGES_REQUESTED"


def test_the_replay_counts_a_day_before_and_after(tmp_path: Path) -> None:
    def envelope(change: Change) -> dict[str, Any]:
        return {
            "type": change.type,
            "payload": change.payload,
            "occurred_at": change.occurred_at.isoformat().replace("+00:00", "Z"),
        }

    day = [
        pr("pr_updated", 0, head="h1"),
        pr("checks_failed", 4, head="h1", checks="failing", failing=["t"]),
        pr("pr_updated", 6, head="h2"),
        pr("checks_passed", 9, head="h2", checks="passing"),
        pr("pr_merged", 120, head="h2", checks="passing", state="merged"),
        local("commit_made", 1, "a1", "one"),
    ]
    holder = {"type": "app.holder", "payload": {}, "occurred_at": "x"}
    events = [*(envelope(c) for c in day), holder]
    result = replay.replay(replay.changes_of(events))
    assert sum(result.before.values()) == 6
    assert result.after == {
        f"{APP}.checks_passed": 1,
        f"{APP}.pr_merged": 1,
        f"{APP}.commit_made": 1,
    }
    path = tmp_path / "events.json"
    path.write_text(json.dumps(events))
    assert replay.main([str(path), "--asks-per-event", "2"]) == 0


def test_the_replay_counts_what_the_also_cap_left_out() -> None:
    day = [local("commit_made", i, f"a{i}", f"subject {i}") for i in range(26)]
    result = replay.replay(day)
    assert sum(result.before.values()) == 26
    assert sum(result.after.values()) == 1
    assert sum(result.folded.values()) == 20
    assert result.omitted == {f"{APP}.commit_made": 5}
    assert sum(result.folded.values()) + sum(result.omitted.values()) == 25
    text = replay.render(result, asks_per_event=2.62, entries_per_event=0.56)
    assert "| **all** | **26** | **1** | **20** | **5** | **0** | **0** |" in text


def test_the_replay_counts_a_settled_reports_own_omitted() -> None:
    settled = fold([local("commit_made", i, f"a{i}", f"subject {i}") for i in range(26)]).report
    result = replay.replay([settled])
    assert sum(result.before.values()) == 1
    assert result.after == {f"{APP}.commit_made": 1}
    assert sum(result.folded.values()) == MAX_ALSO
    assert result.omitted == {f"{APP}.commit_made": 5}
    counted = sum(result.after.values()) + sum(result.folded.values())
    assert counted + sum(result.omitted.values()) == 26


def test_a_refold_does_not_double_count_a_settled_reports_omitted() -> None:
    settled = fold(
        [
            pr(
                "review_submitted",
                i,
                reviewer=f"r{i}",
                review="COMMENTED",
                review_id=i,
                body="note",
                truncated=False,
            )
            for i in range(26)
        ]
    ).report
    assert settled.payload["also_omitted"] == 5
    more = [
        pr(
            "review_submitted",
            26 + i,
            reviewer=f"s{i}",
            review="COMMENTED",
            review_id=100 + i,
            body="more",
            truncated=False,
        )
        for i in range(25)
    ]
    result = replay.replay([settled, *more])
    assert sum(result.before.values()) == 26
    assert sum(result.after.values()) == 1
    assert result.omitted == {f"{APP}.review_submitted": 5}
    counted = sum(result.after.values()) + sum(result.folded.values())
    assert counted + sum(result.omitted.values()) == 26


def test_the_replay_counts_a_settled_reports_omitted_under_their_own_types() -> None:
    changes = [pr("checks_failed", 0, checks="failing", failing=["t"])] + [
        pr("assignees_changed", i, assignees=[f"u{i}"], added=[f"u{i}"], removed=[])
        for i in range(1, 26)
    ]
    report = fold(changes).report
    assert report.type == f"{APP}.checks_failed"
    assert report.payload["also_omitted"] == 5
    result = replay.replay([report])
    assert result.after == {f"{APP}.checks_failed": 1}
    assert result.omitted == {f"{APP}.assignees_changed": 5}
    text = replay.render(result, asks_per_event=2.62, entries_per_event=0.56)
    line = next(row for row in text.splitlines() if row.startswith("Urgent changes"))
    assert f"{APP}.assignees_changed" in line
    assert f"{APP}.checks_failed" not in line


def test_an_old_settled_report_without_types_counts_under_unknown() -> None:
    settled = fold([local("commit_made", i, f"a{i}", f"subject {i}") for i in range(26)]).report
    old = Change(
        settled.type,
        {k: v for k, v in settled.payload.items() if k != "also_omitted_types"},
        settled.occurred_at,
    )
    assert replay.replay([old]).omitted == {"unknown": 5}
    switched = local("branch_switched", 30, "a25", "checkout", **{"from": "main", "to": "feat/y"})
    report = fold([old, switched]).report
    assert report.payload["also_omitted"] == 5
    assert report.payload["also_omitted_types"] == {"unknown": 5}


def test_render_names_urgent_changes_the_also_cap_left_out() -> None:
    changes = [pr("checks_failed", 0, checks="failing", failing=["t"])] + [
        pr("assignees_changed", i, assignees=[f"u{i}"], added=[f"u{i}"], removed=[])
        for i in range(1, 26)
    ]
    folded = fold(changes)
    assert folded.report.type == f"{APP}.checks_failed"
    assert [c.type for c in folded.omitted] == [f"{APP}.assignees_changed"] * 5
    result = replay.Replay()
    replay._count(result, folded)
    text = replay.render(result, asks_per_event=2.62, entries_per_event=0.56)
    line = next(row for row in text.splitlines() if row.startswith("Urgent changes"))
    assert "Urgent changes dropped: none" in line
    assert f"{APP}.assignees_changed" in line


def test_render_gives_an_omitted_type_that_never_came_in_a_row() -> None:
    settled = fold(
        [
            pr(
                "review_submitted",
                i,
                reviewer=f"r{i}",
                review="COMMENTED",
                review_id=i,
                body="note",
                truncated=False,
            )
            for i in range(26)
        ]
    ).report
    assert settled.payload["also_omitted"] == 5
    assert settled.payload["also_omitted_types"] == {f"{APP}.review_submitted": 5}
    report = Change(
        f"{APP}.checks_passed",
        {
            **pr("checks_passed", 0, checks="passing").payload,
            "also_omitted": settled.payload["also_omitted"],
            "also_omitted_types": settled.payload["also_omitted_types"],
        },
        T0,
    )
    result = replay.replay([report])
    assert result.before == {f"{APP}.checks_passed": 1}
    assert result.omitted == {f"{APP}.review_submitted": 5}
    text = replay.render(result, asks_per_event=2.62, entries_per_event=0.56)
    assert f"| `{APP}.checks_passed` | 1 | 1 | 0 | 0 | 0 | 0 |" in text
    assert f"| `{APP}.review_submitted` | 0 | 0 | 0 | 5 | 0 | 0 |" in text
    assert f"Left out of `also`: `{APP}.review_submitted` 5" in text
    urgent = next(row for row in text.splitlines() if row.startswith("Urgent changes"))
    assert urgent == "Urgent changes dropped: none; left out of `also`: none."
    table = [
        [cell.strip() for cell in row.split("|")[1:-1]]
        for row in text.splitlines()
        if row.startswith("|") and not row.startswith("|---")
    ]
    head, *types, all_ = table
    assert head[0] == "type"
    assert all_[0] == "**all**"
    column = head.index("left out of `also`")
    assert sum(int(row[column]) for row in types) == int(all_[column].strip("*"))


def test_render_shows_an_old_reports_untyped_omissions() -> None:
    settled = fold([local("commit_made", i, f"a{i}", f"subject {i}") for i in range(26)]).report
    old = Change(
        settled.type,
        {k: v for k, v in settled.payload.items() if k != "also_omitted_types"},
        settled.occurred_at,
    )
    result = replay.replay([old])
    assert result.omitted == {"unknown": 5}
    text = replay.render(result, asks_per_event=2.62, entries_per_event=0.56)
    assert f"| `{APP}.commit_made` | 1 | 1 | {MAX_ALSO} | 0 | 0 | 0 |" in text
    assert "| type not recorded | 0 | 0 | 0 | 5 | 0 | 0 |" in text
    assert "Left out of `also`: type not recorded 5" in text


def test_a_failure_on_an_older_head_does_not_name_the_report() -> None:
    folded = fold(
        [
            pr("checks_failed", 0, head="h1", checks="failing", failing=["t"]),
            pr("pr_updated", 5, head="h2", checks="pending"),
        ]
    )
    assert folded.report.type == f"{APP}.pr_updated"
    assert "failing" not in folded.report.payload
    assert [c.type for c in folded.dropped] == [f"{APP}.checks_failed"]


def test_merged_comments_are_accounted_for() -> None:
    folded = fold([comment(0, 1), comment(3, 2), pr("checks_passed", 4, checks="passing")])
    assert len(folded.merged) == 1
    result = replay.Replay()
    replay._count(result, folded)
    assert result.merged == {f"{APP}.commented": 1}
