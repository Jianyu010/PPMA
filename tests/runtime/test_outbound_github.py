"""The GitHub draft-pull-request target: token handling and deterministic retries (#1826)."""

import base64
import json
import subprocess
import urllib.request
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ppma.common.delivery import DeliveryRequest, PromotionRequest
from ppma.runtime.outbound_github import (
    TOKEN_ENV,
    GitHubPullRequestTarget,
    _github_api,
)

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
        self.message: str | None = None
        self.push_error: Exception | None = None
        self.remote: str | None = None

    def __call__(self, workspace: Path, args: list[str], env: Mapping[str, str]) -> str:
        self.calls.append(list(args))
        self.env = env
        if args[0] == "apply":
            self.applied = Path(args[-1]).read_bytes()
        if args[0] == "commit":
            self.message = Path(args[-1]).read_text(encoding="utf-8")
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
        commit: tuple[int, Any] = (200, {"sha": "a" * 40}),
        default_branch: tuple[int, Any] = (200, {"default_branch": "main"}),
        pull: tuple[int, Any] = (201, {"html_url": _PR_URL}),
        existing: tuple[int, Any] | None = None,
        pull_reads: list[tuple[int, Any]] | None = None,
        graphql: tuple[int, Any] = (200, {"data": {}}),
    ) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.commit = commit
        self.default_branch = default_branch
        self.pull = pull
        self.existing = existing
        # Each GET of one pull request pops the next scripted read; the last read repeats.
        self.pull_reads = list(pull_reads or [])
        self.graphql = graphql

    def __call__(
        self, method: str, url: str, token: str, payload: Mapping[str, Any] | None
    ) -> tuple[int, Any]:
        self.calls.append((method, url, payload))
        if "/graphql" in url:
            return self.graphql
        if method == "GET" and "/pulls?" in url:
            return self.existing if self.existing is not None else (200, [])
        if method == "GET" and "/pulls/" in url:
            if not self.pull_reads:
                return (200, {})
            return self.pull_reads.pop(0) if len(self.pull_reads) > 1 else self.pull_reads[0]
        if method == "GET" and "/commits/" in url:
            return self.commit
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
    assert receipt.withheld is not None, "a draft PR is published, not activated (#2211)"
    assert receipt.withheld.kind == "draft"
    assert receipt.withheld.expected_head == _COMMIT
    assert git.applied == _PATCH, "the collected patch is what gets applied"
    apply = next(call for call in git.calls if call[0] == "apply")
    assert "--index" in apply, "the patch is staged directly, so .gitignore cannot drop a file"
    assert not any(call[0] == "add" for call in git.calls)
    commit = next(call for call in git.calls if call[0] == "commit")
    assert commit[:3] == ["commit", "-q", "-F"], "a long body must not travel on the command line"
    assert git.message is not None
    assert "Fix the lock" in git.message
    assert f"Mission: {_DISPATCH}" in git.message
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

    header = git.env["GIT_CONFIG_VALUE_1"]
    assert header.startswith("Authorization: Basic "), "Git's HTTP endpoint rejects a bearer token"
    assert base64.b64decode(header.removeprefix("Authorization: Basic ")).decode("ascii") == (
        f"x-access-token:{_TOKEN}"
    )
    assert TOKEN_ENV not in git.env, "the child never inherits the token variable"
    argv = [" ".join(call) for call in git.calls]
    assert all(_TOKEN not in line for line in argv)
    assert "https://github.com/owner/repo.git" in argv[1]


@pytest.mark.anyio
async def test_the_child_git_reads_no_owner_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_DIR", "C:/owner/repo/.git")
    monkeypatch.setenv("GIT_WORK_TREE", "C:/owner/repo")
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'commit.gpgsign'='true'")
    git, api = _Git(), _Api()
    await _target(git, api).deliver(_request())

    assert git.env["GIT_CONFIG_COUNT"] == "4"
    assert (git.env["GIT_CONFIG_KEY_2"], git.env["GIT_CONFIG_VALUE_2"]) == (
        "commit.gpgsign",
        "false",
    )
    assert git.env["GIT_CONFIG_KEY_3"] == "core.hooksPath"
    assert "no-hooks" in git.env["GIT_CONFIG_VALUE_3"]
    assert git.env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert git.env["GIT_CONFIG_GLOBAL"].endswith("empty.gitconfig")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_CONFIG_PARAMETERS"):
        assert name not in git.env, f"{name} must not point the delivery at the owner's repository"


class _Response:
    """A minimal ``urlopen`` response, enough for ``_github_api`` to read."""

    status = 200

    def read(self, size: int) -> bytes:
        return b"{}"

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def test_the_github_request_declares_a_json_body(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[urllib.request.Request] = []

    def fake_urlopen(request: urllib.request.Request, timeout: float) -> _Response:
        captured.append(request)
        return _Response()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    status, _ = _github_api("POST", "https://api.github.com/x", _TOKEN, {"draft": True})

    assert status == 200
    assert captured[0].get_header("Content-type") == "application/json"
    sent_body = captured[0].data
    assert isinstance(sent_body, bytes)
    assert json.loads(sent_body) == {"draft": True}
    assert captured[0].get_header("Authorization") == f"Bearer {_TOKEN}"


@pytest.mark.anyio
async def test_a_base_that_is_not_on_github_is_refused_without_retrying() -> None:
    git, api = _Git(), _Api(commit=(404, {"message": "Not Found"}))
    receipt = await _target(git, api).deliver(_request())

    assert receipt.ok is False
    assert receipt.retryable is False
    assert "push that commit first" in receipt.message
    assert git.calls == [], "nothing is fetched when the base does not exist"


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
    """The raw token, the encoded credential and the header that carries them all go (#1883 F3)."""
    credential = base64.b64encode(f"x-access-token:{_TOKEN}".encode()).decode("ascii")
    git = _Git()
    git.push_error = subprocess.SubprocessError(
        f"denied {_TOKEN} via Authorization: Basic {credential}"
    )
    receipt = await _target(git, _Api()).deliver(_request())
    assert receipt.ok is False
    assert _TOKEN not in receipt.message
    assert credential not in receipt.message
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


# --- Promoting a draft PR (#2211) ----------------------------------------------------------

_PULL = {
    "state": "open",
    "draft": True,
    "node_id": "PR_node_9",
    "head": {"sha": _COMMIT, "repo": {"full_name": "owner/repo"}},
}
_READY = {**_PULL, "draft": False}


def _promotion(**overrides: Any) -> PromotionRequest:
    values: dict[str, Any] = {
        "delivery_id": "delivery-1",
        "space": "me",
        "dispatch_id": _DISPATCH,
        "target": "github://owner/repo",
        "kind": "draft",
        "url": _PR_URL,
        "expected_head": _COMMIT,
    }
    values.update(overrides)
    return PromotionRequest(**values)


@pytest.mark.anyio
async def test_a_promotion_marks_the_draft_ready_and_verifies_the_readback() -> None:
    api = _Api(pull_reads=[(200, _PULL), (200, _READY)])
    receipt = await _target(_Git(), api).promote(_promotion())

    assert receipt.ok is True, receipt.message
    assert receipt.url == _PR_URL
    method, _, payload = next(call for call in api.calls if "/graphql" in call[1])
    assert method == "POST"
    assert "markPullRequestReadyForReview" in payload["query"]
    assert payload["variables"] == {"id": "PR_node_9"}
    assert api.calls[-1][0] == "GET", "success is what the read-back establishes (ADR-0051)"


@pytest.mark.anyio
async def test_a_pull_request_already_ready_is_a_no_op() -> None:
    api = _Api(pull_reads=[(200, _READY)])
    receipt = await _target(_Git(), api).promote(_promotion())

    assert receipt.ok is True
    assert not any("/graphql" in call[1] for call in api.calls)


@pytest.mark.anyio
async def test_a_changed_head_refuses_the_promotion() -> None:
    moved = {**_PULL, "head": {"sha": "c" * 40, "repo": {"full_name": "owner/repo"}}}
    api = _Api(pull_reads=[(200, moved)])
    receipt = await _target(_Git(), api).promote(_promotion())

    assert receipt.ok is False
    assert receipt.retryable is False
    assert "head changed" in receipt.message
    assert not any("/graphql" in call[1] for call in api.calls)


@pytest.mark.anyio
async def test_a_graphql_error_refuses_the_promotion() -> None:
    api = _Api(
        pull_reads=[(200, _PULL)],
        graphql=(200, {"errors": [{"message": "Could not resolve to a node"}]}),
    )
    receipt = await _target(_Git(), api).promote(_promotion())

    assert receipt.ok is False
    assert "Could not resolve to a node" in receipt.message


@pytest.mark.anyio
async def test_a_promotion_that_reads_back_as_a_draft_is_refused() -> None:
    api = _Api(pull_reads=[(200, _PULL), (200, _PULL)])
    receipt = await _target(_Git(), api).promote(_promotion())

    assert receipt.ok is False
    assert receipt.retryable is True
    assert "no completed promotion" in receipt.message


@pytest.mark.anyio
async def test_a_promotion_needs_the_token_and_the_published_head() -> None:
    api = _Api(pull_reads=[(200, _PULL)])
    refused = await _target(_Git(), api, token=None).promote(_promotion())
    assert refused.ok is False
    assert TOKEN_ENV in refused.message
    assert api.calls == []

    api = _Api(pull_reads=[(200, _PULL)])
    refused = await _target(_Git(), api).promote(_promotion(expected_head=None))
    assert refused.ok is False
    assert "published head" in refused.message
    assert api.calls == []


@pytest.mark.anyio
async def test_a_promotion_refuses_another_repository_or_kind() -> None:
    api = _Api(pull_reads=[(200, _PULL)])
    target = _target(_Git(), api)
    refused = await target.promote(_promotion(url="https://github.com/other/repo/pull/9"))
    assert refused.ok is False
    assert "another repository" in refused.message
    refused = await target.promote(_promotion(kind="unlisted"))
    assert refused.ok is False
    assert "cannot activate" in refused.message
    assert api.calls == []
