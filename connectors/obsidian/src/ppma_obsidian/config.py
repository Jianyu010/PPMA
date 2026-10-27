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
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from filelock import FileLock
from ppma_bridge.sdk.files import write_private

from ppma_obsidian.scanner import ScanError, Scanner, vault_id_for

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
    """The saved vault roots, or an empty list when nothing is configured yet."""
    path = data_dir / CONFIG_NAME
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    vaults = raw.get("vaults", []) if isinstance(raw, dict) else []
    return [Path(item) for item in vaults if isinstance(item, str) and item]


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

    The root must exist and be a directory (the scanner resolves it to its canonical path), and
    the vault must hold no more than the scanner's ``max_files`` Markdown files: an oversized
    vault is refused here, before any scan could emit an event.
    """
    if not path.expanduser().is_absolute():
        raise VaultError("Give the vault's full path.", 422)
    try:
        scanner = make_scanner(path)
        count = scanner.count_markdown()
    except ScanError as exc:
        raise VaultError(str(exc), 422) from exc
    except OSError as exc:
        raise VaultError(f"The vault could not be read: {exc}", 422) from exc
    return scanner, count


def add_vault(data_dir: Path, path: Path, make_scanner: ScannerFactory) -> Added:
    """Validate ``path`` and add its canonical root to the saved list (once)."""
    scanner, count = validate(path, make_scanner)
    with _locked(data_dir):
        vaults = load_vaults(data_dir)
        if any(vault_id_for(known) == scanner.vault_id for known in vaults):
            return Added(vaults, scanner, count, new=False)
        vaults = [*vaults, scanner.root]
        save_vaults(data_dir, vaults)
        return Added(vaults, scanner, count, new=True)


def remove_vault(data_dir: Path, path: Path) -> tuple[list[Path], str]:
    """Remove one vault from the saved list; return the list and the removed vault's id.

    The last vault stays: a connector with nothing to scan would stop, and the owner unlinks the
    app instead. A root is matched by its canonical id, so a symlinked or differently cased
    spelling of a selected vault removes that vault.
    """
    wanted = _ids_for(path)
    with _locked(data_dir):
        vaults = load_vaults(data_dir)
        kept = [known for known in vaults if vault_id_for(known) not in wanted]
        if len(kept) == len(vaults):
            raise VaultError(f"{path} is not a selected vault.", 404)
        if not kept:
            raise VaultError("Keep at least one vault; unlink Obsidian to stop sensing.", 409)
        save_vaults(data_dir, kept)
        removed = next(vault_id_for(known) for known in vaults if known not in kept)
        return kept, removed


def _ids_for(path: Path) -> set[str]:
    """The ids ``path`` may name: as spelled, and as it resolves when it still exists."""
    spelled = Path(path).expanduser()
    ids = {vault_id_for(spelled)}
    # A vault removed from disk is still removable from the list by its saved spelling.
    with suppress(OSError):
        ids.add(vault_id_for(spelled.resolve(strict=True)))
    return ids
