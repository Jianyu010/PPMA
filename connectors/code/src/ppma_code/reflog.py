"""Local Git activity, read from each worktree's reflog (``logs/HEAD``), never from the code.

Every HEAD move appends one line: ``<old> <new> <name> <email> <unix-time> <tz>\\t<message>``.
The message says what happened (``commit: …``, ``checkout: moving from a to b``, ``pull: …``).
A cursor per log file (inode and byte offset) makes each line reported once; a log that was
rewritten or shortened (``git reflog expire``) restarts at its end without re-reporting.
Only the sha, the branch and the message's subject travel; no diffs, no file names, no authors.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ppma_code.manifest import APP

MAX_HISTORY = 200
"""History lines per log file at most, newest kept."""

_LINE = re.compile(
    r"^(?P<old>[0-9a-f]+) (?P<new>[0-9a-f]+) .*? (?P<ts>\d+) [+-]\d{4}\t(?P<msg>.*)$"
)
_CHECKOUT = re.compile(r"^checkout: moving from (?P<from>\S+) to (?P<to>\S+)$")


@dataclass(frozen=True)
class Log:
    """One worktree's reflog."""

    repo: str
    worktree: str
    path: Path
    head: Path


@dataclass(frozen=True)
class Entry:
    """One reflog line turned into an event."""

    type: str
    payload: dict[str, Any]
    occurred_at: datetime


def _gitdir(root: Path) -> Path | None:
    dot = root / ".git"
    if dot.is_dir():
        return dot
    if dot.is_file():
        text = dot.read_text("utf-8").strip()
        if text.startswith("gitdir:"):
            linked = Path(text.removeprefix("gitdir:").strip())
            common = linked / "commondir"
            return (
                (linked / common.read_text("utf-8").strip()).resolve() if common.exists() else None
            )
    return None


def logs(root: Path) -> list[Log]:
    """The reflogs of a repo and all its worktrees (a linked worktree's path finds its repo)."""
    gitdir = _gitdir(root)
    if gitdir is None:
        return []
    repo = gitdir.parent.name
    found = [Log(repo, "main", gitdir / "logs" / "HEAD", gitdir / "HEAD")]
    worktrees = gitdir / "worktrees"
    if worktrees.is_dir():
        for tree in sorted(worktrees.iterdir()):
            found.append(Log(repo, tree.name, tree / "logs" / "HEAD", tree / "HEAD"))
    return [log for log in found if log.path.exists()]


def branch(head: Path) -> str | None:
    """The branch a worktree is on now, or ``None`` when HEAD is detached."""
    try:
        text = head.read_text("utf-8").strip()
    except OSError:
        return None
    return text.removeprefix("ref: refs/heads/") if text.startswith("ref: refs/heads/") else None


def parse(log: Log, line: str, current_branch: str | None) -> Entry | None:
    """The event one reflog line stands for, or ``None`` (resets and other moves are skipped)."""
    match = _LINE.match(line.rstrip("\n"))
    if match is None:
        return None
    message = match["msg"]
    kind, _, subject = message.partition(": ")
    at = datetime.fromtimestamp(int(match["ts"]), UTC)
    payload: dict[str, Any] = {
        "repo": log.repo,
        "worktree": log.worktree,
        "branch": current_branch,
        "sha": match["new"],
        "subject": subject or message,
    }
    checkout = _CHECKOUT.match(message)
    if checkout:
        payload.update({"from": checkout["from"], "to": checkout["to"], "branch": checkout["to"]})
        return Entry(f"{APP}.branch_switched", payload, at)
    if kind in {"commit (merge)"} or kind.startswith("merge "):
        return Entry(f"{APP}.merged", payload, at)
    if kind.startswith("commit") or kind == "cherry-pick":
        return Entry(f"{APP}.commit_made", payload, at)
    if kind.startswith("rebase") and "(finish)" in kind:
        return Entry(f"{APP}.rebased", payload, at)
    if kind.startswith("pull"):
        return Entry(f"{APP}.pulled", payload, at)
    return None


def read_new(log: Log, cursor: dict[str, Any] | None) -> tuple[list[str], dict[str, Any]]:
    """Lines appended since ``cursor``; the new cursor. A replaced or shorter log restarts."""
    stat = log.path.stat()
    if (
        cursor is None
        or cursor.get("inode") != stat.st_ino
        or cursor.get("offset", 0) > stat.st_size
    ):
        return [], {"inode": stat.st_ino, "offset": stat.st_size}
    with log.path.open("rb") as stream:
        stream.seek(cursor["offset"])
        data = stream.read()
    end = data.rfind(b"\n") + 1  # a line still being written waits for the next read
    lines = data[:end].decode("utf-8", "replace").splitlines()
    return lines, {"inode": stat.st_ino, "offset": cursor["offset"] + end}


def history(log: Log, since: datetime) -> Iterator[Entry]:
    """The log's entries since ``since`` (at most ``MAX_HISTORY``, newest kept)."""
    lines = log.path.read_text("utf-8", "replace").splitlines()[-MAX_HISTORY:]
    current = branch(log.head)
    for line in lines:
        entry = parse(log, line, current)
        if entry is not None and entry.occurred_at >= since:
            yield entry
