"""Offline acceptance for opt-in automated scenario admission.

The maintainer-ready path remains the default when AUTO_ADMISSION_ENABLED is unset.
"""

from __future__ import annotations

from typing import Any

import pytest

from scripts.ci_gate import GitHub, auto_guard, auto_policy_problems, finish, trusted_tier1

SHA = "a" * 40
REQUIRED = ["check", "hygiene", "ci-integrity"]


@pytest.fixture(autouse=True)
def approved_cross_repo_author(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTO_ADMISSION_ALLOWED_AUTHORS", "writer")


class FakeAutoGitHub(GitHub):
    def __init__(self) -> None:
        super().__init__("Jianyu010/PPMA", "fake")
        self.pr: dict[str, Any] = {
            "number": 23,
            "state": "open",
            "draft": False,
            "mergeable": True,
            "user": {"login": "writer"},
            "head": {"sha": SHA, "repo": {"full_name": "Jianyu010/PPMA"}},
            "base": {"ref": "main"},
            "labels": [],
        }
        self.files = ["src/ppma/safe.py", "tests/test_safe.py"]
        self.role_name = "write"
        self.companions: list[dict[str, Any]] = []
        self.statuses: list[tuple[str, str, str]] = []
        self.runs = [
            {
                "name": name,
                "status": "completed",
                "conclusion": "success",
                "started_at": "2026-10-16T07:12:00Z",
                "head_sha": SHA,
                "app": {"slug": "github-actions"},
            }
            for name in REQUIRED
        ]

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if path.startswith("/pulls/23/files"):
            return [{"filename": p} for p in self.files]
        if path == "/pulls/23":
            return self.pr
        if path.startswith("/collaborators/"):
            return {"role_name": self.role_name}
        if path.startswith("/commits/") and path.endswith("/pulls?per_page=100"):
            return self.companions
        if "/check-runs" in path:
            return {"check_runs": self.runs}
        if path.startswith("/statuses/"):
            self.statuses.append((path, body["state"], body["description"]))
            return None
        raise AssertionError(f"unhandled API call: {method} {path}")


def test_no_human_label_required_for_low_risk_green_pr() -> None:
    gh = FakeAutoGitHub()
    assert auto_guard(gh, 23, SHA, REQUIRED, "run")
    assert gh.statuses[-1][1] == "pending"
    finish(gh, 23, SHA, "success", "run", REQUIRED, auto=True, auto_enabled=True)
    assert gh.statuses[-1][1] == "success"
    assert "automatic" in gh.statuses[-1][2] or "auto" in gh.statuses[-1][2]


def test_flag_off_never_approves_even_valid_evidence() -> None:
    gh = FakeAutoGitHub()
    finish(gh, 23, SHA, "success", "run", REQUIRED, auto=True, auto_enabled=False)
    assert gh.statuses[-1][1] == "failure"


def test_tier1_revocation_fails_auto_finish() -> None:
    gh = FakeAutoGitHub()
    gh.runs[0]["conclusion"] = "failure"
    finish(gh, 23, SHA, "success", "run", REQUIRED, auto=True, auto_enabled=True)
    assert gh.statuses[-1][1] == "failure"


def test_forged_app_or_mismatched_sha_does_not_satisfy_checks() -> None:
    gh = FakeAutoGitHub()
    gh.runs[0]["app"] = {"slug": "untrusted-app"}
    assert "check" in trusted_tier1(gh, SHA, REQUIRED)[0]
    gh.runs[0]["app"] = {"slug": "github-actions"}
    gh.runs[0]["head_sha"] = "b" * 40
    assert "check" in trusted_tier1(gh, SHA, REQUIRED)[0]


def test_edit_must_recheck_hygiene_after_updated_at() -> None:
    gh = FakeAutoGitHub()
    assert trusted_tier1(gh, SHA, REQUIRED, "2026-10-16T08:00:00Z") == [
        "\x60hygiene\x60 has not run on this commit"
    ]


def test_contract_ci_and_dependency_changes_always_escalate() -> None:
    gh = FakeAutoGitHub()
    for path in (
        ".github/workflows/gate.yml", "contracts/api.yaml", "ci/suite.ref",
        "scripts/ci_gate.py", "Makefile", "uv.lock", "docs/adr/0021.md",
    ):
        gh.files = [path]
        assert auto_policy_problems(gh, gh.pr)
        finish(gh, 23, SHA, "success", "run", REQUIRED, auto=True, auto_enabled=True)
        assert gh.statuses[-1][1] == "failure"


def test_fork_read_only_author_conflict_and_shared_sha_escalate() -> None:
    gh = FakeAutoGitHub()
    gh.pr["head"]["repo"]["full_name"] = "outsider/PPMA"
    assert auto_policy_problems(gh, gh.pr)
    gh.pr["head"]["repo"]["full_name"] = "Jianyu010/PPMA"
    gh.role_name = "read"
    assert auto_policy_problems(gh, gh.pr)
    gh.role_name = "write"
    gh.pr["mergeable"] = None
    assert auto_policy_problems(gh, gh.pr)
    gh.pr["mergeable"] = True
    gh.companions = [
        {"number": 24, "state": "open", "head": {"sha": SHA}}
    ]
    assert auto_policy_problems(gh, gh.pr)


def test_missing_files_or_invalid_inventory_never_qualifies() -> None:
    gh = FakeAutoGitHub()
    gh.files = []
    assert auto_policy_problems(gh, gh.pr)


def test_stale_head_not_started() -> None:
    gh = FakeAutoGitHub()
    assert not auto_guard(gh, 23, "b" * 40, REQUIRED, "run")
    assert not gh.statuses


def test_failed_tier1_never_starts_scenarios() -> None:
    gh = FakeAutoGitHub()
    gh.runs[1]["conclusion"] = "failure"
    assert not auto_guard(gh, 23, SHA, REQUIRED, "run")
    assert gh.statuses[-1][1] == "failure"


def test_scenario_failure_blocks_even_if_all_other_facts_pass() -> None:
    gh = FakeAutoGitHub()
    finish(gh, 23, SHA, "failure", "run", REQUIRED, auto=True, auto_enabled=True)
    assert gh.statuses[-1][1] == "failure"


def test_unapproved_author_cannot_access_cross_repo_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AUTO_ADMISSION_ALLOWED_AUTHORS", raising=False)
    gh = FakeAutoGitHub()
    assert auto_policy_problems(gh, gh.pr)
    assert not auto_guard(gh, 23, SHA, REQUIRED, "run")
