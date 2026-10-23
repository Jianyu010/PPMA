"""Human-filed issue triage (scripts/ci_issue_triage.py, #1260): the pair, the owner, the ping."""

from __future__ import annotations

import urllib.error
from email.message import Message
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
        on_read: Any = None,
    ) -> None:
        super().__init__("o/r", "t")
        self.labels = list(labels or [])
        self.assignees = list(assignees or [])
        self.comments = comments or []
        self.author = author
        self.author_type = author_type
        self.on_read = on_read
        self.reads = 0
        self.calls: list[tuple[str, str, Any]] = []
        self.pull_request = False
        self.assign_status = 201

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path, body))
        if method == "GET" and path == "/issues/7":
            self.reads += 1
            if self.on_read is not None:
                self.on_read(self, self.reads)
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
        if method == "GET" and path.startswith("/issues/7/comments?"):
            page = int(path.rsplit("&page=", 1)[1]) if "&page=" in path else 1
            return self.comments[(page - 1) * 100 : page * 100]
        if method == "POST" and path.endswith("/assignees") and self.assign_status >= 400:
            raise urllib.error.HTTPError(path, self.assign_status, "bad", Message(), None)
        if method == "POST" and path.endswith("/labels"):
            self.labels += body["labels"]
        if method == "POST" and path.endswith("/assignees"):
            self.assignees += body["assignees"]
        if method == "POST" and path.endswith("/comments"):
            self.comments.append({"id": 99, "body": body["body"], "user": {"login": tri.BOT_LOGIN}})
        if method == "PATCH" and path.startswith("/issues/comments/"):
            wanted = int(path.rsplit("/", 1)[1])
            for comment in self.comments:
                if comment["id"] == wanted:
                    comment["body"] = body["body"]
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


def test_a_reminder_past_the_first_page_is_edited_not_stacked() -> None:
    """A busy issue keeps its marker past comment #100; the search pages for it (#1260 F1)."""
    filler = [{"id": n, "body": f"chatter {n}", "user": {"login": "someone"}} for n in range(100)]
    gh = FakeGitHub(labels=[tri.NO_BOT, tri.REVIEW], assignees=["Jianyu010"])
    gh.comments = [*filler, _reminder("Jianyu010")]
    tri.run(gh, 7, CODEOWNERS)
    # Found on page two, so the unchanged reminder is left as it is and no second one is posted.
    assert not gh.writes()
    assert len([c for c in gh.comments if c["body"].startswith(tri.MARKER)]) == 1


def test_the_reminder_still_lands_when_the_owner_cannot_be_assigned(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A login GitHub refuses to assign must not swallow the ping (#1260 F2, F8)."""
    gh = FakeGitHub()
    gh.assign_status = 422
    out = tri.run(gh, 7, CODEOWNERS)
    assert out.startswith("triaged")
    assert out.endswith("(not assigned)")
    assert "::warning::could not assign Jianyu010" in capsys.readouterr().err
    assert gh.assignees == []
    assert len(gh.comments) == 1
    assert "@Jianyu010" in gh.comments[0]["body"]


@pytest.mark.parametrize("status", [404, 500])
def test_a_real_assignment_failure_still_pages_and_fails_the_run(status: int) -> None:
    """Only 422 is the login's fault; anything else must not pass for a finished triage."""
    gh = FakeGitHub()
    gh.assign_status = status
    with pytest.raises(urllib.error.HTTPError):
        tri.run(gh, 7, CODEOWNERS)
    assert len(gh.comments) == 1
    assert "@Jianyu010" in gh.comments[0]["body"]


def test_an_opt_in_granted_between_the_reads_is_honoured() -> None:
    """A grant landing after the first read wins; the pair is never added beside `agent/ok`."""

    def grant(gh: FakeGitHub, reads: int) -> None:
        if reads == 2:
            gh.labels.append(tri.OPT_IN)

    gh = FakeGitHub(on_read=grant)
    assert tri.run(gh, 7, CODEOWNERS).startswith("skipped")
    assert not gh.writes()
    assert gh.comments == []


def test_an_assignee_set_between_the_reads_is_kept() -> None:
    """Someone taking the issue after the first read is not joined by the CODEOWNERS owner."""

    def claim(gh: FakeGitHub, reads: int) -> None:
        if reads == 2:
            gh.assignees.append("someone-else")

    gh = FakeGitHub(on_read=claim)
    tri.run(gh, 7, CODEOWNERS)
    assert gh.assignees == ["someone-else"]
    assert not [c for c in gh.writes() if c[1].endswith("/assignees")]
    assert "@Jianyu010" in gh.comments[0]["body"]


def test_a_claim_after_the_reminder_search_is_kept() -> None:
    """The search can page through a busy issue; a claim landing in it is not joined (#1260 F7)."""

    def claim(gh: FakeGitHub, reads: int) -> None:
        if reads == 3:
            gh.assignees.append("someone-else")

    gh = FakeGitHub(on_read=claim)
    tri.run(gh, 7, CODEOWNERS)
    assert gh.assignees == ["someone-else"]
    assert not [c for c in gh.writes() if c[1].endswith("/assignees")]
    assert "@Jianyu010" in gh.comments[0]["body"]


def test_a_maintainer_opt_in_is_left_alone() -> None:
    """`agent/ok` is a maintainer's grant; the automation neither contradicts nor revokes it."""
    gh = FakeGitHub(labels=[tri.OPT_IN])
    out = tri.run(gh, 7, CODEOWNERS)
    assert out.startswith("skipped")
    assert not gh.writes()
    assert gh.comments == []


def test_the_api_host_follows_the_workflow_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """The workflow fetches through `GITHUB_API_URL`; the helper matches it (#1260 F4)."""
    monkeypatch.setenv("GITHUB_API_URL", "https://ghe.example/api/v3/")
    assert tri.GitHub("o/r", "t").api == "https://ghe.example/api/v3"
    assert tri.GitHub("o/r", "t", api="https://proxy.example/").api == "https://proxy.example"
