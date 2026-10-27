"""The selected vaults, saved in ``<data dir>/config.json`` (owner-readable only; #1702).

Vault selection stays explicit: nothing here discovers a vault or reads Obsidian's configuration.
``--vault PATH`` adds to the saved list, and PPMA's *Vaults* on the linked app edits it one at a
time through :mod:`ppma_obsidian.vaults`. Every addition is validated exactly as ``--vault`` is:
the path exists, is a directory, resolves to a canonical vault that is not already selected, and
holds no more than the connector's ``--max-files`` Markdown files (the count is reported). With
nothing saved and none given the connector exits with a clear message rather than sensing nothing.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from filelock import FileLock
from ppma_bridge.sdk.files import write_private

from ppma_obsidian.scanner import ScanError, Scanner, vault_id_for

logger = logging.getLogger(__name__)

CONFIG_NAME = "config.json"
LOCK_NAME = "config.lock"

ScannerFactory = Callable[[Path], Scanner]
"""Build the bounded scanner for one root with the connector's limits and flags."""


class VaultError(ValueError):
    """An edit of the list that is refused; the message says why in plain words."""

    def __init__(self, detail: str, status: int) -> None:
        super().__init__(detail)
        self.status = status


@dataclass(frozen=True)
class Added:
    """What :func:`add_vault` did: the list after it, the vault's scanner and its file count."""

    vaults: list[Path]
    scanner: Scanner
    markdown_files: int
    new: bool
    """``False`` when the canonical vault was already selected (nothing changed)."""


def load_vaults(data_dir: Path) -> list[Path]:
    """The saved vault roots, or an empty list when nothing is configured yet.

    The file is this connector's own, but it is read as data (#1711 F1): ``vaults`` must be a
    list, and only its non-empty absolute string entries count. A string in its place would
    otherwise be iterated by character, and ``/`` is a directory.
    """
    path = data_dir / CONFIG_NAME
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    vaults = raw.get("vaults") if isinstance(raw, dict) else None
    if not isinstance(vaults, list):
        if raw:
            logger.warning("%s holds no vault list; starting with none saved", path)
        return []
    roots: list[Path] = []
    for item in vaults:
        if isinstance(item, str) and item and Path(item).is_absolute():
            roots.append(Path(item))
        else:
            logger.warning("%s names a vault that is not a full path; it is ignored", path)
    return roots


def save_vaults(data_dir: Path, vaults: list[Path]) -> None:
    """Atomically replace the saved vault list, owner-readable only."""
    write_private(data_dir / CONFIG_NAME, {"vaults": [str(path) for path in vaults]})


@contextmanager
def _locked(data_dir: Path) -> Iterator[None]:
    """One edit of the list at a time, across processes (the running connector and the CLI)."""
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with FileLock(str(data_dir / LOCK_NAME)):
        yield


def validate(path: Path, make_scanner: ScannerFactory) -> tuple[Scanner, int]:
    """Check one vault exactly as ``--vault`` does and return its scanner and file count.

    The root must exist and be a directory (the scanner resolves it, a relative spelling
    included, to its canonical path), and the vault must hold no more than the scanner's
    ``max_files`` Markdown files: an oversized vault is refused here, before any scan could emit
    an event.
    """
    try:
        scanner = make_scanner(path)
        count = scanner.count_markdown()
    except ScanError as exc:
        raise VaultError(str(exc), 422) from exc
    except (OSError, ValueError) as exc:  # a NUL byte in the path is a ValueError (#1711 F10)
        raise VaultError(f"The vault could not be read: {exc}", 422) from exc
    return scanner, count


def add_vault(data_dir: Path, path: Path, make_scanner: ScannerFactory) -> Added:
    """Validate ``path`` and add its canonical root to the saved list (once)."""
    scanner, count = validate(path, make_scanner)
    with _locked(data_dir):
        vaults = load_vaults(data_dir)
        if any(scanner.vault_id in ids_for(known) for known in vaults):
            return Added(vaults, scanner, count, new=False)
        vaults = [*vaults, scanner.root]
        save_vaults(data_dir, vaults)
        return Added(vaults, scanner, count, new=True)


LAST_VAULT = "Keep at least one vault; unlink Obsidian to stop sensing."


def remove_vault(data_dir: Path, path: Path) -> tuple[list[Path], set[str]]:
    """Remove one vault from the saved list; return the list and the ids the removed vault had.

    The last vault stays: a connector with nothing to scan would stop, and the owner unlinks the
    app instead. Roots are matched by every id they may carry (:func:`ids_for`), so a symlinked
    or differently cased spelling of a selected vault removes that vault, and the ids returned
    name its running scanner whichever spelling that scanner resolved from (#1711 F4).
    """
    wanted = ids_for(path)
    with _locked(data_dir):
        vaults = load_vaults(data_dir)
        kept = [known for known in vaults if ids_for(known).isdisjoint(wanted)]
        if len(kept) == len(vaults):
            raise VaultError(f"{path} is not a selected vault.", 404)
        if not kept:
            raise VaultError(LAST_VAULT, 409)
        save_vaults(data_dir, kept)
        removed: set[str] = set()
        for known in vaults:
            if known not in kept:
                removed |= ids_for(known)
        return kept, removed


def ids_for(path: Path) -> set[str]:
    """The ids ``path`` may name: as spelled, and as it resolves when it still exists."""
    spelled = Path(path).expanduser()
    ids = {vault_id_for(spelled)}
    # A vault removed from disk is still removable from the list by its saved spelling; a
    # spelling the filesystem rejects outright (a NUL byte) names only itself (#1711 F10).
    with suppress(OSError, ValueError):
        ids.add(vault_id_for(spelled.resolve(strict=True)))
    return ids
