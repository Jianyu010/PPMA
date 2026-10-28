"""The GitHub draft-pull-request target: token handling and deterministic retries (#1826)."""

import subprocess
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ppma.common.delivery import DeliveryRequest
from ppma.runtime.outbound_github import TOKEN_ENV, GitHubPullRequestTarget

_NOW = datetime(2026, 10, 28, 9, 0, tzinfo=UTC)
_DISPATCH = "01K8Z3Q4R5S6T7V8W9X0Y1Z2A3"
_TOKEN = "ghp_secret-token"
_PATCH = b"diff --git a/lock.py b/lock.py\n+fixed\n"
_COMMIT = "b" * 40
_PR_URL = "https://github.com/owner/repo/pull/9"


def _request(**overrides: Any) -> DeliveryRequest:
    values: dict[str, Any] = {
        "delivery_id": "delivery-1",
        "space": "me",
        "dispatch_id": _DISPATCH,
        "target": "github://owner/repo",
        "repository": "owner/repo",
        "base": "a" * 40,
        "branch": "ppma/mission/01K8Z3Q4R5S6T7V8W9X0Y1Z2A3",
        "title": "Fix the lock",
        "body": "The nightly run leaves it open.",
        "patch": _PATCH,
        "created_at": _NOW,
    }
    values.update(overrides)
    return DeliveryRequest(**values)


class _Git:
    """A scripted ``git``: records argv and environment, fails where the test says."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.env: Mapping[str, str] = {}
        self.applied = b""
        self.push_error: Exception | None = None
        self.remote: str | None = None

    def __call__(self, workspace: Path, args: list[str], env: Mapping[str, str]) -> str:
        self.calls.append(list(args))
        self.env = env
        if args[0] == "apply":
            self.applied = Path(args[-1]).read_bytes()
        if args[0] == "rev-parse":
            return f"{_COMMIT}\n"
        if args[0] == "status":
            return " M lock.py\n"
        if args[0] == "push":
            if self.push_error is not None:
                raise self.push_error
            return ""
        if args[0] == "ls-remote":
            branch = args[2].removeprefix("refs/heads/")
            return f"{self.remote}\trefs/heads/{branch}\n" if self.remote else ""
        return ""


class _Api:
    """A scripted GitHub API: one default-branch read, then the pull-request calls."""

    def __init__(
        self,
        *,
        default_branch: tuple[int, Any] = (200, {"default_branch": "main"}),
        pull: tuple[int, Any] = (201, {"html_url": _PR_URL}),
        existing: tuple[int, Any] | None = None,
    ) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.default_branch = default_branch
        self.pull = pull
        self.existing = existing

    def __call__(
        self, method: str, url: str, token: str, payload: Mapping[str, Any] | None
    ) -> tuple[int, Any]:
        self.calls.append((method, url, payload))
        if method == "GET" and "/pulls?" in url:
            return self.existing if self.existing is not None else (200, [])
        if method == "GET":
            return self.default_branch
        return self.pull


def _target(git: _Git, api: _Api, token: str | None = _TOKEN) -> GitHubPullRequestTarget:
    return GitHubPullRequestTarget(token=lambda: token, run_git=git, api=api)


def test_repository_reads_a_github_target() -> None:
    target = GitHubPullRequestTarget()
    assert target.repository("github://Owner/Repo") == "owner/repo"
    assert target.repository("github://owner/repo?base=release") == "owner/repo"


@pytest.mark.parametrize(
    "target",
    [
        "github://owner",
        "github://owner/repo/extra",
        "https://github.com/owner/repo",
        "github://owner/repo?branch=dev",
        "github://owner/repo?base=",
        "github://owner/../repo",
    ],
)
def test_a_malformed_target_is_refused(target: str) -> None:
    with pytest.raises(ValueError, match=r"github target|invalid base branch|not a github"):
        GitHubPullRequestTarget().repository(target)


@pytest.mark.anyio
async def test_a_missing_token_refuses_before_any_network_call() -> None:
    git, api = _Git(), _Api()
    receipt = await _target(git, api, token=None).deliver(_request())
    assert receipt.ok is False
    assert receipt.retryable is False
    assert TOKEN_ENV in receipt.message
    assert git.calls == []
    assert api.calls == []


@pytest.mark.anyio
async def test_a_delivery_pushes_a_branch_and_opens_a_draft_pull_request() -> None:
    git, api = _Git(), _Api()
    receipt = await _target(git, api).deliver(_request())

    assert receipt.ok is True
    assert receipt.url == _PR_URL
    assert receipt.commit == _COMMIT
    assert git.applied == _PATCH, "the collected patch is what gets applied"
    push = ["push", "origin", "HEAD:refs/heads/ppma/mission/01K8Z3Q4R5S6T7V8W9X0Y1Z2A3"]
    assert push in git.calls

    method, url, payload = api.calls[-1]
    assert (method, url) == ("POST", "https://api.github.com/repos/owner/repo/pulls")
    assert payload is not None
    assert payload["draft"] is True, "PPMA never opens a ready-to-merge PR"
    assert payload["head"] == "ppma/mission/01K8Z3Q4R5S6T7V8W9X0Y1Z2A3"
    assert payload["base"] == "main"
    assert "Delivered by PPMA" in str(payload["body"])


@pytest.mark.anyio
async def test_the_token_travels_in_git_env_not_in_argv_or_the_remote() -> None:
    git, api = _Git(), _Api()
    await _target(git, api).deliver(_request())

    assert git.env["GIT_CONFIG_VALUE_1"] == f"Authorization: Bearer {_TOKEN}"
    assert TOKEN_ENV not in git.env, "the child never inherits the token variable"
    argv = [" ".join(call) for call in git.calls]
    assert all(_TOKEN not in line for line in argv)
    assert "https://github.com/owner/repo.git" in argv[1]


@pytest.mark.anyio
async def test_a_retry_that_finds_its_own_commit_on_the_branch_is_a_no_op() -> None:
    git, api = _Git(), _Api()
    git.push_error = subprocess.CalledProcessError(1, ["git", "push"])
    git.remote = _COMMIT
    receipt = await _target(git, api).deliver(_request())
    assert receipt.ok is True


@pytest.mark.anyio
async def test_a_branch_with_other_content_is_refused_and_not_retried() -> None:
    git, api = _Git(), _Api()
    git.push_error = subprocess.CalledProcessError(1, ["git", "push"])
    git.remote = "c" * 40
    receipt = await _target(git, api).deliver(_request())
    assert receipt.ok is False
    assert receipt.retryable is False
    assert "already exists with different content" in receipt.message


@pytest.mark.anyio
async def test_an_existing_pull_request_is_adopted_instead_of_duplicated() -> None:
    git = _Git()
    api = _Api(
        pull=(422, {"message": "A pull request already exists"}),
        existing=(200, [{"html_url": _PR_URL}]),
    )
    receipt = await _target(git, api).deliver(_request())
    assert receipt.ok is True
    assert receipt.url == _PR_URL


@pytest.mark.anyio
async def test_a_server_error_is_retryable() -> None:
    git = _Git()
    api = _Api(default_branch=(500, {"message": "unavailable"}))
    receipt = await _target(git, api).deliver(_request())
    assert receipt.ok is False
    assert receipt.retryable is True


@pytest.mark.anyio
async def test_a_rejected_credential_is_not_retried() -> None:
    """A bad token gets no better by asking again, so the owner must fix it."""
    git, api = _Git(), _Api(default_branch=(401, {"message": "Bad credentials"}))
    receipt = await _target(git, api).deliver(_request())
    assert receipt.ok is False
    assert receipt.retryable is False
    assert git.calls == [], "a rejected credential writes nothing to the repository"


@pytest.mark.anyio
async def test_a_message_never_contains_the_token() -> None:
    git = _Git()
    git.push_error = subprocess.SubprocessError(f"denied {_TOKEN}")
    receipt = await _target(git, _Api()).deliver(_request())
    assert receipt.ok is False
    assert _TOKEN not in receipt.message
    assert "***" in receipt.message


@pytest.mark.anyio
async def test_the_target_and_the_dispatch_must_name_the_same_repository() -> None:
    receipt = await _target(_Git(), _Api()).deliver(_request(repository="other/repo"))
    assert receipt.ok is False
    assert "another repository" in receipt.message


@pytest.mark.anyio
async def test_a_delivery_with_no_recorded_repository_is_refused() -> None:
    receipt = await _target(_Git(), _Api()).deliver(_request(repository=None))
    assert receipt.ok is False
    assert "another repository" in receipt.message
