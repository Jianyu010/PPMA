"""Local Git activity, read from each worktree's reflog (``logs/HEAD``), never from the code.

Every HEAD move appends one line: ``<old> <new> <name> <email> <unix-time> <tz>\\t<message>``.
The message says what happened (``commit: …``, ``checkout: moving from a to b``, ``pull: …``).
A cursor per log file (inode and byte offset) makes each line reported once; a log that was
rewritten or shortened (``git reflog expire``) restarts at its end without re-reporting.
Only the sha, the branch and the message's subject travel; no diffs, no file names, no authors.
"""

import os
import re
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
_SHA = re.compile(r"^[0-9a-f]{7,64}$")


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


def gitdir(root: Path) -> Path | None:
    """The repository's common Git directory, or ``None`` when ``root`` is no Git work tree."""
    dot = root / ".git"
    if dot.is_dir():
        return dot
    if dot.is_file():
        text = dot.read_text("utf-8").strip()
        if text.startswith("gitdir:"):
            linked = Path(text.removeprefix("gitdir:").strip())
            if not linked.is_absolute():
                linked = (root / linked).resolve()
            common = linked / "commondir"
            if common.exists():  # a linked worktree: its repository's own directory
                return (linked / common.read_text("utf-8").strip()).resolve()
            # a submodule (or --separate-git-dir): the gitdir is the repository's directory
            return linked if (linked / "HEAD").exists() else None
    return None


def logs(root: Path) -> list[Log]:
    """The reflogs of a repo and all its worktrees (a linked worktree's path finds its repo)."""
    common = gitdir(root)
    if common is None:
        return []
    # ``proj/.git`` names ``proj``; a submodule's ``.git/modules/<name>`` names ``<name>``
    repo = common.parent.name if common.name == ".git" else common.name
    found = [Log(repo, "main", common / "logs" / "HEAD", common / "HEAD")]
    worktrees = common / "worktrees"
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
    if kind.startswith("commit") or kind in {"cherry-pick", "revert"}:
        return Entry(f"{APP}.commit_made", payload, at)
    if kind.startswith("rebase") and "(finish)" in kind:
        return Entry(f"{APP}.rebased", payload, at)
    if kind.startswith("pull"):
        return Entry(f"{APP}.pulled", payload, at)
    return None


def entries(log: Log, lines: list[str], current_branch: str | None) -> list[Entry]:
    """The events of consecutive reflog lines, each with the branch it happened on.

    ``current_branch`` is the branch after the last line; walking back, a ``checkout: moving
    from a to b`` line means the lines before it were on ``a`` (``None`` when ``a`` is a sha).
    """
    out: list[Entry] = []
    on = current_branch
    for line in reversed(lines):
        entry = parse(log, line, on)
        if entry is None:
            continue
        out.append(entry)
        if entry.type == f"{APP}.branch_switched":
            source = str(entry.payload["from"])
            on = None if _SHA.match(source) else source
    out.reverse()
    return out


def _complete(data: bytes) -> tuple[list[str], int]:
    """The whole lines of ``data`` and their byte length (a line still being written waits)."""
    end = data.rfind(b"\n") + 1
    return data[:end].decode("utf-8", "replace").splitlines(), end


def read_new(log: Log, cursor: dict[str, Any] | None) -> tuple[list[str], dict[str, Any]]:
    """Lines appended since ``cursor``; the new cursor. A replaced or shorter log restarts."""
    with log.path.open("rb") as stream:
        stat = os.fstat(stream.fileno())
        if (
            cursor is None
            or cursor.get("inode") != stat.st_ino
            or cursor.get("offset", 0) > stat.st_size
        ):
            return [], {"inode": stat.st_ino, "offset": stat.st_size}
        stream.seek(cursor["offset"])
        lines, end = _complete(stream.read())
    return lines, {"inode": stat.st_ino, "offset": cursor["offset"] + end}


def history(log: Log, since: datetime) -> tuple[list[Entry], dict[str, Any]]:
    """The log's entries since ``since`` (at most ``MAX_HISTORY`` lines, newest kept), and the
    cursor just past the lines read, so a line appended meanwhile is read by the next poll."""
    current = branch(log.head)
    with log.path.open("rb") as stream:
        inode = os.fstat(stream.fileno()).st_ino
        lines, end = _complete(stream.read())
    found = entries(log, lines[-MAX_HISTORY:], current)
    return [e for e in found if e.occurred_at >= since], {"inode": inode, "offset": end}


_REMOTE = re.compile(r"github\.com[:/](?P<repo>[\w.-]+/[\w.-]+?)(?:\.git)?/?$")


def remote(root: Path) -> str | None:
    """The repository's GitHub ``owner/name`` from its Git config (``origin`` first), if any."""
    common = gitdir(root)
    if common is None:
        return None
    try:
        lines = (common / "config").read_text("utf-8").splitlines()
    except OSError:
        return None
    found: dict[str, str] = {}
    section = ""
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            section = stripped
        elif section.startswith('[remote "') and stripped.startswith("url"):
            match = _REMOTE.search(stripped.partition("=")[2].strip())
            if match:
                found.setdefault(section[9:-2], match["repo"])
    return found.get("origin") or next(iter(found.values()), None)
