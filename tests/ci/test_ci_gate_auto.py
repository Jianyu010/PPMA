"""The automatic route to a green merge-gate (scripts/ci_gate.py, ADR-0021 Amendment 3, #440)."""

from __future__ import annotations

import base64
import http.client
import json
import time
import urllib.error
import urllib.request
import zlib
from email.message import Message
from typing import Any

import pytest

from scripts import ci_gate
from scripts.ci_gate import (
    AUTO_SUCCESS,
    BASE_CHANGED,
    CHANGED,
    HOLD,
    HUMAN_SUCCESS,
    LABEL,
    NON_DEFAULT,
    REVIEW_AUTHOR,
    REVIEW_CLEAN,
    SWEEP_SLOT_S,
    UNCHECKED,
    BudgetSpent,
    GitHub,
    auto,
    auto_for_sha,
    finish,
    guard,
    sweep,
    verdict,
)

SHA = "a" * 40
OLD = "b" * 40
REQUIRED = ["check", "hygiene"]
GREEN = [
    {"name": "check", "status": "completed", "conclusion": "success", "started_at": "1"},
    {"name": "hygiene", "status": "completed", "conclusion": "success", "started_at": "1"},
]
RUN = {
    "event": "pull_request_target",
    "head_sha": SHA,
    "conclusion": "success",
    "run_started_at": "2026-10-17T08:00:00Z",
    "updated_at": "2026-10-17T08:10:00Z",
}


def _review(
    sha: str = SHA,
    clean: bool = True,
    at: str = "2026-10-17T08:05:00Z",
    author: str = REVIEW_AUTHOR,
) -> dict[str, Any]:
    verdict = REVIEW_CLEAN if clean else "**Verdict: ⛔ 1 blocking finding(s):** F1."
    body = f"### OpenCode review\n\n{verdict}\n\n<!-- opencode-review:sha={sha} -->"
    return {"user": {"login": author}, "body": body, "submitted_at": at}


def _findings_review(*open_ids: str, closed_ids: tuple[str, ...] = ()) -> dict[str, Any]:
    review = _review()
    findings = [{"id": fid, "status": "open"} for fid in open_ids]
    findings += [{"id": fid, "status": "answered"} for fid in closed_ids]
    state = base64.b64encode(zlib.compress(json.dumps({"findings": findings}).encode())).decode()
    review["body"] += f"\n<!-- opencode-review:state={state} -->"
    return review


def _thread(
    fid: str,
    *,
    resolved: bool = False,
    author: str = "github-actions[bot]",
    replies: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    return {
        "resolved": resolved,
        "author": author,
        "body": f"Finding <!-- opencode-review:finding={fid} -->",
        "replies": replies or [],
    }


def _comment(body: str, *, author: str = "dev", at: str = "2026-10-17T08:06:00Z") -> dict[str, Any]:
    return {"body": body, "user": {"login": author}, "created_at": at}


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """The re-judge pause (and the mergeable wait) take no real time in tests."""
    monkeypatch.setattr(time, "sleep", lambda _s: None)


class FakeGitHub(GitHub):
    """Canned PR state for the automatic route; records statuses."""

    def __init__(self) -> None:
        super().__init__("o/r", "t")
        self.pr: dict[str, Any] = {
            "number": 7,
            "created_at": "2026-10-15T00:00:00Z",
            "state": "open",
            "draft": False,
            "mergeable": True,
            "labels": [],
            "head": {"sha": SHA},
            "base": {"sha": OLD},
            "user": {"login": "dev"},
        }
        self.changed = ["src/ppma/core/x.py"]
        self.runs: list[dict[str, Any]] = list(GREEN)  # a queued run has no conclusion
        self.review_list = [_review()]
        self.produced: list[dict[str, Any]] = [dict(RUN)]
        self.thread_list: list[dict[str, Any]] = []
        self.discussion_list: list[dict[str, Any]] = []
        self.heads = [7]
        self.posted: list[tuple[str, str, str]] = []
        self.base_changed = ""
        self.gates: dict[str, str] = {}
        self.waits: list[bool] = []
        self.reads = 0
        self.retarget_to = ""
        self.later: dict[str, Any] = {}
        self.roles = {"owner": "admin"}
        self.labeler = "owner"
        self.recovers_after = 0
        self.reruns: list[str] = []
        self.later_from = 2  # 1 the judged read, 2 the read before the write, 3 the one after it

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if method == "GET" and path.startswith("/pulls?state=closed"):
            return []  # no newly merged PRs in these otherwise unrelated gate fixtures
        if path.startswith("/statuses/"):
            self.posted.append(
                (path.removeprefix("/statuses/"), body["state"], body["description"])
            )
        if path.endswith("/rerun"):
            self.reruns.append(path)
        return None

    def pull(self, number: int, wait: bool = True) -> dict[str, Any]:
        self.waits.append(wait)
        self.reads += 1
        if self.retarget_to and self.reads > 1:  # retargeted after the first read
            return {**self.pr, "base": {**self.pr["base"], "ref": self.retarget_to}}
        if self.recovers_after and self.reads >= self.recovers_after + 2:
            return self.pr  # GitHub finished recomputing
        if self.later and self.reads >= self.later_from:  # changed after an earlier read
            return {**self.pr, **self.later}
        return self.pr

    def files(self, number: int) -> list[str]:
        return self.changed

    def check_runs(self, sha: str) -> list[dict[str, Any]]:
        return self.runs

    def reviews(self, number: int) -> list[dict[str, Any]]:
        return self.review_list

    def review_runs(self, sha: str) -> list[dict[str, Any]]:
        return self.produced

    def threads(self, number: int) -> list[dict[str, Any]]:
        return self.thread_list

    def issue_comments(self, number: int, since: str) -> list[dict[str, Any]]:
        return self.discussion_list

    def open_pulls_with_head(self, sha: str, fresh: bool = False) -> list[int]:
        return self.heads

    def base_changed_at(self, number: int) -> str:
        return self.base_changed

    def labeled_by(self, number: int) -> str:
        return self.labeler

    def role(self, user: str) -> str:
        return self.roles.get(user, "none")

    def open_pulls(self) -> list[dict[str, Any]]:
        return [self.pr]

    def gate_description(self, sha: str) -> str:
        return self.gates.get(sha, "")

    def merger_note(self, sha: str) -> bool:
        return False  # the note and the verdict are separate reads; see test_ci_gate.py


def _state(gh: FakeGitHub) -> str:
    auto(gh, 7, REQUIRED, "run")
    assert len(gh.posted) <= 1
    return gh.posted[0][1] if gh.posted else "none"


def _reason(gh: FakeGitHub) -> str:
    auto(gh, 7, REQUIRED, "run")
    return gh.posted[-1][2]


def test_green_tier1_and_a_clean_review_of_the_head_pass_the_gate() -> None:
    gh = FakeGitHub()
    assert _state(gh) == "success"
    assert gh.posted[0][0] == SHA


def test_a_review_of_an_older_head_or_none_keeps_it_pending() -> None:
    gh = FakeGitHub()
    gh.review_list = [_review(sha=OLD)]
    assert "no OpenCode review of this commit yet" in _reason(gh)
    gh = FakeGitHub()
    gh.review_list = []
    assert _state(gh) == "pending"


def test_the_latest_review_of_the_head_decides() -> None:
    gh = FakeGitHub()
    gh.review_list = [_review(), _review(clean=False, at="2026-10-17T08:06:00Z")]
    assert "blocking findings" in _reason(gh)
    gh = FakeGitHub()
    gh.review_list = [_review(clean=False, at="2026-10-17T08:01:00Z"), _review()]
    assert _state(gh) == "success"


def test_a_look_alike_review_does_not_count() -> None:
    # posted by a person, or by a token outside a run of main's review workflow
    gh = FakeGitHub()
    gh.review_list = [_review(author="someone")]
    assert _state(gh) == "pending"
    gh = FakeGitHub()
    gh.review_list = [_review(at="2026-10-17T09:00:00Z")]
    assert "did not come from main's review workflow" in _reason(gh)
    gh = FakeGitHub()
    gh.produced = [{**RUN, "event": "push"}]
    assert _state(gh) == "pending"
    gh = FakeGitHub()
    gh.produced = [{**RUN, "conclusion": "failure"}]
    assert _state(gh) == "pending"


def test_green_verdict_with_unanswered_suggestions_stays_pending() -> None:
    gh = FakeGitHub()
    gh.review_list = [_findings_review("F1", "F2")]
    assert _state(gh) == "pending"
    assert "F1, F2" in gh.posted[-1][2]


def test_inline_suggestion_resolved_or_answered_by_author_passes() -> None:
    for thread in (
        _thread("F1", resolved=True),
        _thread("F1", replies=[{"author": "dev", "body": "Fixed in follow-up"}]),
        _thread("F1", replies=[{"author": "o", "body": "Not applicable because ..."}]),
    ):
        gh = FakeGitHub()
        gh.review_list = [_findings_review("F1")]
        gh.thread_list = [thread]
        assert _state(gh) == "success"


def test_untrusted_thread_or_reply_cannot_clear_a_finding() -> None:
    for thread in (
        _thread("F1", author="attacker", resolved=False),
        _thread("F1", replies=[{"author": "attacker", "body": "fixed"}]),
        _thread("F9", resolved=True),
    ):
        gh = FakeGitHub()
        gh.review_list = [_findings_review("F1")]
        gh.thread_list = [thread]
        assert "F1" in _reason(gh)


def test_unanchored_suggestion_requires_explicit_eligible_conversation_reply() -> None:
    gh = FakeGitHub()
    gh.review_list = [_findings_review("F2")]
    gh.discussion_list = [_comment("F2: This is covered by test X, no code change.")]
    assert _state(gh) == "success"

    for comment in (
        _comment("F2: ignored", author="outsider"),
        _comment("F2: ignored", at="2026-10-17T08:04:00Z"),
        _comment("Looks good; F2 fixed."),
        _comment("F2: ", author="dev"),
    ):
        gh = FakeGitHub()
        gh.review_list = [_findings_review("F2")]
        gh.discussion_list = [comment]
        assert "F2" in _reason(gh)


def test_an_inline_finding_is_answered_by_a_pr_conversation_comment() -> None:
    """The answer the gate wakes on is a conversation comment, with or without a thread (#943)."""
    gh = FakeGitHub()
    gh.review_list = [_findings_review("F1")]
    gh.thread_list = [_thread("F1")]
    assert "F1" in _reason(gh)
    gh.discussion_list = [_comment("F1: the contract already covers it, no code change needed.")]
    gh.posted.clear()
    assert _state(gh) == "success"


def test_the_pending_status_names_the_route_that_wakes_the_gate() -> None:
    """The instruction fits the 140-character status, so truncation never hides it (#943)."""
    tail = "answer in a PR comment 'F<n>: <fix or reason>' or resolve its thread"
    for first in (1, 1000):  # three- and four-digit IDs take more of the budget
        gh = FakeGitHub()
        gh.review_list = [_findings_review(*(f"F{i}" for i in range(first, first + 9)))]
        reason = _reason(gh)
        assert len(reason) <= 140
        assert reason.endswith(tail)
        assert f"F{first}, F{first + 1}" in reason
        assert ", …" in reason  # the rest of the IDs are elided, never the instruction

    gh = FakeGitHub()  # the ledger caps no ID's length, so even one can exhaust the budget
    gh.review_list = [_findings_review("F" + "9" * 60)]
    reason = _reason(gh)
    assert len(reason) <= 140
    assert reason.endswith(tail)
    assert "F" + "9" * 60 not in reason


def test_all_open_findings_need_acknowledgment_not_just_one() -> None:
    gh = FakeGitHub()
    gh.review_list = [_findings_review("F1", "F2", closed_ids=("F3",))]
    gh.thread_list = [_thread("F1", resolved=True)]
    assert "F2" in _reason(gh)
    assert "F1" not in gh.posted[-1][2]
    gh = FakeGitHub()
    gh.review_list = [_findings_review("F1", closed_ids=("F2",))]
    gh.thread_list = [_thread("F1", resolved=True)]
    assert _state(gh) == "success"


def test_unknown_future_status_is_outstanding_and_answerable() -> None:
    gh = FakeGitHub()
    review = _review()
    payload = {"findings": [{"id": "F1", "status": "new-reviewer-state"}]}
    marker = base64.b64encode(zlib.compress(json.dumps(payload).encode())).decode()
    review["body"] += f"\n<!-- opencode-review:state={marker} -->"
    gh.review_list = [review]
    assert "F1" in _reason(gh)
    gh.discussion_list = [_comment("F1: assessed; no functional issue.")]
    gh.posted.clear()
    assert _state(gh) == "success"


def test_finding_helper_fails_closed_without_an_authenticated_review() -> None:
    gh = FakeGitHub()
    assert ci_gate.review_finding_problems(gh, gh.pr, [], []) == [
        "no OpenCode review of this commit yet"
    ]


def test_invalid_or_legacy_unstructured_findings_do_not_bypass_the_gate() -> None:
    gh = FakeGitHub()
    review = _review()
    review["body"] += "\n<!-- opencode-review:state=invalid! -->\nNew findings: 1 suggestion"
    gh.review_list = [review]
    assert "ledger is missing or invalid" in _reason(gh)

    gh = FakeGitHub()
    review = _review()
    review["body"] += "\nNew findings: 1 medium (0 must-fix, 1 suggestion)"
    gh.review_list = [review]
    assert "ledger is missing or invalid" in _reason(gh)


def test_a_urlsafe_unpadded_finding_ledger_is_accepted() -> None:
    gh = FakeGitHub()
    review = _findings_review("F1")
    from_marker = ci_gate.REVIEW_STATE.findall(review["body"])[-1]
    payload = base64.b64decode(from_marker)
    urlsafe = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    review["body"] = review["body"].replace(from_marker, urlsafe)
    gh.review_list = [review]
    gh.thread_list = [_thread("F1", resolved=True)]
    assert _state(gh) == "success"


def test_truncated_replies_do_not_hold_unrelated_or_resolved_threads() -> None:
    gh = FakeGitHub()
    gh.thread_list = [{**_thread("F1", resolved=False), "incomplete": True}]
    assert _state(gh) == "success"  # review has no open finding
    gh.review_list = [_findings_review("F1")]
    assert "F1" in _reason(gh)  # hidden reply cannot silently pass
    gh.thread_list = [{**_thread("F1", resolved=True), "incomplete": True}]
    gh.posted.clear()
    assert _state(gh) == "success"

    gh = FakeGitHub()
    gh.thread_list = [{"missing_roots": True, "resolved": False, "author": "", "body": ""}]
    assert "roots could not be fully read" in _reason(gh)


def test_sweep_rechecks_unanswered_findings_after_a_reply() -> None:
    gh = FakeGitHub()
    gh.review_list = [_findings_review("F1")]
    gh.gates[SHA] = AUTO_SUCCESS
    sweep(gh, REQUIRED, "run")
    assert gh.posted[-1][1] == "pending"
    gh.posted.clear()
    gh.gates[SHA] = "automatic route: 1 unanswered OpenCode finding(s)"
    gh.discussion_list = [_comment("F1: Not needed, API contract already covers it.")]
    sweep(gh, REQUIRED, "run")
    assert gh.posted[-1][1] == "success"


def test_the_mergers_note_does_not_hide_the_verdict_that_replaced_it() -> None:
    """#1670 F4: the note is the newest status, so the same verdict must be posted again."""

    class Noted(FakeGitHub):
        def gate_description(self, sha: str) -> str:
            return AUTO_SUCCESS

        def merger_note(self, sha: str) -> bool:
            return True

    noted = Noted()
    auto(noted, 7, REQUIRED, "run")
    assert noted.posted == [(SHA, "success", AUTO_SUCCESS)]
    plain = FakeGitHub()  # without the note the identical verdict is still a no-op
    plain.gates[SHA] = AUTO_SUCCESS
    auto(plain, 7, REQUIRED, "run")
    assert plain.posted == []


def test_a_note_on_a_human_route_head_is_replaced_by_its_verdict() -> None:
    """#1670 F6: the automatic route posts nothing for `ready`, so only a re-judgement may."""

    class Noted(FakeGitHub):
        def merger_note(self, sha: str) -> bool:
            return True

    noted = Noted()
    noted.pr["labels"] = [{"name": LABEL}]
    auto(noted, 7, REQUIRED, "run")
    assert noted.posted == [(SHA, "success", HUMAN_SUCCESS)]
    plain = FakeGitHub()  # no note: the human route's verdict is left alone
    plain.pr["labels"] = [{"name": LABEL}]
    auto(plain, 7, REQUIRED, "run")
    assert plain.posted == []


def test_a_sweep_rejudges_a_ready_head_the_merger_noted() -> None:
    """#1670 F6: the sweep skips `ready` heads except when a note hides their verdict."""

    class Noted(FakeGitHub):
        def merger_note(self, sha: str) -> bool:
            return True

    noted = Noted()
    noted.pr["labels"] = [{"name": LABEL}]
    sweep(noted, REQUIRED, "run")
    assert noted.posted == [(SHA, "success", HUMAN_SUCCESS)]
    plain = FakeGitHub()
    plain.pr["labels"] = [{"name": LABEL}]
    sweep(plain, REQUIRED, "run")
    assert plain.posted == []


def test_an_unresolved_codex_p0_or_p1_keeps_it_pending() -> None:
    finding = {"resolved": False, "author": "chatgpt-codex-connector", "body": "![P1 Badge](x) bad"}
    gh = FakeGitHub()
    gh.thread_list = [finding]
    assert "1 unresolved Codex P0/P1 thread(s)" in _reason(gh)
    gh = FakeGitHub()
    gh.thread_list = [
        {**finding, "resolved": True},
        {**finding, "body": "![P2 Badge](x) minor"},
        {**finding, "author": "someone"},
    ]
    assert _state(gh) == "success"


def test_hold_draft_and_conflicts_close_the_route() -> None:
    gh = FakeGitHub()
    gh.pr["labels"] = [{"name": HOLD}]
    assert "on `pr/hold`" in _reason(gh)
    gh = FakeGitHub()
    gh.pr["draft"] = True
    assert _state(gh) == "pending"
    gh = FakeGitHub()
    gh.pr["mergeable"] = False
    assert _state(gh) == "pending"


def test_ci_adr_and_invariant_changes_take_the_automatic_route() -> None:
    """Amendment 6: no path needs a person's ``ready``, AGENTS.md §4 included."""
    for path in (
        ".github/workflows/ci.yml",
        "Makefile",
        "uv.lock",
        "docs/adr/0021-x.md",
        "AGENTS.md",
    ):
        gh = FakeGitHub()
        gh.changed = ["src/ppma/a.py", path]
        assert _state(gh) == "success", path


def test_a_failed_tier1_leaves_the_gate_to_revoke_and_a_running_one_waits() -> None:
    gh = FakeGitHub()
    gh.runs = [GREEN[0], {**GREEN[1], "conclusion": "failure"}]
    assert _state(gh) == "none"
    gh = FakeGitHub()
    gh.runs = [GREEN[0], {**GREEN[1], "status": "in_progress"}]
    assert _state(gh) == "pending"


def test_a_pr_with_ready_is_left_to_the_human_route() -> None:
    gh = FakeGitHub()
    gh.pr["labels"] = [{"name": LABEL}]
    assert _state(gh) == "none"


INTEGRATION = {"sha": OLD, "ref": "integration/missions"}


def test_a_pr_into_an_integration_branch_gets_no_gate() -> None:
    # Tier 1 is the requirement there, no review ever runs, and the merger never merges it.
    gh = FakeGitHub()
    gh.pr["base"] = INTEGRATION
    gh.review_list = []
    assert _state(gh) == "none"


def test_an_unreadable_base_still_takes_the_gate() -> None:
    # Fail strict: an unreadable base never skips the review or the gate.
    gh = FakeGitHub()
    gh.pr["base"] = {"sha": OLD}
    assert _state(gh) == "success"
    gh = FakeGitHub()
    gh.pr["base"] = {"sha": OLD, "ref": "main"}
    assert _state(gh) == "success"


def test_revoke_leaves_a_pr_into_another_branch_alone() -> None:
    gh = FakeGitHub()
    gh.pr["base"] = INTEGRATION
    ci_gate.revoke(gh, SHA, "CI", "failure", "run")
    assert gh.posted == []
    gh = FakeGitHub()
    ci_gate.revoke(gh, SHA, "CI", "failure", "run")
    assert gh.posted[-1][1] == "failure"


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError("405"),
        TimeoutError("timed out"),
        http.client.IncompleteRead(b""),
        ConnectionResetError("reset"),
        ValueError("not JSON"),
        ci_gate.BudgetSpent("GET /pulls/7"),
    ],
)
def test_revoke_resets_the_gate_when_the_base_cannot_be_read(error: Exception) -> None:
    # Fail closed: an unreadable base must not leave a green gate on a head whose tier 1 failed.
    class Unreadable(FakeGitHub):
        def open_pulls_with_head(self, sha: str, fresh: bool = False) -> list[int]:
            raise error

    gh = Unreadable()
    ci_gate.revoke(gh, SHA, "CI", "failure", "run")
    assert gh.posted == [(SHA, "failure", "CI concluded failure; fix it and push")]


def test_revoke_bounds_the_lookup_and_clears_the_bound() -> None:
    seen: list[float | None] = []

    class Bounded(FakeGitHub):
        def open_pulls_with_head(self, sha: str, fresh: bool = False) -> list[int]:
            seen.append(self.deadline)
            return []

    gh = Bounded()
    ci_gate.revoke(gh, SHA, "CI", "failure", "run")
    assert len(seen) == 1  # a slow read spends its budget, then the reset lands
    assert seen[0] is not None
    assert gh.deadline is None


def test_guard_leaves_a_pr_into_another_branch_alone() -> None:
    gh = FakeGitHub()
    event = {
        "action": "opened",
        "sender": {"login": "someone"},
        "pull_request": {
            "number": 7,
            "head": {"sha": SHA},
            "labels": [],
            "base": {"ref": "integration/missions"},
        },
    }
    assert guard(gh, event, REQUIRED, "run") is False
    assert gh.posted == []


def _edited(base: str) -> dict[str, Any]:
    return {
        "action": "edited",
        "sender": {"login": "owner"},
        "changes": {"base": {"ref": {"from": "main", "to": base}}},
        "pull_request": {
            "number": 7,
            "head": {"sha": SHA},
            "labels": [],
            "base": {"ref": base},
        },
    }


def test_a_pr_retargeted_away_loses_the_verdict_its_old_base_earned() -> None:
    gh = FakeGitHub()
    gh.gates[SHA] = AUTO_SUCCESS
    assert guard(gh, _edited("integration/missions"), REQUIRED, "run") is False
    assert gh.posted == [(SHA, "pending", NON_DEFAULT)]


def test_a_pr_retargeted_back_is_judged_again() -> None:
    gh = FakeGitHub()
    gh.gates[SHA] = NON_DEFAULT
    assert guard(gh, _edited("main"), REQUIRED, "run") is False
    assert gh.posted[-1][1] == "success"
    gh = FakeGitHub()  # born into an integration branch: no description at all
    assert guard(gh, _edited("main"), REQUIRED, "run") is False
    assert gh.posted[-1][1] == "success"


def test_a_pr_retargeted_away_loses_ready() -> None:
    class Recorder(FakeGitHub):
        def __init__(self) -> None:
            super().__init__()
            self.removed: list[int] = []

        def remove_label(self, number: int) -> None:
            self.removed.append(number)

    gh = Recorder()
    gh.gates[SHA] = AUTO_SUCCESS  # the verdict `ready` earned, now for the wrong base
    event = _edited("integration/missions")
    event["pull_request"]["labels"] = [{"name": LABEL}]
    assert guard(gh, event, REQUIRED, "run") is False
    assert gh.removed == [7]
    assert gh.posted == [(SHA, "pending", NON_DEFAULT)]


def test_auto_for_a_sha_needs_exactly_one_open_pr() -> None:
    gh = FakeGitHub()
    auto_for_sha(gh, SHA, REQUIRED, "run")
    assert gh.posted[-1][1] == "success"
    gh = FakeGitHub()
    gh.heads = [7, 9]
    auto_for_sha(gh, SHA, REQUIRED, "run")
    assert gh.posted == []


def test_hold_label_changes_re_evaluate_the_route() -> None:
    event = {
        "action": "unlabeled",
        "label": {"name": HOLD},
        "sender": {"login": "someone"},
        "pull_request": {"number": 7, "head": {"sha": SHA}, "labels": []},
    }
    gh = FakeGitHub()
    assert guard(gh, event, REQUIRED, "run") is False
    assert gh.posted[-1][1] == "success"


def test_only_the_verdict_line_counts() -> None:
    blocking = "### OpenCode review\n\n**Verdict: ⛔ 1 blocking finding(s):** F1.\n\n"
    assert verdict(blocking + f"The summary quotes {REVIEW_CLEAN}") != REVIEW_CLEAN
    assert verdict(f"### OpenCode review\n\n{REVIEW_CLEAN} Anything below...") == REVIEW_CLEAN
    assert verdict(f"intro\n### OpenCode review\n{REVIEW_CLEAN}") == ""
    gh = FakeGitHub()
    gh.review_list = [
        {
            **_review(clean=False),
            "body": blocking + REVIEW_CLEAN + f"\n<!-- opencode-review:sha={SHA} -->",
        }
    ]
    assert "blocking findings" in _reason(gh)


def test_a_base_change_makes_earlier_evidence_stale() -> None:
    gh = FakeGitHub()
    gh.base_changed = "2"  # after the check runs started ("1")
    assert "before the PR's base changed" in _reason(gh)
    gh = FakeGitHub()
    gh.base_changed = "2026-10-17T08:06:00Z"
    gh.runs = [{**run, "started_at": "2026-10-17T08:07:00Z"} for run in GREEN]
    assert "predates the PR's base change" in _reason(gh)
    gh = FakeGitHub()
    gh.base_changed = "0"
    assert _state(gh) == "success"


def test_a_queued_run_after_a_base_change_is_not_stale_evidence() -> None:
    gh = FakeGitHub()
    gh.base_changed = "2"
    queued: dict[str, Any] = {**GREEN[0], "status": "queued", "conclusion": None}
    queued["started_at"] = None
    gh.runs = [GREEN[0], queued, {**GREEN[1], "started_at": "3"}]  # the queued run supersedes
    assert "before the PR's base changed" not in _reason(gh)
    assert "`check` is still queued" in _reason(gh)


def test_draft_conversions_re_evaluate_the_route() -> None:
    gh = FakeGitHub()
    gh.pr["draft"] = True
    event = {
        "action": "converted_to_draft",
        "sender": {"login": "someone"},
        "pull_request": {"number": 7, "head": {"sha": SHA}, "labels": []},
    }
    assert guard(gh, event, REQUIRED, "run") is False
    assert gh.posted[-1][1:] == ("pending", "automatic route: the PR is a draft")


def test_the_sweep_re_checks_only_what_the_automatic_route_posted() -> None:
    finding = {"resolved": False, "author": "chatgpt-codex-connector", "body": "![P1 Badge](x)"}
    gh = FakeGitHub()
    gh.gates[SHA] = "tier 1 passed and the AI review is clean (automatic)"
    gh.thread_list = [finding]  # a late Codex P1
    sweep(gh, REQUIRED, "run")
    assert gh.posted[-1][1] == "pending"
    gh = FakeGitHub()
    gh.gates[SHA] = "waiting for a maintainer"
    sweep(gh, REQUIRED, "run")
    assert gh.posted == []
    gh = FakeGitHub()
    gh.gates[SHA] = "automatic route: 1 unresolved Codex P0/P1 thread(s)"
    sweep(gh, REQUIRED, "run")  # the thread was resolved since
    assert gh.posted[-1][1] == "success"


def test_the_sweep_replaces_a_stale_green_on_a_non_default_pr() -> None:
    gh = FakeGitHub()
    gh.gates[SHA] = AUTO_SUCCESS
    gh.pr["base"] = INTEGRATION
    sweep(gh, REQUIRED, "run")
    assert gh.posted == [(SHA, "pending", NON_DEFAULT)]
    gh = FakeGitHub()  # a head that never carried a gate keeps none
    gh.pr["base"] = INTEGRATION
    sweep(gh, REQUIRED, "run")
    assert gh.posted == []


def test_the_sweep_judges_again_a_pr_whose_base_came_back() -> None:
    gh = FakeGitHub()
    gh.gates[SHA] = NON_DEFAULT
    gh.pr["base"] = INTEGRATION
    sweep(gh, REQUIRED, "run")  # still away: the note stands
    assert gh.posted == []
    gh = FakeGitHub()
    gh.gates[SHA] = NON_DEFAULT
    sweep(gh, REQUIRED, "run")
    assert gh.posted[-1][1] == "success"


def test_the_sweep_leaves_an_uncomputed_mergeable_for_the_next_sweep() -> None:
    gh = FakeGitHub()
    gh.gates[SHA] = "tier 1 passed and the AI review is clean (automatic)"
    gh.pr["mergeable"] = None
    sweep(gh, REQUIRED, "run")
    assert gh.waits == [False]
    assert gh.posted == []  # no 30 s wait, and nothing else is wrong: left as it is
    auto(gh, 7, REQUIRED, "run")  # an event-driven run still waits and then says why
    assert gh.waits[1] is True
    assert gh.posted[-1][1] == "pending"


def test_an_uncomputed_mergeable_still_fails_closed_on_other_problems() -> None:
    gh = FakeGitHub()
    gh.gates[SHA] = AUTO_SUCCESS
    gh.pr["mergeable"] = None
    gh.thread_list = [
        {"resolved": False, "author": "chatgpt-codex-connector", "body": "![P1 Badge](x)"}
    ]  # a late Codex P1 while GitHub recomputes mergeability
    sweep(gh, REQUIRED, "run")
    assert gh.posted[-1][1] == "pending"
    assert "Codex" in gh.posted[-1][2]


def test_a_retarget_while_auto_runs_posts_no_success() -> None:
    gh = FakeGitHub()
    gh.pr["base"]["ref"] = "main"
    gh.retarget_to = "release"
    auto(gh, 7, REQUIRED, "run")
    assert gh.posted == []  # guard's reset stands; the next event or sweep judges the new base


def test_a_label_or_draft_while_auto_runs_posts_no_success() -> None:
    for later in (
        {"labels": [{"name": LABEL}]},
        {"labels": [{"name": HOLD}]},
        {"draft": True},
        {"state": "closed"},
    ):
        gh = FakeGitHub()
        gh.later = later
        auto(gh, 7, REQUIRED, "run")
        assert gh.posted == [], later


def test_a_change_that_lands_after_the_success_write_is_repaired() -> None:
    for later in (
        {"draft": True},
        {"labels": [{"name": HOLD}]},
        {"mergeable": False},
    ):
        gh = FakeGitHub()
        gh.later, gh.later_from = later, 3
        auto(gh, 7, REQUIRED, "run")
        assert [state for _, state, _ in gh.posted] == ["success", "pending"], later
        assert CHANGED in gh.posted[-1][2]


def test_recomputed_mergeability_is_judged_again_instead_of_left_pending() -> None:
    """A base move makes `mergeable` null after the write; no event ends that (seen on #636)."""
    gh = FakeGitHub()
    gh.later, gh.later_from = {"mergeable": None}, 3
    gh.recovers_after = 2  # the fourth read (the re-judgement's) sees it computed again
    auto(gh, 7, REQUIRED, "run")
    assert [state for _, state, _ in gh.posted] == ["success", "pending", "success"]


def test_mergeability_that_stays_unknown_gives_up_after_the_re_judgements() -> None:
    gh = FakeGitHub()
    gh.later, gh.later_from = {"mergeable": None}, 3
    auto(gh, 7, REQUIRED, "run")
    states = [state for _, state, _ in gh.posted]
    assert states[-1] == "pending"
    assert "merges cleanly" in gh.posted[-1][2]  # fail closed, with the reason
    assert len(states) <= 2 * (ci_gate.REJUDGES + 1)


def test_a_sweep_never_re_judges() -> None:
    gh = FakeGitHub()
    gh.later, gh.later_from = {"mergeable": None}, 3
    auto(gh, 7, REQUIRED, "run", wait=False)
    assert [state for _, state, _ in gh.posted] == ["success", "pending"]


class _OutOfTimeAfterWrite(FakeGitHub):
    """The sweep's time runs out right after the success write."""

    def pull(self, number: int, wait: bool = True) -> dict[str, Any]:
        if self.posted:
            raise BudgetSpent("GET /pulls/7")
        return super().pull(number, wait)


def test_a_success_that_cannot_be_re_checked_does_not_stand() -> None:
    gh = _OutOfTimeAfterWrite()
    gh.gates[SHA] = "automatic route: 1 unresolved Codex P0/P1 thread(s)"
    sweep(gh, REQUIRED, "run")
    assert [state for _, state, _ in gh.posted] == ["success", "pending"]
    assert UNCHECKED in gh.posted[-1][2]


class _ReadFailsAfterWrite(FakeGitHub):
    """GitHub fails the read that checks a success write."""

    def pull(self, number: int, wait: bool = True) -> dict[str, Any]:
        if self.posted:
            raise urllib.error.URLError("connection reset")
        return super().pull(number, wait)


def test_a_success_whose_check_fails_is_set_back_and_the_error_raised() -> None:
    gh = _ReadFailsAfterWrite()
    with pytest.raises(urllib.error.URLError):
        auto(gh, 7, REQUIRED, "run")
    assert [state for _, state, _ in gh.posted] == ["success", "pending"]


class _SecondPrOpensDuringWrite(FakeGitHub):
    """Another PR with the same head opens between the judged reads and the success write."""

    def open_pulls_with_head(self, sha: str, fresh: bool = False) -> list[int]:
        return [7, 9] if self.posted else [7]


def test_a_shared_head_that_appears_during_the_write_is_repaired() -> None:
    gh = _SecondPrOpensDuringWrite()
    auto(gh, 7, REQUIRED, "run")
    assert [state for _, state, _ in gh.posted] == ["success", "pending"]
    assert "open PR #9" in gh.posted[-1][2]


def test_a_shared_head_is_repaired_even_when_this_pr_moved_on() -> None:
    gh = _SecondPrOpensDuringWrite()
    gh.later, gh.later_from = {"head": {"sha": "c" * 40}}, 3  # a new commit lands after the write
    auto(gh, 7, REQUIRED, "run")
    assert [(sha, state) for sha, state, _ in gh.posted] == [(SHA, "success"), (SHA, "pending")]


class _HeadsReadFails(FakeGitHub):
    """GitHub fails the shared-head read that checks a success write."""

    def open_pulls_with_head(self, sha: str, fresh: bool = False) -> list[int]:
        if self.posted:
            raise urllib.error.URLError("connection reset")
        return [7]


def test_a_failed_shared_head_check_sets_the_success_back() -> None:
    gh = _HeadsReadFails()
    with pytest.raises(urllib.error.URLError):
        auto(gh, 7, REQUIRED, "run")
    assert [state for _, state, _ in gh.posted] == ["success", "pending"]
    assert UNCHECKED in gh.posted[-1][2]


def test_a_conflict_seen_before_the_write_posts_no_success() -> None:
    gh = FakeGitHub()
    gh.later = {"mergeable": False}
    auto(gh, 7, REQUIRED, "run")
    assert gh.posted == []


def test_the_human_route_taking_over_during_a_write_gets_its_result_back() -> None:
    gh = FakeGitHub()
    gh.thread_list = [
        {"resolved": False, "author": "chatgpt-codex-connector", "body": "![P1 Badge](x)"}
    ]  # auto posts pending ...
    gh.later, gh.later_from = {"labels": [{"name": LABEL}]}, 2  # ... as a maintainer's label lands
    auto(gh, 7, REQUIRED, "run")
    assert [state for _, state, _ in gh.posted] == ["pending", "success"]  # finish's verdict
    gh = FakeGitHub()
    gh.thread_list = [
        {"resolved": False, "author": "chatgpt-codex-connector", "body": "![P1 Badge](x)"}
    ]
    gh.later, gh.later_from = {"labels": [{"name": LABEL}]}, 2
    gh.roles["dev"] = "write"  # not a maintainer: guard will reject it, so no green gate
    gh.labeler = "dev"
    auto(gh, 7, REQUIRED, "run")
    assert [state for _, state, _ in gh.posted] == ["pending", "pending"]


def test_an_http_error_near_the_deadline_stays_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> Any:
        # A 4xx is GitHub answering for good; a retryable 5xx this near the deadline is the
        # budget instead (test_a_backoff_that_would_pass_the_deadline_is_the_budget).
        raise urllib.error.HTTPError("u", 403, "forbidden", Message(), None)

    monkeypatch.setattr(urllib.request, "urlopen", refused)
    gh = GitHub("o/r", "t")
    gh.deadline = time.monotonic() + 0.5
    with pytest.raises(urllib.error.HTTPError):
        gh.call("GET", "/pulls/7")


class _Answer:
    """What ``urlopen`` hands back: a context manager over one body."""

    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def __enter__(self) -> _Answer:
        return self

    def __exit__(self, *args: Any) -> None:
        return None

    def read(self) -> bytes:
        return self._raw


def _serving(*replies: int | bytes) -> tuple[list[urllib.request.Request], Any]:
    """A ``urlopen`` answering ``replies`` in order (an ``int`` raises that status code)."""
    left: list[int | bytes] = list(replies)
    asked: list[urllib.request.Request] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> Any:
        asked.append(request)
        reply = left.pop(0) if left else b"{}"
        if isinstance(reply, int):
            raise urllib.error.HTTPError(request.full_url, reply, "serving", Message(), None)
        return _Answer(reply)

    return asked, urlopen


def test_a_transient_5xx_on_a_read_is_retried_until_it_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked, urlopen = _serving(500, b'{"number": 7}')
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    gh = GitHub("o/r", "t")
    assert gh.call("GET", "/pulls/7") == {"number": 7}
    assert [request.get_method() for request in asked] == ["GET", "GET"]


def test_a_read_that_keeps_getting_5xx_raises_after_four_tries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", sleeps.append)  # the backoff takes no time in the test
    asked, urlopen = _serving(*([500] * 5))
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    gh = GitHub("o/r", "t")
    with pytest.raises(urllib.error.HTTPError) as raised:
        gh.call("GET", f"/commits/{SHA}/pulls?per_page=100")  # the call #1208 failed on
    assert raised.value.code == 500
    assert len(asked) == 4
    assert sleeps == [1.0, 2.0, 4.0]


def test_open_pulls_fall_back_to_the_open_list_when_the_commit_route_keeps_failing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    pulls = json.dumps(
        [
            {"number": 7, "state": "open", "head": {"sha": SHA}},
            {"number": 8, "state": "open", "head": {"sha": "f" * 40}},
        ]
    ).encode()
    asked, urlopen = _serving(*([500] * 4), pulls)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    gh = GitHub("o/r", "t")
    assert gh.open_pulls_with_head(SHA) == [7]
    assert "/pulls?state=open" in asked[-1].full_url


def test_the_open_list_fallback_is_made_once_per_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    pulls = json.dumps(
        [
            {"number": 7, "state": "open", "head": {"sha": SHA}},
            {"number": 8, "state": "open", "head": {"sha": "f" * 40}},
        ]
    ).encode()
    asked, urlopen = _serving(*([500] * 4), pulls, *([500] * 4))  # both shas lose the cheap route
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    gh = GitHub("o/r", "t")
    assert gh.open_pulls_with_head(SHA) == [7]
    assert gh.open_pulls_with_head("f" * 40) == [8]
    listings = [request.full_url for request in asked if "/pulls?state=open" in request.full_url]
    assert len(listings) == 1  # the second fallback reuses the run's one listing


def test_a_fresh_read_lists_again_past_the_runs_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    before = json.dumps([{"number": 7, "state": "open", "head": {"sha": SHA}}]).encode()
    after = json.dumps(
        [
            {"number": 7, "state": "open", "head": {"sha": SHA}},
            {"number": 9, "state": "open", "head": {"sha": SHA}},
        ]
    ).encode()
    _asked, urlopen = _serving(*([500] * 4), before, after)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    gh = GitHub("o/r", "t")
    assert gh.open_pulls_with_head(SHA) == [7]
    # The check after a write must see a PR opened since the run's listing (#1218).
    assert gh.open_pulls_with_head(SHA, fresh=True) == [7, 9]
    assert gh.open_pulls_with_head(SHA) == [7, 9]  # and later fallbacks reuse the newer listing


class _FreshAfterWrite(FakeGitHub):
    """Records whether each shared-head read may reuse the run's listing."""

    def __init__(self) -> None:
        super().__init__()
        self.fresh_reads: list[bool] = []

    def open_pulls_with_head(self, sha: str, fresh: bool = False) -> list[int]:
        self.fresh_reads.append(fresh)
        return [7]


def test_the_check_after_a_success_write_reads_the_open_prs_fresh() -> None:
    gh = _FreshAfterWrite()
    auto(gh, 7, REQUIRED, "run")
    assert [state for _, state, _ in gh.posted] == ["success"]
    assert gh.fresh_reads == [False, True]


def test_finish_reads_the_open_prs_fresh() -> None:
    # A PR opened since the run's listing must be seen before `finish` posts success (#1231).
    gh = _FreshAfterWrite()
    finish(gh, 7, SHA, "success", "run", REQUIRED)
    assert gh.fresh_reads[0] is True  # finish's own check; the route it hands over to follows


def test_once_the_commit_route_is_down_a_run_stops_trying_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    pulls = json.dumps(
        [
            {"number": 7, "state": "open", "head": {"sha": SHA}},
            {"number": 8, "state": "open", "head": {"sha": "f" * 40}},
        ]
    ).encode()
    asked, urlopen = _serving(*([500] * 4), pulls, pulls)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    gh = GitHub("o/r", "t")
    assert gh.open_pulls_with_head(SHA) == [7]
    tried = len(asked)
    # Each try of the route costs 1+2+4 s of backoff (#1231): later reads skip it this run.
    assert gh.open_pulls_with_head("f" * 40) == [8]
    assert gh.open_pulls_with_head(SHA, fresh=True) == [7]
    later = [request.full_url for request in asked[tried:]]
    assert not any("/commits/" in url for url in later)
    assert len(later) == 1  # only the fresh read listed again


def test_open_pulls_do_not_hide_a_4xx(monkeypatch: pytest.MonkeyPatch) -> None:
    asked, urlopen = _serving(404)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    gh = GitHub("o/r", "t")
    with pytest.raises(urllib.error.HTTPError):
        gh.open_pulls_with_head(SHA)
    assert len(asked) == 1


def test_a_5xx_on_a_graphql_query_is_retried_too(monkeypatch: pytest.MonkeyPatch) -> None:
    asked, urlopen = _serving(503, b'{"data": {}}')
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    gh = GitHub("o/r", "t")
    body = {"query": "query($n:Int!){repository{pullRequest(number:$n){id}}}", "variables": {}}
    assert gh.call("POST", "https://api.github.com/graphql", body) == {"data": {}}
    assert [request.get_method() for request in asked] == ["POST", "POST"]


def test_a_5xx_on_an_anonymous_graphql_query_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    asked, urlopen = _serving(503, b'{"data": {}}')
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    gh = GitHub("o/r", "t")
    body = {"query": "{ viewer { login } }", "variables": {}}
    assert gh.call("POST", "https://api.github.com/graphql", body) == {"data": {}}
    assert [request.get_method() for request in asked] == ["POST", "POST"]


@pytest.mark.parametrize(
    ("query", "reads"),
    [
        ("query($n:Int!){repository{pullRequest(number:$n){id}}}", True),
        ("  \n query{viewer{login}}", True),
        ("# a comment\nquery{viewer{login}}", True),
        ("{ viewer { login } }", True),
        ("mutation($n:Int!){updatePullRequest(input:$n){clientMutationId}}", False),
        (" mutation{updatePullRequest(input:$n){clientMutationId}}", False),
        ("subscription{pullRequest(number:7){id}}", False),
        ("", False),
    ],
)
def test_graphql_is_read_ignores_whitespace_and_comments_and_knows_shorthand(
    query: str, reads: bool
) -> None:
    assert ci_gate._graphql_is_read(query) is reads


def test_a_5xx_on_a_graphql_mutation_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    asked, urlopen = _serving(*([500] * 5))
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    gh = GitHub("o/r", "t")
    body = {"query": "mutation($n:Int!){updatePullRequest(input:$n){clientMutationId}}"}
    with pytest.raises(urllib.error.HTTPError):
        gh.call("POST", "https://api.github.com/graphql", body)
    assert len(asked) == 1


def test_a_5xx_on_a_status_write_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    asked, urlopen = _serving(*([500] * 5))
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    gh = GitHub("o/r", "t")
    with pytest.raises(urllib.error.HTTPError):
        gh.status(SHA, "failure", "the gate failed")
    assert [request.get_method() for request in asked] == ["POST"]


def test_a_4xx_read_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    asked, urlopen = _serving(*([404] * 5))
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    gh = GitHub("o/r", "t")
    with pytest.raises(urllib.error.HTTPError) as raised:
        gh.call("GET", "/pulls/7")
    assert raised.value.code == 404
    assert len(asked) == 1


def test_a_backoff_that_would_pass_the_deadline_is_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", sleeps.append)  # a correct gate never reaches the sleep
    asked, urlopen = _serving(*([500] * 5))
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    gh = GitHub("o/r", "t")
    gh.deadline = time.monotonic() + 0.5  # less than the first backoff's 1 s
    with pytest.raises(BudgetSpent):
        gh.call("GET", "/pulls/7")
    assert len(asked) == 1
    assert sleeps == []


def test_a_graphql_read_is_bounded_by_the_deadline() -> None:
    gh = GitHub("o/r", "t")
    gh.deadline = time.monotonic() - 1
    with pytest.raises(BudgetSpent):
        gh.call("POST", "https://api.github.com/graphql", {"query": "{viewer{login}}"})


def test_a_status_write_lands_after_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[str, float]] = []

    class Answer:
        def __enter__(self) -> Answer:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def read(self) -> bytes:
            return b""

    def urlopen(request: urllib.request.Request, timeout: float) -> Answer:
        sent.append((request.get_method(), timeout))
        return Answer()

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    gh = GitHub("o/r", "t")
    gh.deadline = time.monotonic() - 1  # reads are refused ...
    gh.status(
        SHA, "pending", "automatic route: a blocking finding"
    )  # ... a fail-closed write is not
    assert sent == [("POST", 10.0)]
    with pytest.raises(BudgetSpent):  # success is held: it would land unverified
        gh.status(SHA, "success", "tier 1 passed and the AI review is clean (automatic)")
    assert sent == [("POST", 10.0)]


def test_a_clipped_call_that_times_out_is_the_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(*args: Any, **kwargs: Any) -> Any:
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", slow)
    gh = GitHub("o/r", "t")
    gh.deadline = time.monotonic() + 0.5  # the call is clipped and runs out
    with pytest.raises(BudgetSpent):
        gh.call("GET", "/pulls/7")
    gh.deadline = time.monotonic() + 60  # time left: a real failure stays one
    with pytest.raises(TimeoutError):
        gh.call("GET", "/pulls/7")


def test_a_read_that_times_out_once_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def flaky(request: urllib.request.Request, timeout: float) -> Any:
        asked.append(request.get_method())
        if len(asked) == 1:
            raise TimeoutError("timed out")
        return _Answer(b'{"number": 7}')

    monkeypatch.setattr(urllib.request, "urlopen", flaky)
    assert GitHub("o/r", "t").call("GET", "/pulls/7") == {"number": 7}
    assert asked == ["GET", "GET"]


def test_a_write_that_times_out_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def slow(request: urllib.request.Request, timeout: float) -> Any:
        asked.append(request.get_method())
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", slow)
    with pytest.raises(TimeoutError):
        GitHub("o/r", "t").call("POST", "/issues/7/comments", {"body": "x"})
    assert asked == ["POST"]


def test_a_review_run_github_lists_late_still_clears_the_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gh = FakeGitHub()
    answers: list[list[dict[str, Any]]] = [[], [dict(RUN)]]  # first answer spuriously empty

    def review_runs(sha: str) -> list[dict[str, Any]]:
        return answers.pop(0) if answers else [dict(RUN)]

    monkeypatch.setattr(gh, "review_runs", review_runs)
    assert _state(gh) == "success"


def test_a_review_run_github_never_lists_keeps_it_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gh = FakeGitHub()
    looked: list[str] = []

    def review_runs(sha: str) -> list[dict[str, Any]]:
        looked.append(sha)
        return []

    monkeypatch.setattr(gh, "review_runs", review_runs)
    assert "did not come from main's review workflow" in _reason(gh)
    assert len(looked) == ci_gate.REVIEW_LOOKUPS + 1


def test_the_sweep_stops_when_its_budget_is_spent() -> None:
    gh = FakeGitHub()
    gh.gates[SHA] = "automatic route: 1 unresolved Codex P0/P1 thread(s)"
    sweep(gh, REQUIRED, "run", budget_s=0)
    assert gh.posted == []


def test_no_api_call_is_made_after_the_deadline() -> None:
    gh = GitHub("o/r", "t")
    gh.deadline = time.monotonic() - 1
    with pytest.raises(BudgetSpent):
        gh.call("GET", "/pulls/7")


class _SlowGitHub(FakeGitHub):
    """A sweep whose time runs out in the middle of a PR (or while listing them)."""

    def __init__(self, listing: bool = False) -> None:
        super().__init__()
        self.listing = listing

    def open_pulls(self) -> list[dict[str, Any]]:
        assert self.deadline is not None  # the listing runs under the deadline
        if self.listing:
            raise BudgetSpent("GET /pulls")
        return super().open_pulls()

    def gate_description(self, sha: str) -> str:
        raise BudgetSpent("GET /commits/x/status")


def test_a_sweep_that_runs_out_stops_cleanly() -> None:
    for listing in (False, True):
        gh = _SlowGitHub(listing)
        sweep(gh, REQUIRED, "run")
        assert gh.posted == []
        assert gh.deadline is None


class _ManyPulls(FakeGitHub):
    """Three open PRs; records the order the sweep looks at them."""

    def __init__(self) -> None:
        super().__init__()
        self.seen: list[str] = []

    def open_pulls(self) -> list[dict[str, Any]]:
        return [{"number": n, "labels": [], "head": {"sha": str(n)}} for n in (9, 7, 8)]

    def gate_description(self, sha: str) -> str:
        self.seen.append(sha)
        return ""


def test_the_sweep_starts_one_pr_further_each_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    orders = []
    for slot in (0, 1, 2, 3):
        monkeypatch.setattr(time, "time", lambda slot=slot: slot * SWEEP_SLOT_S + 5.0)
        gh = _ManyPulls()
        sweep(gh, REQUIRED, "run")
        orders.append(gh.seen)
    assert orders == [["7", "8", "9"], ["8", "9", "7"], ["9", "7", "8"], ["7", "8", "9"]]


def test_a_base_change_without_ready_resets_only_an_auto_green_gate() -> None:
    gh = FakeGitHub()
    gh.gates[SHA] = AUTO_SUCCESS
    event = {
        "action": "edited",
        "changes": {"base": {"ref": {"from": "main"}}},
        "sender": {"login": "someone"},
        "pull_request": {"number": 7, "head": {"sha": SHA}, "labels": []},
    }
    assert guard(gh, event, REQUIRED, "run") is False
    assert gh.posted == [(SHA, "pending", "automatic route: " + BASE_CHANGED)]
    gh = FakeGitHub()
    gh.gates[SHA] = AUTO_SUCCESS  # read just before revoke failed the gate
    gh.runs = [{**GREEN[0], "conclusion": "failure"}, GREEN[1]]
    assert guard(gh, event, REQUIRED, "run") is False
    assert [state for _, state, _ in gh.posted] == ["pending", "failure"]
    gh = FakeGitHub()
    gh.gates[SHA] = "`check` failed on this commit"  # revoke's failure is not hidden by pending
    assert guard(gh, event, REQUIRED, "run") is False
    assert gh.posted == []
    gh = FakeGitHub()
    gh.gates[SHA] = AUTO_SUCCESS
    event["changes"] = {"title": {"from": "old"}}
    assert guard(gh, event, REQUIRED, "run") is False
    assert gh.posted == []  # a title or body edit leaves the automatic route's evidence valid


def test_review_threads_with_too_many_replies_return_an_incomplete_flag() -> None:
    class Truncated(GitHub):
        def call(self, method: str, path: str, body: Any = None) -> Any:
            return {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "reviewThreads": {
                                "pageInfo": {"hasNextPage": False},
                                "nodes": [
                                    {
                                        "isResolved": False,
                                        "comments": {
                                            "pageInfo": {"hasNextPage": True},
                                            "nodes": [
                                                {
                                                    "author": {"login": "github-actions"},
                                                    "body": "x",
                                                },
                                            ],
                                        },
                                    }
                                ],
                            }
                        }
                    }
                }
            }

    threads = Truncated("o/r", "t").threads(7)
    assert len(threads) == 1
    assert threads[0]["incomplete"] is True
    assert ci_gate.codex_problems(threads) == []  # root is present and not Codex P0/P1


def test_review_threads_are_read_page_by_page() -> None:
    def page(resolved: bool, more: bool, cursor: str) -> dict[str, Any]:
        node = {
            "isResolved": resolved,
            "comments": {"nodes": [{"author": {"login": "chatgpt-codex-connector"}, "body": "b"}]},
        }
        threads = {"pageInfo": {"hasNextPage": more, "endCursor": cursor}, "nodes": [node]}
        return {"data": {"repository": {"pullRequest": {"reviewThreads": threads}}}}

    class Paged(GitHub):
        def __init__(self) -> None:
            super().__init__("o/r", "t")
            self.afters: list[Any] = []

        def call(self, method: str, path: str, body: Any = None) -> Any:
            self.afters.append(body["variables"]["after"])
            return page(True, True, "c1") if len(self.afters) == 1 else page(False, False, "")

    gh = Paged()
    assert [t["resolved"] for t in gh.threads(7)] == [True, False]
    assert gh.afters == [None, "c1"]


# A review run that ended without a review (#927): the reviewer could not run.
ENDED: dict[str, Any] = {
    "id": 42,
    "event": "pull_request_target",
    "head_sha": SHA,
    "status": "completed",
    "conclusion": "success",
    "run_attempt": 1,
    "run_started_at": "2026-10-17T08:00:00Z",
    "updated_at": "2026-10-17T08:10:00Z",
}


def _unreviewed(**run: Any) -> FakeGitHub:
    gh = FakeGitHub()
    gh.gates[SHA] = "automatic route: no OpenCode review of this commit yet"
    gh.review_list = []
    gh.produced = [{**ENDED, **run}]
    return gh


def test_the_sweep_re_runs_a_review_run_that_ended_without_a_review() -> None:
    gh = _unreviewed()
    sweep(gh, REQUIRED, "run")
    assert gh.reruns == ["/actions/runs/42/rerun"]
    assert gh.posted[-1][1] == "pending"
    assert gh.posted[-1][2] == (
        "automatic route: no OpenCode review of this commit yet; review re-run (2/3)"
    )


@pytest.mark.parametrize(
    "run",
    [
        {"status": "in_progress", "conclusion": None},  # still going
        {"conclusion": "cancelled"},  # a newer push replaced it
        {"run_attempt": ci_gate.REVIEW_RERUNS},  # attempts used up
        {"updated_at": "2999-01-01T00:00:00Z"},  # ended too recently
        {"updated_at": None},  # unreadable end: too recent
    ],
)
def test_the_sweep_leaves_a_review_run_it_should_not_re_run(run: dict[str, Any]) -> None:
    gh = _unreviewed(**run)
    sweep(gh, REQUIRED, "run")
    assert gh.reruns == []
    assert gh.posted == []  # the unchanged pending reason is not re-posted every sweep
    assert gh.gates[SHA] == "automatic route: no OpenCode review of this commit yet"


def test_a_skipped_label_run_does_not_hide_the_review_run() -> None:
    gh = _unreviewed()
    gh.produced.append({**ENDED, "id": 43, "conclusion": "skipped", "run_started_at": "2026-10-18"})
    sweep(gh, REQUIRED, "run")
    assert gh.reruns == ["/actions/runs/42/rerun"]


def test_an_event_driven_judgement_never_re_runs_the_review() -> None:
    gh = _unreviewed()
    auto(gh, 7, REQUIRED, "run")
    assert gh.reruns == []


def test_a_reviewed_head_is_never_re_run() -> None:
    gh = FakeGitHub()
    gh.gates[SHA] = "automatic route: no OpenCode review of this commit yet"
    gh.produced = [dict(ENDED)]
    sweep(gh, REQUIRED, "run")
    assert gh.reruns == []


def test_the_sweep_does_not_re_run_a_review_that_cannot_unblock_the_pr() -> None:
    gh = _unreviewed()
    gh.runs = [GREEN[0], {**GREEN[1], "conclusion": "failure"}]  # hygiene failed
    sweep(gh, REQUIRED, "run")
    assert gh.reruns == []
    gh = _unreviewed()
    gh.runs = [GREEN[0], {**GREEN[1], "status": "in_progress"}]  # tier 1 still running: may pass
    sweep(gh, REQUIRED, "run")
    assert gh.reruns == ["/actions/runs/42/rerun"]
    assert gh.posted[-1][2].endswith("review re-run (2/3)")  # shown before tier 1 still running


def test_the_sweep_spends_a_re_run_only_after_the_static_check_passed() -> None:
    """#1529: the review's preflight refuses a red or still-running `check`, so a re-run then
    spends an attempt to produce nothing."""
    gh = _unreviewed()
    gh.runs = [
        {"name": "check", "status": "in_progress", "conclusion": None, "started_at": None},
        GREEN[1],
    ]
    sweep(gh, REQUIRED, "run")
    assert gh.reruns == []
    assert gh.posted[-1][2] == "automatic route: `check` is still in_progress"
    gh = _unreviewed()
    gh.runs = [{**GREEN[0], "conclusion": "failure"}, GREEN[1]]
    sweep(gh, REQUIRED, "run")
    assert gh.reruns == []
    assert gh.posted == []  # revoke has already failed the gate; nothing to add


def test_an_unreadable_check_leaves_the_review_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """F3: the read sits inside the function, so a failed one cannot take the sweep down."""

    def check_runs(sha: str) -> list[dict[str, Any]]:
        raise urllib.error.URLError("connection reset")

    gh = _unreviewed()
    monkeypatch.setattr(gh, "check_runs", check_runs)
    assert ci_gate.rerun_review(gh, SHA) == ""
    assert gh.reruns == []


def test_a_failed_re_run_call_does_not_stop_the_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    gh = _unreviewed()
    original = gh.call

    def call(method: str, path: str, body: Any = None) -> Any:
        if path.endswith("/rerun"):
            raise urllib.error.URLError("connection reset")
        return original(method, path, body)

    monkeypatch.setattr(gh, "call", call)
    sweep(gh, REQUIRED, "run")
    assert gh.posted == []  # unchanged pending reason; the failed re-run is not a new verdict
    assert gh.gates[SHA] == "automatic route: no OpenCode review of this commit yet"


class _Commenting(FakeGitHub):
    """Also records PR comments and serves them back, like the conversation on GitHub."""

    def __init__(self) -> None:
        super().__init__()
        self.comments: list[dict[str, Any]] = []

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if method == "POST" and path == "/issues/7/comments":
            self.comments.append({"user": {"login": REVIEW_AUTHOR}, "body": body["body"]})
            return None
        return super().call(method, path, body)

    def pages(self, path: str, key: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        return list(self.comments) if path == "/issues/7/comments" else []


def _stale(monkeypatch: pytest.MonkeyPatch, problem: str) -> None:
    monkeypatch.setattr(
        "scripts.ci_pr_relevance.relevance_problems", lambda gh, pull, **k: [problem]
    )


def test_a_stale_relevance_verdict_fails_the_gate_and_says_why_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.ci_pr_relevance import STALE_VERDICT

    _stale(monkeypatch, f"{STALE_VERDICT}: #990 already does this; update the PR or close it")
    gh = _Commenting()
    assert _state(gh) == "failure"
    assert "#990 already does this" in gh.posted[0][2]
    assert len(gh.comments) == 1
    assert f"ppma-gate:relevance-failed sha={SHA}" in gh.comments[0]["body"]
    # The next sweep sees its own failure: neither the status nor the comment is repeated.
    gh.gates[SHA] = gh.posted[0][2]
    auto(gh, 7, REQUIRED, "run", wait=False)
    assert len(gh.posted) == 1
    assert len(gh.comments) == 1


def test_no_relevance_verdict_after_every_re_check_fails_the_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stale(monkeypatch, f"{ci_gate.RELEVANCE_EXHAUSTED} (3 requests)")
    gh = _Commenting()
    assert _state(gh) == "failure"
    assert len(gh.comments) == 1


def test_a_stale_pr_waiting_for_its_re_check_stays_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.ci_pr_relevance import MERGE_THRESHOLD, RECHECK

    _stale(monkeypatch, f"{MERGE_THRESHOLD}+ PRs merged since the last relevance review; {RECHECK}")
    gh = _Commenting()
    assert _state(gh) == "pending"
    assert gh.comments == []


def test_a_stale_reason_saying_concluded_still_fails_the_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # F11: only tier 1's own wording is a revoke; model text is not.
    from scripts.ci_pr_relevance import STALE_VERDICT

    _stale(monkeypatch, f"{STALE_VERDICT}: the work concluded in #55; update the PR or close it")
    gh = _Commenting()
    assert _state(gh) == "failure"


def test_a_failure_comment_that_did_not_land_is_retried_by_the_next_judgement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # F12: the status is already the failure; the missing comment is still written.
    from scripts.ci_pr_relevance import STALE_VERDICT

    problem = f"{STALE_VERDICT}: #990 already does this; update the PR or close it"
    _stale(monkeypatch, problem)
    gh = _Commenting()
    gh.gates[SHA] = f"automatic route: {problem}"[:140]
    auto(gh, 7, REQUIRED, "run", wait=False)
    assert gh.posted == []
    assert len(gh.comments) == 1
