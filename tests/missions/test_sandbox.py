"""Tests for the dispatch sandbox (``ppma.missions.sandbox``)."""

from pathlib import Path

import pytest

from ppma.missions.sandbox import Sandbox


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path)


def test_create_returns_workspace_dir(sandbox: Sandbox) -> None:
    path = sandbox.create("dispatch-1")
    assert path == sandbox.path("dispatch-1")
    assert path.is_dir()


def test_create_makes_private_dir(sandbox: Sandbox) -> None:
    path = sandbox.create("dispatch-1")
    assert path.stat().st_mode & 0o777 == 0o700


def test_create_existing_dir_raises(sandbox: Sandbox) -> None:
    sandbox.create("dispatch-1")
    with pytest.raises(FileExistsError):
        sandbox.create("dispatch-1")


@pytest.mark.parametrize("dispatch_id", ["../escape", "a/b", "a.b", "", ".", "..", "with space"])
def test_create_rejects_traversal(sandbox: Sandbox, dispatch_id: str) -> None:
    with pytest.raises(ValueError, match="invalid dispatch id"):
        sandbox.create(dispatch_id)


def test_remove_deletes_tree(sandbox: Sandbox) -> None:
    path = sandbox.create("dispatch-1")
    (path / "out.txt").write_text("x")
    sandbox.remove("dispatch-1")
    assert not path.exists()


def test_remove_missing_is_noop(sandbox: Sandbox) -> None:
    sandbox.remove("never-created")


def test_path_does_not_create(sandbox: Sandbox) -> None:
    assert not sandbox.path("dispatch-1").exists()


def test_workspaces_lists_dispatch_directories_only(sandbox: Sandbox, tmp_path: Path) -> None:
    sandbox.create("dispatch-2")
    sandbox.create("dispatch-1")
    root = sandbox.path("dispatch-1").parent
    (root / "a file").write_text("x")
    (root / "not an id").mkdir()
    (root / "link").symlink_to(tmp_path)
    assert sandbox.workspaces() == ("dispatch-1", "dispatch-2")


def test_workspaces_of_a_missing_root_is_empty(tmp_path: Path) -> None:
    assert Sandbox(tmp_path / "missing").workspaces() == ()
