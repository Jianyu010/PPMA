"""Owner-approved mission checkouts are opt-in and validated before serving."""

import json
import subprocess
from pathlib import Path

import pytest

from ppma.bootstrap.missions import mission_code, mission_repos


def _repository(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    source.mkdir()
    subprocess.run(["git", "-C", str(source), "init", "-q"], check=True, capture_output=True)
    return source


def test_unset_approves_nothing() -> None:
    assert mission_repos({}) == {}
    assert mission_repos({"PPMA_MISSION_REPOS": "  "}) == {}


def test_reads_an_owner_approval(tmp_path: Path) -> None:
    source = _repository(tmp_path)
    approved = mission_repos({"PPMA_MISSION_REPOS": json.dumps({"Owner/Repo": str(source)})})
    assert approved == {"owner/repo": source}


@pytest.mark.parametrize(
    "setting", ["{", "[]", '{"owner/repo": 1}', '{"owner/repo": "relative/path"}']
)
def test_rejects_an_unusable_setting(setting: str) -> None:
    with pytest.raises(ValueError, match="PPMA_MISSION_REPOS"):
        mission_repos({"PPMA_MISSION_REPOS": setting})


def test_rejects_a_path_that_is_not_a_git_work_tree(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    with pytest.raises(ValueError, match="not a Git work tree"):
        mission_repos({"PPMA_MISSION_REPOS": json.dumps({"owner/repo": str(missing)})})


def test_rejects_the_same_repository_twice(tmp_path: Path) -> None:
    source = _repository(tmp_path)
    setting = json.dumps({"Owner/Repo": str(source), "owner/repo": str(source)})
    with pytest.raises(ValueError, match="listed twice"):
        mission_repos({"PPMA_MISSION_REPOS": setting})


def test_code_mode_is_off_unless_the_owner_opts_in() -> None:
    """#1466: commands and local commits are opt-in; an unset or explicit off stays read-only."""
    assert mission_code({}) is False
    assert mission_code({"PPMA_MISSION_CODE": "off"}) is False
    assert mission_code({"PPMA_MISSION_CODE": "on"}) is True


def test_code_mode_rejects_an_unreadable_setting() -> None:
    with pytest.raises(ValueError, match="PPMA_MISSION_CODE"):
        mission_code({"PPMA_MISSION_CODE": "yes"})
