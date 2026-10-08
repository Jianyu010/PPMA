"""Tests for the job sandbox (``ppma.agents.sandbox``)."""

from pathlib import Path

import pytest

from ppma.agents.sandbox import Sandbox


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path)


def test_create_returns_workspace_dir(sandbox: Sandbox) -> None:
    path = sandbox.create("job-1")
    assert path == sandbox.path("job-1")
    assert path.is_dir()


def test_create_makes_private_dir(sandbox: Sandbox) -> None:
    path = sandbox.create("job-1")
    assert path.stat().st_mode & 0o777 == 0o700


def test_create_existing_dir_raises(sandbox: Sandbox) -> None:
    sandbox.create("job-1")
    with pytest.raises(FileExistsError):
        sandbox.create("job-1")


@pytest.mark.parametrize("job_id", ["../escape", "a/b", "a.b", "", ".", "..", "with space"])
def test_create_rejects_traversal(sandbox: Sandbox, job_id: str) -> None:
    with pytest.raises(ValueError, match="invalid job id"):
        sandbox.create(job_id)


def test_remove_deletes_tree(sandbox: Sandbox) -> None:
    path = sandbox.create("job-1")
    (path / "out.txt").write_text("x")
    sandbox.remove("job-1")
    assert not path.exists()


def test_remove_missing_is_noop(sandbox: Sandbox) -> None:
    sandbox.remove("never-created")


def test_path_does_not_create(sandbox: Sandbox) -> None:
    assert not sandbox.path("job-1").exists()
