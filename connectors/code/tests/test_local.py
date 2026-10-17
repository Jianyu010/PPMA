"""Local Git: reflog lines become events once, worktrees included, history on the first report."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma_code import reflog
from ppma_code.sensor import Sensor


def sensor(root: Path, now: datetime | None = None) -> Sensor:
    at = now or datetime.now(UTC)
    return Sensor([root], None, lambda: at)


@pytest.mark.anyio
async def test_history_then_each_new_line_once(repo: Any) -> None:
    repo.commit("first")
    repo.git("checkout", "-q", "-b", "feature")
    repo.commit("on feature")
    watch = sensor(repo.root)
    changes, adopt = await watch.observe(first=True)
    adopt()
    assert [(c.type, c.payload["subject"]) for c in changes] == [
        ("code.commit_made", "first"),
        ("code.branch_switched", "moving from main to feature"),
        ("code.commit_made", "on feature"),
    ]
    assert changes[0].payload["repo"] == "proj"

    assert (await watch.observe(first=False))[0] == []
    sha = repo.commit("second on feature")
    changes, adopt = await watch.observe(first=False)
    adopt()
    assert [(c.type, c.payload["sha"], c.payload["branch"]) for c in changes] == [
        ("code.commit_made", sha, "feature"),
    ]
    assert (await watch.observe(first=False))[0] == []


@pytest.mark.anyio
async def test_a_new_worktree_is_read_from_its_start(repo: Any, tmp_path: Path) -> None:
    repo.commit("base")
    watch = sensor(repo.root)
    _, adopt = await watch.observe(first=True)
    adopt()
    tree = tmp_path / "tree"
    repo.git("worktree", "add", "-q", "-b", "side", str(tree))
    repo.commit("in the worktree", cwd=tree)
    changes, _ = await watch.observe(first=False)
    side = [c for c in changes if c.payload["worktree"] == "tree"]
    assert [c.payload["subject"] for c in side if c.type == "code.commit_made"] == [
        "in the worktree"
    ]


def test_a_shortened_log_restarts_at_its_end(repo: Any) -> None:
    repo.commit("one")
    (log,) = reflog.logs(repo.root)
    _, cursor = reflog.read_new(log, None)
    repo.commit("two")
    log.path.write_text("")  # git reflog expire
    lines, cursor = reflog.read_new(log, cursor)
    assert lines == []
    assert cursor["offset"] == 0


def test_message_kinds() -> None:
    log = reflog.Log("p", "main", Path("x"), Path("y"))
    line = "a b T <t@example.com> 1792213200 +0800\t{}"
    kinds = {
        "commit (amend): fix": "code.commit_made",
        "merge origin/main: Merge made by the 'ort' strategy.": "code.merged",
        "rebase (finish): returning to refs/heads/x": "code.rebased",
        "pull -q --ff-only: Fast-forward": "code.pulled",
        'revert: Revert "x"': "code.commit_made",
        "reset: moving to HEAD~1": None,
    }
    for message, kind in kinds.items():
        entry = reflog.parse(log, line.format(message), "main")
        assert (entry.type if entry else None) == kind
    assert reflog.parse(log, "garbage", None) is None


def test_history_keeps_only_the_window(repo: Any) -> None:
    repo.commit("old")
    (log,) = reflog.logs(repo.root)
    future = datetime.now(UTC) + timedelta(days=1)
    found, cursor = reflog.history(log, future)
    assert found == []
    assert cursor["offset"] == log.path.stat().st_size  # read, so not reported again


@pytest.mark.anyio
async def test_each_line_carries_the_branch_it_happened_on(repo: Any) -> None:
    repo.commit("base")
    watch = sensor(repo.root)
    _, adopt = await watch.observe(first=True)
    adopt()
    repo.commit("on main")
    repo.git("checkout", "-q", "-b", "feature")
    repo.commit("on feature")
    changes, _ = await watch.observe(first=False)
    assert [(c.payload["subject"], c.payload["branch"]) for c in changes] == [
        ("on main", "main"),
        ("moving from main to feature", "feature"),
        ("on feature", "feature"),
    ]


@pytest.mark.anyio
async def test_a_repo_configured_twice_reports_once(repo: Any, tmp_path: Path) -> None:
    repo.commit("base")
    tree = tmp_path / "tree"
    repo.git("worktree", "add", "-q", "-b", "side", str(tree))
    watch = Sensor([repo.root, tree], None, lambda: datetime.now(UTC))
    changes, _ = await watch.observe(first=True)
    subjects = [c.payload["subject"] for c in changes if c.type == "code.commit_made"]
    assert subjects == ["base"]


@pytest.mark.anyio
async def test_a_log_missing_for_a_poll_keeps_its_cursor(repo: Any, tmp_path: Path) -> None:
    repo.commit("base")
    watch = sensor(repo.root)
    _, adopt = await watch.observe(first=True)
    adopt()
    away = tmp_path / "away"
    repo.root.rename(away)  # the volume is gone for one poll
    _, adopt = await watch.observe(first=False)
    adopt()
    away.rename(repo.root)
    sha = repo.commit("after")
    changes, _ = await watch.observe(first=False)
    assert [c.payload["sha"] for c in changes] == [sha]
