"""Offline safety tests for mission checkout preparation."""

import subprocess
from pathlib import Path

import pytest

from ppma.missions.checkout import (
    repository_key,
    stage_approved_checkout,
    stage_checkout,
    work_repository,
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-q")
    _git(source, "config", "user.name", "Test")
    _git(source, "config", "user.email", "test@example.com")
    (source / "tracked.txt").write_text("approved")
    _git(source, "add", "tracked.txt")
    _git(source, "commit", "-qm", "initial")
    (source / "untracked-token").write_text("secret")
    return source


def test_exports_only_tracked_revision(repository: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    checkout = stage_checkout(repository, workspace)
    assert (checkout / "tracked.txt").read_text() == "approved"
    assert not (checkout / ".git").exists()
    assert not (checkout / "untracked-token").exists()


def test_refuses_existing_destination(repository: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "repo").mkdir()
    with pytest.raises(FileExistsError):
        stage_checkout(repository, workspace)


def test_refuses_symlinks(repository: Path, tmp_path: Path) -> None:
    (repository / "escape").symlink_to("/etc/passwd")
    _git(repository, "add", "escape")
    _git(repository, "commit", "-qm", "add symlink")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with pytest.raises(ValueError, match="unsafe checkout entry"):
        stage_checkout(repository, workspace)
    assert not (workspace / "repo").exists()


def test_refuses_workspace_symlink(repository: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "actual"
    workspace.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(workspace, target_is_directory=True)
    with pytest.raises(ValueError, match="existing directories"):
        stage_checkout(repository, alias)


def test_preserves_executable_bit(repository: Path, tmp_path: Path) -> None:
    executable = repository / "run.sh"
    executable.write_text("#!/bin/sh\\nexit 0\\n")
    executable.chmod(0o755)
    _git(repository, "add", "run.sh")
    _git(repository, "commit", "-qm", "add executable")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    staged = stage_checkout(repository, workspace)
    assert (staged / "run.sh").stat().st_mode & 0o777 == 0o755


def test_rejects_invalid_timeout(repository: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with pytest.raises(ValueError, match="timeout must be positive"):
        stage_checkout(repository, workspace, timeout=0)


def test_work_repository_reads_the_github_work_keys() -> None:
    assert work_repository("code://github/Owner/Repo/issues/12") == "owner/repo"
    assert work_repository("code://github/owner/repo/pulls/7") == "owner/repo"
    assert work_repository(None) is None
    assert work_repository("") is None
    assert work_repository("code://github/owner/repo/issues/") is None
    assert work_repository("note://local/item") is None
    assert work_repository("code://gitlab/owner/repo/issues/1") is None


def test_repository_key_rejects_a_non_key() -> None:
    assert repository_key("Owner/Repo") == "owner/repo"
    with pytest.raises(ValueError, match="owner/name"):
        repository_key("owner")
    with pytest.raises(ValueError, match="owner/name"):
        repository_key("owner/repo/extra")


def test_approved_checkout_stages_only_an_approved_repository(
    repository: Path, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    assert stage_approved_checkout("code://github/owner/repo/issues/1", {}, workspace) is None
    assert not (workspace / "repo").exists()
    assert (
        stage_approved_checkout(
            "code://github/other/repo/issues/1", {"owner/repo": repository}, workspace
        )
        is None
    )
    assert not (workspace / "repo").exists()
    staged = stage_approved_checkout(
        "code://github/Owner/Repo/issues/1", {"owner/repo": repository}, workspace
    )
    assert staged == workspace / "repo"
    assert (staged / "tracked.txt").read_text() == "approved"
    assert not (staged / "untracked-token").exists()


def test_approved_checkout_keeps_a_resumed_checkout(repository: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "repo").mkdir()
    (workspace / "repo" / "in-progress.txt").write_text("kept")
    staged = stage_approved_checkout(
        "code://github/owner/repo/issues/1", {"owner/repo": repository}, workspace
    )
    assert staged == workspace / "repo"
    assert (staged / "in-progress.txt").read_text() == "kept"
    assert not (staged / "tracked.txt").exists()
