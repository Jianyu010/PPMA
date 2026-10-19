"""The connector's configured repositories, in ``<data dir>/config.json`` (0600, PPMA#430).

``--repo PATH`` (repeatable) replaces the saved list; ``--add-repo`` / ``--remove-repo`` and the
PPMA app's *Repositories* edit it one at a time (#663). With none saved and none given the
connector exits with a clear message rather than sensing nothing.
"""

import fcntl
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from ppma_bridge.sdk.files import write_private

from ppma_code import reflog

CONFIG_NAME = "config.json"
LOCK_NAME = "config.lock"


class RepoError(ValueError):
    """An edit of the list that is refused; the message says why in plain words."""

    def __init__(self, detail: str, status: int) -> None:
        super().__init__(detail)
        self.status = status


def load_repos(data_dir: Path) -> list[Path]:
    """The saved repository paths, or an empty list when nothing is configured yet."""
    path = data_dir / CONFIG_NAME
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    repos = raw.get("repos", []) if isinstance(raw, dict) else []
    return [Path(item).expanduser() for item in repos if isinstance(item, str)]


def save_repos(data_dir: Path, repos: list[Path]) -> None:
    """Atomically replace the saved repository list, owner-readable only."""
    write_private(data_dir / CONFIG_NAME, {"repos": [str(path) for path in repos]})


@contextmanager
def _locked(data_dir: Path) -> Iterator[None]:
    """One edit of the list at a time, across processes (the GUI's connector and the CLI)."""
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(data_dir / LOCK_NAME, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _same(a: Path, b: Path) -> bool:
    return a.expanduser().resolve() == b.expanduser().resolve()


def add_repo(data_dir: Path, path: Path) -> list[Path]:
    """Add one Git work tree to the saved list (once) and return the list."""
    path = path.expanduser()
    if not path.is_absolute():
        raise RepoError("Give the repository's full path.", 422)
    if not path.is_dir():
        raise RepoError(f"There is no folder at {path}.", 422)
    if reflog.gitdir(path) is None:
        raise RepoError(f"{path} is not a Git work tree.", 422)
    with _locked(data_dir):
        repos = load_repos(data_dir)
        if any(_same(known, path) for known in repos):
            return repos
        repos = [*repos, path.resolve()]
        save_repos(data_dir, repos)
        return repos


def remove_repo(data_dir: Path, path: Path) -> list[Path]:
    """Remove one repository from the saved list; the last one stays (the connector would stop)."""
    with _locked(data_dir):
        repos = load_repos(data_dir)
        kept = [known for known in repos if not _same(known, path)]
        if len(kept) == len(repos):
            raise RepoError(f"{path} is not watched.", 404)
        if not kept:
            raise RepoError(
                "Keep at least one repository; unlink Git & GitHub to stop watching.", 409
            )
        save_repos(data_dir, kept)
        return kept
