"""The weekly bug→case audit classifies from the merged record and never closes anything."""

from __future__ import annotations

import base64
import json
import re
import urllib.error
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
import yaml  # type: ignore[import-untyped]

import scripts.ci_case_audit as case_audit
from scripts.ci_case_audit import (
    MARKER,
    MISSING_MARKER,
    Api,
    audit,
    classify,
    declaration,
    file_escalations,
    publish_index,
    render,
    run,
    waiver_reason,
)

SINCE = datetime(2026, 10, 23, tzinfo=UTC)
UNTIL = datetime(2026, 10, 30, tzinfo=UTC)
CASE = "tests/scenarios/family/cases/case/case.yaml"
WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/cadence-evidence.yml"


def test_the_audit_job_writes_only_its_report_and_leaves_the_weekly_lane_pinned() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    jobs = cast(dict[str, Any], workflow["jobs"])
    job = jobs["case-audit"]
    # The weekly comment and the escalation issue are the only writes it may make; reading
    # /pulls and /contents in a private repository needs the Pull requests permission.
    assert job["permissions"] == {
        "contents": "read",
        "issues": "write",
        "pull-requests": "read",
    }
    # It must not wait on the Nightly proof: a red Nightly cannot hide a missing case.
    assert "needs" not in job
    fetch = next(step for step in job["steps"] if step.get("name", "").startswith("Fetch"))
    assert "ci_case_audit.py" in fetch["run"]
    assert "--config -" in fetch["run"]  # the token never enters curl's argv
    # There is no checkout: every module the audit imports must be fetched, or the job dies
    # on ModuleNotFoundError before main() can report BLOCKED.
    module = Path(__file__).resolve().parents[2] / "scripts/ci_case_audit.py"
    imports = set(re.findall(r"from scripts\.(\w+) import", module.read_text(encoding="utf-8")))
    assert imports  # the audit does share the gate's grammar
    for name in imports:
        assert f"{name}.py" in fetch["run"], f"{name}.py is imported but never fetched"
    audit_step = next(
        step for step in job["steps"] if "python3 -m scripts.ci_case_audit" in step.get("run", "")
    )
    assert "PYTHONSAFEPATH=1" in audit_step["run"]
    for name in ("weekly", "weekly_fake"):
        assert jobs[name]["needs"] == ["audit", "tier"]
        assert jobs[name]["permissions"] == {"actions": "read", "contents": "read"}


def _labels(*names: str) -> list[dict[str, str]]:
    return [{"name": name} for name in names]


def _bug(
    number: int,
    *,
    closed: str | None = "2026-10-29T10:00:00Z",
    labels: tuple[str, ...] = ("type/bug", "source/user"),
    updated: str = "2026-10-29T11:00:00Z",
) -> dict[str, Any]:
    return {
        "number": number,
        "title": f"bug {number}",
        "html_url": f"https://github.com/o/r/issues/{number}",
        "state": "closed" if closed else "open",
        "closed_at": closed,
        "updated_at": updated,
        "labels": _labels(*labels),
    }


def _timeline(pr: int | None = None, *, closed: str | None = None) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    if pr is not None:
        events.append(
            {"event": "cross-referenced", "source": {"issue": {"number": pr, "pull_request": {}}}}
        )
    if closed is not None:
        events.append({"event": "closed", "created_at": closed})
    return events


def _pr(
    number: int,
    body: str = "Fixes #5",
    *,
    author: str = "alice",
    merged: str | None = "2026-10-29T09:00:00Z",
    title: str = "Fix it",
) -> dict[str, Any]:
    return {
        "number": number,
        "title": title,
        "body": body,
        "merged_at": merged,
        "merge_commit_sha": "c" * 40,
        "user": {"login": author},
        "html_url": f"https://github.com/o/r/pull/{number}",
    }


class FakeGitHub:
    """Routes the handful of REST reads and writes the audit uses; records every call."""

    def __init__(
        self,
        *,
        issues: list[dict[str, Any]] | None = None,
        timelines: dict[int, list[dict[str, Any]]] | None = None,
        pulls: dict[int, dict[str, Any]] | None = None,
        files: dict[int, list[dict[str, Any]]] | None = None,
        reviews: dict[int, list[dict[str, Any]]] | None = None,
        index_state: str = "open",
        index_comments: list[dict[str, Any]] | None = None,
        open_issues: list[dict[str, Any]] | None = None,
        contents: dict[str, str] | None = None,
    ) -> None:
        self.repo = "o/r"
        self.issues = issues or []
        self.timelines = timelines or {}
        self.pulls = pulls or {}
        self.files = files or {}
        self.reviews = reviews or {}
        self.contents = contents or {}
        self.index_state = index_state
        self.comments = [dict(item) for item in index_comments or []]
        self.open_issues = [dict(item) for item in open_issues or []]
        self.calls: list[tuple[str, str, Any]] = []
        self.writes: list[tuple[str, str, Any]] = []
        self._next = 500

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path, body))
        if method == "GET":
            return self._get(path)
        self.writes.append((method, path, body))
        return self._write(method, path, body)

    def _get(self, path: str) -> Any:
        if path.startswith("/issues?state=all"):
            return self.issues
        if path.startswith("/issues?state=open"):
            return self.open_issues
        match = re.fullmatch(r"/issues/(\d+)/timeline\?.*", path)
        if match:
            return self.timelines.get(int(match.group(1)), [])
        match = re.fullmatch(r"/issues/(\d+)/comments\?.*", path)
        if match:
            return self.comments
        match = re.fullmatch(r"/issues/(\d+)", path)
        if match:
            return {"number": int(match.group(1)), "state": self.index_state}
        match = re.fullmatch(r"/pulls/(\d+)/files\?.*", path)
        if match:
            return self.files.get(int(match.group(1)), [])
        match = re.fullmatch(r"/pulls/(\d+)/reviews\?.*", path)
        if match:
            return self.reviews.get(int(match.group(1)), [])
        match = re.fullmatch(r"/pulls/(\d+)", path)
        if match:
            return self.pulls[int(match.group(1))]
        match = re.fullmatch(r"/contents/(.+?)\?ref=.*", path)
        if match:
            text = self.contents.get(match.group(1))
            if text is None:
                raise urllib.error.HTTPError(path, 404, "Not Found", None, None)  # type: ignore[arg-type]
            return {"content": base64.b64encode(text.encode()).decode()}
        raise AssertionError(path)

    def _write(self, method: str, path: str, body: Any) -> Any:
        self._next += 1
        if method == "POST" and re.fullmatch(r"/issues/\d+/comments", path):
            comment = {"id": self._next, "body": body["body"]}
            self.comments.append(comment)
            return comment
        if method == "PATCH" and re.fullmatch(r"/issues/comments/\d+", path):
            comment_id = int(path.rsplit("/", 1)[1])
            for item in self.comments:
                if item["id"] == comment_id:
                    item["body"] = body["body"]
                    return item
            raise AssertionError(path)
        if method == "PATCH" and re.fullmatch(r"/issues/\d+", path):
            self.index_state = body["state"]
            return {"state": self.index_state}
        if method == "POST" and path == "/issues":
            issue = {
                "number": self._next,
                "state": "open",
                "body": body["body"],
                "labels": _labels(*body["labels"]),
            }
            self.open_issues.append(issue)
            return issue
        raise AssertionError((method, path, body))


def _audit(gh: FakeGitHub) -> dict[str, Any]:
    return audit(cast(Api, gh), since=SINCE, until=UNTIL, week="2026-10-30")


def _one_bug(
    *,
    body: str = "Fixes #5\n\nUse cases: added family/case",
    files: list[dict[str, Any]] | None = None,
    reviews: list[dict[str, Any]] | None = None,
    pr: dict[str, Any] | None = None,
    contents: dict[str, str] | None = None,
) -> dict[str, Any]:
    gh = FakeGitHub(
        issues=[_bug(5)],
        timelines={5: _timeline(11)},
        pulls={11: pr or _pr(11, body)},
        files={11: files if files is not None else [{"filename": CASE, "status": "added"}]},
        reviews={11: reviews or []},
        contents=contents,
    )
    return cast(dict[str, Any], _audit(gh)["entries"][0])


def test_declaration_requires_exactly_one_explicit_use_cases_line() -> None:
    assert declaration("Use cases: added family/case") == ("added", "family/case")
    assert declaration("use cases: updated family/case") == ("updated", "family/case")
    assert declaration("Use cases: not needed, because docs only") == ("not needed", "docs only")
    assert declaration("Use cases: added a\nUse cases: added b") is None
    assert declaration("no declaration here") is None
    assert declaration("Use cases: something else") is None


def test_waiver_reason_uses_the_gates_placeholder_rules() -> None:
    assert waiver_reason("the parser already covers this path") == (
        "the parser already covers this path"
    )
    assert waiver_reason("TODO") is None
    assert waiver_reason("<reason>") is None
    assert waiver_reason("short") is None


@pytest.mark.parametrize(
    ("files", "exclusion"),
    [
        ([{"filename": "docs/guide.md", "status": "modified"}], "docs-only"),
        (
            [
                {"filename": "uv.lock", "status": "modified"},
                {"filename": "pyproject.toml", "status": "modified"},
            ],
            "dependency-bump",
        ),
    ],
)
def test_docs_and_dependency_fixes_are_recorded_exclusions(
    files: list[dict[str, Any]], exclusion: str
) -> None:
    entry = classify(_pr(11), files, [], issue_number=5)
    assert entry["classification"] == "excluded"
    assert entry["exclusion"] == exclusion


def test_a_revert_is_an_exclusion_not_a_missing_case() -> None:
    entry = classify(
        _pr(11, title='Revert "Fix parser"'),
        [{"filename": "src/parser.py", "status": "modified"}],
        [],
        issue_number=5,
    )
    assert entry["classification"] == "excluded"
    assert entry["exclusion"] == "revert"


def test_declared_added_case_matches_the_tree() -> None:
    entry = _one_bug()
    assert entry["classification"] == "added"
    assert entry["case"] == "family/case"
    assert entry["pr"] == 11


def test_widened_case_counts_as_updated() -> None:
    entry = _one_bug(files=[{"filename": CASE, "status": "modified"}])
    assert entry["classification"] == "updated"
    assert entry["case"] == "family/case"


def test_a_claim_without_a_tree_change_is_missing() -> None:
    entry = _one_bug(files=[{"filename": "src/parser.py", "status": "modified"}])
    assert entry["classification"] == "missing"
    assert "changes no file under tests/scenarios" in entry["reason"]


@pytest.mark.parametrize(
    "filename",
    [
        "tests/scenarios/family/scenario.yaml",
        "tests/scenarios/family/README.md",
        "tests/scenarios/family/cases/case/fixtures/notes.md",
    ],
)
def test_a_scenario_file_or_undeclared_fixture_is_not_a_regression_case(filename: str) -> None:
    # Scenario metadata and stray files prove nothing: only a case.yaml or a fixture the
    # merged case.yaml declares counts, exactly as the merge gate decides (#2104).
    entry = _one_bug(files=[{"filename": filename, "status": "modified"}])
    assert entry["classification"] == "missing"


def test_a_fixture_the_case_declares_widens_the_case() -> None:
    entry = _one_bug(
        files=[
            {"filename": "tests/scenarios/family/cases/case/fixtures/extra.json", "status": "added"}
        ],
        contents={
            "tests/scenarios/family/cases/case/case.yaml": "fixtures:\n  - fixtures/extra.json\n"
        },
    )
    assert entry["classification"] == "updated"
    assert entry["case"] == "family/case"


def test_the_window_continues_from_the_previous_published_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prior = {
        "id": 900,
        "body": (
            f"{MARKER}2026-10-23 -->\n## Bug → regression case audit (2026-10-23)\n\n"
            "Window: `2026-10-16T00:00:00+00:00` → `2026-10-23T00:00:00+00:00`. "
            "Report-only; this audit never blocks a merge."
        ),
    }
    gh = FakeGitHub(index_comments=[prior])

    class Stub:
        def __init__(self, repo: str, token: str) -> None:
            self.repo = repo

        def call(self, method: str, path: str, body: Any = None) -> Any:
            return gh.call(method, path, body)

    monkeypatch.setattr(case_audit, "GitHub", Stub)
    out = tmp_path / "audit.json"
    code = case_audit.main(
        [
            "--repo",
            "o/r",
            "--token",
            "t",
            "--until",
            "2026-10-30T00:00:00Z",
            "--out",
            str(out),
            "--dry-run",
        ]
    )
    record = json.loads(out.read_text(encoding="utf-8"))
    assert code == 0
    # Not `until - 7 days`: a drifted start must not leave a gap or re-audit a covered day.
    assert record["since"] == "2026-10-23T00:00:00+00:00"


def test_an_explicit_since_overrides_the_previous_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gh = FakeGitHub()

    class Stub:
        def __init__(self, repo: str, token: str) -> None:
            self.repo = repo

        def call(self, method: str, path: str, body: Any = None) -> Any:
            return gh.call(method, path, body)

    monkeypatch.setattr(case_audit, "GitHub", Stub)
    out = tmp_path / "audit.json"
    code = case_audit.main(
        [
            "--repo",
            "o/r",
            "--token",
            "t",
            "--since",
            "2026-10-20T00:00:00Z",
            "--until",
            "2026-10-30T00:00:00Z",
            "--out",
            str(out),
            "--dry-run",
        ]
    )
    record = json.loads(out.read_text(encoding="utf-8"))
    assert code == 0
    assert record["since"] == "2026-10-20T00:00:00+00:00"
    assert not any("comments" in path for _, path, _ in gh.calls)


def test_a_waiver_needs_an_approved_maintainer_review() -> None:
    body = "Fixes #5\n\nUse cases: not needed, because the parser already covers this path"
    entry = _one_bug(
        body=body,
        files=[{"filename": "src/parser.py", "status": "modified"}],
        reviews=[
            {
                "state": "APPROVED",
                "user": {"login": "maintainer"},
                "author_association": "MEMBER",
            }
        ],
    )
    assert entry["classification"] == "waiver"
    assert entry["waiver"] == {
        "reason": "the parser already covers this path",
        "approved_by": "maintainer",
    }


@pytest.mark.parametrize(
    "reviews",
    [
        [{"state": "APPROVED", "user": {"login": "alice"}, "author_association": "MEMBER"}],
        [{"state": "APPROVED", "user": {"login": "fan"}, "author_association": "CONTRIBUTOR"}],
        [{"state": "COMMENTED", "user": {"login": "maintainer"}, "author_association": "OWNER"}],
    ],
)
def test_self_or_non_maintainer_approval_is_not_a_waiver(reviews: list[dict[str, Any]]) -> None:
    entry = _one_bug(
        body="Fixes #5\n\nUse cases: not needed, because the parser already covers this path",
        files=[{"filename": "src/parser.py", "status": "modified"}],
        reviews=reviews,
    )
    assert entry["classification"] == "missing"
    assert entry["reason"] == "a waiver needs a maintainer's approving review"


def test_audit_counts_only_in_scope_bugs_closed_in_the_window() -> None:
    gh = FakeGitHub(
        issues=[
            {"number": 99, "pull_request": {}, "labels": _labels("type/bug", "source/user")},
            _bug(5, updated="2026-10-30T08:00:00Z"),
            _bug(6, closed="2026-10-01T10:00:00Z", updated="2026-10-01T10:00:00Z"),
            _bug(7, labels=("type/bug", "priority/high"), updated="2026-10-28T10:00:00Z"),
            _bug(8, closed=None, updated="2026-10-27T10:00:00Z"),
        ],
        timelines={5: _timeline(11), 8: _timeline(12, closed="2026-10-27T12:00:00Z")},
        pulls={
            11: _pr(11, "Fixes #5\n\nUse cases: added family/case"),
            12: _pr(12, "Fixes #8\n\nUse cases: added family/case"),
        },
        files={
            11: [{"filename": CASE, "status": "added"}],
            12: [{"filename": CASE, "status": "added"}],
        },
    )
    record = _audit(gh)
    assert [item["issue"] for item in record["entries"]] == [5, 8]
    assert record["counts"]["added"] == 2
    assert record["state"] == "OK"


def test_a_bug_with_only_an_unmerged_pull_is_not_yet_merged() -> None:
    gh = FakeGitHub(
        issues=[_bug(5)],
        timelines={5: _timeline(11)},
        pulls={11: _pr(11, "Fixes #5", merged=None)},
    )
    entry = _audit(gh)["entries"][0]
    assert entry["classification"] == "not-yet-merged"
    assert entry["pr"] is None


def test_render_links_the_bug_pr_and_case_with_counts() -> None:
    text = render(
        _audit(
            FakeGitHub(
                issues=[_bug(5)],
                timelines={5: _timeline(11)},
                pulls={11: _pr(11, "Fixes #5\n\nUse cases: added family/case")},
                files={11: [{"filename": CASE, "status": "added"}]},
            )
        )
    )
    assert text.startswith(f"{MARKER}2026-10-30 -->")
    assert "[#5](https://github.com/o/r/issues/5)" in text
    assert "[#11](https://github.com/o/r/pull/11)" in text
    assert "`family/case`" in text
    assert "Counts: added 1" in text


def test_index_comment_is_one_per_week_and_never_closes_the_index() -> None:
    gh = FakeGitHub(index_state="closed")
    record = {
        "week": "2026-10-30",
        "since": "a",
        "until": "b",
        "entries": [],
        "counts": {
            "added": 0,
            "updated": 0,
            "waiver": 0,
            "missing": 0,
            "not-yet-merged": 0,
            "excluded": 0,
        },
    }
    first = publish_index(cast(Api, gh), record, index_issue=1370, dry_run=False)
    assert gh.index_state == "open"
    assert any("reopened" in action for action in first)
    assert len(gh.comments) == 1
    second = publish_index(cast(Api, gh), record, index_issue=1370, dry_run=False)
    assert len(gh.comments) == 1
    assert any("updated" in action for action in second)
    assert all(
        body is None or body.get("state") != "closed"
        for _, _, body in gh.writes
        if isinstance(body, dict)
    )


def _missing(closed: str, merged: str = "2026-10-24T00:00:00+00:00") -> dict[str, Any]:
    return {
        "issue": 5,
        "pr": 11,
        "classification": "missing",
        "closed_at": closed,
        "merged_at": merged,
    }


def _record(entries: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "since": "2026-10-23T00:00:00+00:00",
        "until": "2026-10-30T00:00:00+00:00",
        "entries": entries,
    }


def test_a_missing_case_escalates_once_after_fourteen_days() -> None:
    now = datetime(2026, 10, 30, tzinfo=UTC)
    gh = FakeGitHub()
    record = _record([_missing("2026-10-01T00:00:00+00:00")])
    actions = file_escalations(cast(Api, gh), record, now=now, dry_run=False)
    assert actions == ["opened #501"]
    assert gh.open_issues[0]["labels"] == _labels("source/weekly", "status/needs-info")
    created = gh.open_issues[0]["body"]
    assert created.startswith(f"{MISSING_MARKER}5 -->")
    again = file_escalations(cast(Api, gh), record, now=now, dry_run=False)
    assert again == ["commented on #501"]
    assert len(gh.open_issues) == 1


def test_a_recent_missing_case_is_not_escalated() -> None:
    now = datetime(2026, 10, 30, tzinfo=UTC)
    gh = FakeGitHub()
    record = _record([_missing("2026-10-25T00:00:00+00:00")])
    assert file_escalations(cast(Api, gh), record, now=now, dry_run=False) == []
    assert gh.writes == []


def test_a_fix_merged_before_the_window_is_not_escalated() -> None:
    # A stale sweep closing an old bug must not file a case issue for a fix that predates the rule.
    now = datetime(2026, 10, 30, tzinfo=UTC)
    gh = FakeGitHub()
    record = _record([_missing("2026-10-01T00:00:00+00:00", merged="2026-06-01T00:00:00+00:00")])
    assert file_escalations(cast(Api, gh), record, now=now, dry_run=False) == []
    assert gh.writes == []


def test_dry_run_reports_a_plan_and_writes_nothing() -> None:
    gh = FakeGitHub(
        issues=[_bug(5)],
        timelines={5: _timeline(11)},
        pulls={11: _pr(11, "Fixes #5\n\nUse cases: added family/case")},
        files={11: [{"filename": CASE, "status": "added"}]},
    )
    record = run(cast(Api, gh), since=SINCE, until=UNTIL, week="2026-10-30", dry_run=True)
    assert gh.writes == []
    assert record["state"] == "OK"
    assert any("would publish" in action for action in record["actions"])


def test_an_api_failure_is_blocked_not_an_empty_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Boom:
        def __init__(self, repo: str, token: str) -> None:
            self.repo = repo

        def call(self, method: str, path: str, body: Any = None) -> Any:
            raise ValueError("rate limited")

    monkeypatch.setattr(case_audit, "GitHub", Boom)
    out = tmp_path / "audit.json"
    code = case_audit.main(
        [
            "--repo",
            "o/r",
            "--token",
            "t",
            "--since",
            "2026-10-23T00:00:00Z",
            "--until",
            "2026-10-30T00:00:00Z",
            "--out",
            str(out),
        ]
    )
    record = json.loads(out.read_text(encoding="utf-8"))
    assert code == 1
    assert record["state"] == "BLOCKED"
    assert "rate limited" in record["reason"]
    assert record["entries"] == []
