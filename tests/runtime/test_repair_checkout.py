"""A real local Git remote proves repair preparation and fast-forward publication (#2003)."""

import subprocess
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from ppma.missions.checkout import CheckoutHarness
from ppma.runtime import repair_checkout as preparation
from ppma.runtime.outbound_github import GitHubPullRequestTarget, _git
from tests.missions.test_checkout import _envelope, _RecordingHarness
from tests.runtime.test_outbound import _Wired
from tests.runtime.test_outbound_github import _PR_URL, _Api, _request
from tests.runtime.test_publication_updates import UpdateApi


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), "-c", "commit.gpgsign=false", *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.strip()


@pytest.mark.anyio
async def test_repair_gets_pr_head_and_appends_on_the_same_remote_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, source, workspace = (tmp_path / name for name in ("remote", "source", "workspace"))
    for path in (remote, source, workspace):
        path.mkdir()
    git(remote, "init", "--bare", "-q")
    git(source, "init", "-b", "main", "-q")
    git(source, "config", "user.name", "Test")
    git(source, "config", "user.email", "test@example.invalid")
    (source / "file.txt").write_text("base\n", encoding="utf-8")
    git(source, "add", ".")
    git(source, "commit", "-qm", "base")
    base = git(source, "rev-parse", "HEAD")
    git(source, "remote", "add", "origin", str(remote))
    git(source, "push", "origin", "main")

    def local_git(path: Path, args: list[str], env: Mapping[str, str]) -> str:
        args = [str(remote) if arg == "https://github.com/owner/repo.git" else arg for arg in args]
        return _git(path, args, env)

    (source / "file.txt").write_text("first change\n", encoding="utf-8")
    patch = (git(source, "diff", "--binary") + "\n").encode()
    initial_request = _request(base=base, patch=patch)
    initial = await GitHubPullRequestTarget(
        token=lambda: "fake", run_git=local_git, api=_Api()
    ).deliver(initial_request)
    assert initial.ok, initial.message
    assert initial.commit
    wired = _Wired()
    wired.target.receipt = initial
    recorded = await wired.request()
    assert recorded.branch == initial_request.branch
    # PPMA prepares that published PR head, not the approved source's older main.
    api = UpdateApi(head=initial.commit, branch=initial_request.branch)
    monkeypatch.setenv("PPMA_GITHUB_TOKEN", "fake")
    monkeypatch.setattr(preparation, "_git", local_git)
    monkeypatch.setattr(preparation, "_github_api", api)
    inner = _RecordingHarness()
    envelope = replace(_envelope(workspace), work="code://github/owner/repo/pulls/9", space="me")
    repositories = {"owner/repo": source}
    harness = CheckoutHarness(
        inner,
        repositories,
        code=True,
        prepare=preparation.RepairCheckout(repositories, enabled=True, state=wired.state),
    )
    await harness.run(envelope)
    repo = workspace / "repo"
    assert git(repo, "rev-parse", "HEAD") == initial.commit
    assert (repo / "file.txt").read_text(encoding="utf-8") == "first change\n"
    assert not git(repo, "remote")
    assert "fake" not in (repo / ".git" / "config").read_text(encoding="utf-8")
    (repo / "file.txt").write_text("repair\n", encoding="utf-8")
    await harness.run(envelope)  # resuming must not erase the uncommitted repair
    assert (repo / "file.txt").read_text(encoding="utf-8") == "repair\n"
    repair = (git(repo, "diff", "--binary", "HEAD") + "\n").encode()
    request = replace(
        initial_request,
        base=initial.commit,
        patch=repair,
        update_url=_PR_URL,
        expected_head=initial.commit,
        title="Repair CI",
    )
    updated = await GitHubPullRequestTarget(
        token=lambda: "fake", run_git=local_git, api=api
    ).deliver(request)
    assert updated.ok, updated.message
    assert updated.commit
    assert git(remote, "rev-parse", f"{initial_request.branch}^") == initial.commit
    assert git(remote, "show", f"{initial_request.branch}:file.txt") == "repair"
    assert not any(method == "POST" for method, _, _ in api.calls)


@pytest.mark.anyio
async def test_nonapproved_work_never_calls_the_remote_preparer(tmp_path: Path) -> None:
    def forbidden(*args: Any) -> None:
        raise AssertionError("unapproved remote access")

    inner = _RecordingHarness()
    envelope = replace(_envelope(tmp_path), work="code://github/other/repo/pulls/9")
    harness = CheckoutHarness(
        inner,
        {},
        code=True,
        prepare=preparation.RepairCheckout({}, enabled=True, prepare=forbidden),
    )
    await harness.run(envelope)
    assert inner.envelopes == [envelope]


def test_unmarked_existing_work_is_never_overwritten(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "keep.txt").write_text("my uncommitted repair", encoding="utf-8")
    envelope = replace(_envelope(tmp_path), work="code://github/owner/repo/pulls/9")
    with pytest.raises(ValueError, match="refusing to overwrite"):
        preparation.prepare_pr_checkout(envelope, "owner/repo", "9")
    assert (repo / "keep.txt").read_text(encoding="utf-8") == "my uncommitted repair"


def test_branch_prefix_without_recorded_publication_never_fetches_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_GITHUB_TOKEN", "fake")
    monkeypatch.setattr(preparation, "_github_api", UpdateApi())

    def forbidden(*args: Any) -> str:
        raise AssertionError("git must not run")

    monkeypatch.setattr(preparation, "_git", forbidden)
    envelope = replace(_envelope(tmp_path), work="code://github/owner/repo/pulls/9", space="me")
    with pytest.raises(ValueError, match="recorded delivery"):
        preparation.prepare_pr_checkout(envelope, "owner/repo", "9")


def test_changed_remote_head_is_not_authorized_by_an_older_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_GITHUB_TOKEN", "fake")
    api = UpdateApi(head="c" * 40)
    monkeypatch.setattr(preparation, "_github_api", api)

    def forbidden(*args: Any) -> str:
        raise AssertionError("git must not run")

    monkeypatch.setattr(preparation, "_git", forbidden)
    envelope = replace(_envelope(tmp_path), work="code://github/owner/repo/pulls/9", space="me")
    known = ((_PR_URL, api.branch, "a" * 40),)
    with pytest.raises(ValueError, match="recorded delivery"):
        preparation.prepare_pr_checkout(envelope, "owner/repo", "9", known)
    assert not (tmp_path / "repo").exists()
