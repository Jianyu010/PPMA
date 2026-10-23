"""Human-filed issue triage (scripts/ci_issue_triage.py, #1260): the pair, the owner, the ping."""

from __future__ import annotations

from typing import Any

import pytest

from scripts import ci_issue_triage as tri

CODEOWNERS = "# default\n* @Jianyu010\n"


class FakeGitHub(tri.GitHub):
    """Serves one issue and records the writes."""

    def __init__(
        self,
        labels: list[str] | None = None,
        assignees: list[str] | None = None,
        comments: list[dict[str, Any]] | None = None,
        author: str = "lh913137941",
        author_type: str = "User",
    ) -> None:
        super().__init__("o/r", "t")
        self.labels = list(labels or [])
        self.assignees = list(assignees or [])
        self.comments = comments or []
        self.author = author
        self.author_type = author_type
        self.calls: list[tuple[str, str, Any]] = []
        self.pull_request = False

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path, body))
        if method == "GET" and path == "/issues/7":
            issue: dict[str, Any] = {
                "number": 7,
                "title": "A person's issue",
                "body": "Please look",
                "user": {"login": self.author, "type": self.author_type},
                "labels": [{"name": n} for n in self.labels],
                "assignees": [{"login": a} for a in self.assignees],
            }
            if self.pull_request:
                issue["pull_request"] = {"url": "u"}
            return issue
        if method == "GET" and path.endswith("/comments?per_page=100"):
            return self.comments
        if method == "POST" and path.endswith("/labels"):
            self.labels += body["labels"]
        if method == "POST" and path.endswith("/assignees"):
            self.assignees += body["assignees"]
        if method == "POST" and path.endswith("/comments"):
            self.comments.append({"id": 99, "body": body["body"], "user": {"login": tri.BOT_LOGIN}})
        if method == "PATCH" and path.startswith("/issues/comments/"):
            self.comments[0]["body"] = body["body"]
        return None

    def writes(self) -> list[tuple[str, str, Any]]:
        return [c for c in self.calls if c[0] != "GET"]


def _reminder(*owners: str) -> dict[str, Any]:
    return {"id": 99, "body": tri.comment_body(list(owners)), "user": {"login": tri.BOT_LOGIN}}


def test_a_human_issue_gets_both_labels_one_owner_and_one_mention() -> None:
    gh = FakeGitHub()
    out = tri.run(gh, 7, CODEOWNERS)
    assert out.startswith("triaged")
    assert gh.labels == [tri.NO_BOT, tri.REVIEW]
    # One call applies the pair, so it can never be half applied.
    assert [c for c in gh.writes() if c[1].endswith("/labels")] == [
        ("POST", "/issues/7/labels", {"labels": [tri.NO_BOT, tri.REVIEW]})
    ]
    assert gh.assignees == ["Jianyu010"]
    assert len(gh.comments) == 1
    assert gh.comments[0]["body"].startswith(tri.MARKER)
    assert "@Jianyu010" in gh.comments[0]["body"]


@pytest.mark.parametrize(
    ("author", "author_type"),
    [("dependabot[bot]", "Bot"), ("opencode", "Bot"), ("some-bot", "Bot")],
)
def test_a_bot_authored_issue_is_left_alone(author: str, author_type: str) -> None:
    gh = FakeGitHub(author=author, author_type=author_type)
    assert tri.run(gh, 7, CODEOWNERS).startswith("skipped")
    assert not gh.writes()


def test_a_pull_request_payload_is_skipped() -> None:
    gh = FakeGitHub()
    gh.pull_request = True
    assert tri.run(gh, 7, CODEOWNERS).startswith("skipped")
    assert not gh.writes()


@pytest.mark.parametrize(
    ("existing", "missing"), [(tri.NO_BOT, tri.REVIEW), (tri.REVIEW, tri.NO_BOT)]
)
def test_the_pair_is_repaired_never_applied_alone(existing: str, missing: str) -> None:
    gh = FakeGitHub(labels=[existing])
    tri.run(gh, 7, CODEOWNERS)
    assert gh.labels == [existing, missing]
    assert [c[2] for c in gh.writes() if c[1].endswith("/labels")] == [{"labels": [missing]}]


def test_a_rerun_changes_nothing() -> None:
    gh = FakeGitHub(
        labels=[tri.NO_BOT, tri.REVIEW],
        assignees=["Jianyu010"],
        comments=[_reminder("Jianyu010")],
    )
    assert tri.run(gh, 7, CODEOWNERS).startswith("triaged")
    assert not gh.writes()


def test_a_stale_reminder_is_edited_not_stacked() -> None:
    stale = {"id": 99, "body": f"{tri.MARKER}\nold text", "user": {"login": tri.BOT_LOGIN}}
    gh = FakeGitHub(labels=[tri.NO_BOT, tri.REVIEW], assignees=["Jianyu010"], comments=[stale])
    tri.run(gh, 7, CODEOWNERS)
    assert [c[1] for c in gh.writes()] == ["/issues/comments/99"]
    assert len(gh.comments) == 1
    assert "@Jianyu010" in gh.comments[0]["body"]


def test_a_look_alike_comment_by_a_person_is_not_the_bots() -> None:
    look_alike = {"id": 5, "body": tri.comment_body(["Jianyu010"]), "user": {"login": "someone"}}
    gh = FakeGitHub(labels=[tri.NO_BOT, tri.REVIEW], assignees=["Jianyu010"], comments=[look_alike])
    tri.run(gh, 7, CODEOWNERS)
    assert ("POST", "/issues/7/comments") in [(m, p) for m, p, _ in gh.writes()]
    assert len(gh.comments) == 2


def test_an_issue_someone_already_works_on_keeps_its_assignee() -> None:
    gh = FakeGitHub(assignees=["someone-else"])
    tri.run(gh, 7, CODEOWNERS)
    assert gh.assignees == ["someone-else"]
    assert not [c for c in gh.writes() if c[1].endswith("/assignees")]
    assert "@Jianyu010" in gh.comments[0]["body"]


def test_only_a_catch_all_rule_speaks_for_an_issue_and_the_last_one_wins() -> None:
    text = (
        "# owners\n"
        "/docs/ @docs-owner\n"
        "*.md @markdown-owner\n"
        "* @first @org/team\n"
        "* @Jianyu010 @second # the live rule\n"
    )
    assert tri.issue_owners(text) == ["Jianyu010", "second"]


def test_no_catch_all_owner_fails_loudly_after_the_pair_is_applied() -> None:
    gh = FakeGitHub()
    with pytest.raises(RuntimeError, match="CODEOWNERS"):
        tri.run(gh, 7, "/docs/ @docs-owner\n")
    assert gh.labels == [tri.NO_BOT, tri.REVIEW]
    assert not gh.comments
