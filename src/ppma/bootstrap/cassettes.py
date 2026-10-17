"""Where a recorded cassette may live (#463, ADR-0035's copy rules).

A cassette holds everything the model saw: surfaces, events, attachments. ``--inference record``
therefore writes into the data directory by default (``<data dir>/cassettes/<UTC stamp>.json``)
and refuses a path inside a git work tree, where one wrong ``git add`` would commit a person's
data, unless the run is marked synthetic (``--synthetic``: made-up data, as the soak's). The data
directory's own default is not checked: it sits next to the database, which holds the same data
(and a home directory kept as a dotfiles work tree must not refuse it). Replay reads a cassette
and writes nothing, so it always names one explicitly.
"""

from datetime import UTC, datetime
from pathlib import Path

CASSETTES = "cassettes"
"""The data directory's subdirectory for recorded cassettes."""


def default_cassette(data_dir: Path, *, now: datetime | None = None) -> Path:
    """A fresh cassette path under ``data_dir``: ``cassettes/<UTC stamp>.json``.

    The directory is created owner-only, like the rest of the data directory. Microseconds keep
    two runs started in the same second apart.
    """
    directory = data_dir / CASSETTES
    for owned in (data_dir, directory):
        owned.mkdir(mode=0o700, parents=True, exist_ok=True)
        owned.chmod(0o700)
    stamp = (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    return directory / f"{stamp}.json"


def enclosing_work_tree(path: Path) -> Path | None:
    """The git work tree ``path`` would be written into, or ``None``.

    Walks up from ``path`` (it need not exist yet) for a ``.git`` directory or file (a linked
    worktree or a submodule has a ``.git`` file), both as written and with symlinks resolved: the
    cassette is replaced at the path as written, so a symlink out of a work tree must not hide it.
    """
    written = path.expanduser().absolute()
    for start in (written, written.resolve()):
        for directory in start.parents:
            if (directory / ".git").exists():
                return directory
    return None


def check_record_path(path: Path, *, synthetic: bool) -> None:
    """Refuse to record into a git work tree unless the run's data is synthetic."""
    if synthetic:
        return
    tree = enclosing_work_tree(path)
    if tree is not None:
        raise ValueError(
            f"record cassette {path} is inside the git work tree {tree}; a cassette holds "
            "everything the model saw, so record into the data directory (leave --cassette "
            "unset) or, for made-up data only, pass --synthetic"
        )
