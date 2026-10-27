"""Explicitly enabled, bounded writes inside selected Obsidian vaults.

The default connector manifest exposes no tools. When the owner passes ``--allow-writes``, these
handlers create a new note or replace an already observed note. Paths remain inside selected
vaults, updates refuse concurrent edits, and the next sensed event names the command that caused
the file change.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path, PurePosixPath
from typing import Any

from ppma_bridge.sdk import AppRuntime, Refused, ToolCall

from ppma_contracts.base import ContractModel
from ppma_contracts.envelope import Message
from ppma_contracts.standard import CommandOutcomePayload, OutcomePath, OutcomeStatus
from ppma_obsidian.connector import CAUSE_TABLE, Connector
from ppma_obsidian.scanner import NoteRecord, Scanner

UNSHOWN = ""
"""Recorded for an asked update whose note could not be shown: an Allow then writes nothing."""

REVIEWED_LIMIT = 256
"""How many reviewed-but-unanswered updates the writer remembers (oldest forgotten first)."""

# Windows reserves these device names in every directory and with any extension.
_RESERVED_NAMES = frozenset(
    {"con", "prn", "aux", "nul", "conin$", "conout$"}
    | {f"com{index}" for index in range(1, 10)}
    | {f"lpt{index}" for index in range(1, 10)}
)


class CreateNote(ContractModel):
    """Arguments for one exclusive note creation."""

    vault_id: str | None = None
    """A selected vault's id or label; the only selected vault when omitted (#1691)."""
    path: str
    content: str


class UpdateNote(ContractModel):
    """Arguments for replacing one note the connector already observed."""

    vault_id: str | None = None
    note_id: str
    content: str


def _failed(detail: str) -> CommandOutcomePayload:
    """Return a conservative recovery result; interrupted writes are never repeated."""
    return CommandOutcomePayload(
        status=OutcomeStatus.FAILED,
        path=OutcomePath.AUTO,
        detail=detail,
    )


def _executed(result: dict[str, Any]) -> CommandOutcomePayload:
    """Return the recovery result for a write verified from the filesystem."""
    return CommandOutcomePayload(
        status=OutcomeStatus.EXECUTED,
        path=OutcomePath.AUTO,
        result=result,
    )


def read_bounded(target: Path, limit: int) -> bytes:
    """Read a note only up to the vault's byte cap, never buffering a grown file (#1521 F6)."""
    with target.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise Refused(f"The Obsidian note exceeds this vault's {limit}-byte safety limit.")
    return raw


class VaultWriter:
    """Validate paths and apply atomic, UTF-8 Markdown writes to approved vaults only."""

    def __init__(self, connector: Connector) -> None:
        self.connector = connector
        self._reviewed: dict[str, str] = {}

    def reviewed(self, command_id: str, content_hash: str) -> None:
        """Remember the on-disk text the owner was shown for an asked update (#1607)."""
        self._reviewed.pop(command_id, None)
        self._reviewed[command_id] = content_hash
        while len(self._reviewed) > REVIEWED_LIMIT:
            del self._reviewed[next(iter(self._reviewed))]  # the oldest; never grows unbounded

    def scanner(self, vault: str | None) -> Scanner:
        """Return the selected vault ``vault`` names, by id or label, or refuse the command.

        The Commander knows a vault only by what the manifest and the events say (#1691): with
        one vault selected it may name none, and a label is as good as the id when it is unique.
        """
        scanners = self.connector.scanners
        if vault is None:
            if len(scanners) == 1:
                return next(iter(scanners.values()))
            raise Refused("Several Obsidian vaults are selected; name one by vault_id.")
        scanner = scanners.get(vault)
        if scanner is not None:
            return scanner
        wanted = vault.strip().casefold()
        by_label = [one for one in scanners.values() if one.root.name.casefold() == wanted]
        if len(by_label) == 1:
            return by_label[0]
        if by_label:
            raise Refused("That Obsidian vault label names several selected vaults; use vault_id.")
        raise Refused("The requested Obsidian vault is not selected on this connector.")

    @staticmethod
    def relative_path(raw: str) -> PurePosixPath:
        """Accept one visible, vault-relative Markdown path with no traversal.

        A colon is refused in every component: on Windows ``D:note.md`` is a drive-relative
        name that pathlib would resolve onto another drive, outside the selected vault
        (#1521 F1).
        """
        value = raw.replace("\\", "/").strip()
        relative = PurePosixPath(value)
        if (
            not value
            or relative.is_absolute()
            or any(part in {"", ".", ".."} for part in relative.parts)
            or any(part.startswith(".") for part in relative.parts)
            or any(":" in part for part in relative.parts)
            or relative.suffix.casefold() != ".md"
        ):
            raise Refused("The note path must be a visible, vault-relative .md path.")
        return relative

    @staticmethod
    def _on_disk_name(directory: Path, name: str) -> str | None:
        """Return the on-disk spelling of ``name`` inside ``directory`` (#1521 F8).

        Windows and macOS resolve ``NODE_MODULES`` to an existing ``node_modules``, and Windows
        strips trailing dots and spaces, so the spelling a command asked for can name a
        directory the scan deliberately never enters. Match against the real entries instead.
        """
        folded = name.rstrip(" .").casefold()
        try:
            for entry in os.scandir(directory):
                if entry.name.casefold() == folded:
                    return entry.name
        except OSError:
            return None
        return None

    def path(self, scanner: Scanner, raw: str, *, require_existing: bool) -> tuple[Path, str]:
        """Resolve a path without following a symlink or junction outside the selected vault.

        Returns the target and its canonical vault-relative spelling, which is the spelling the
        scanner reports and therefore the one a cause row must use (#1521 F8).
        """
        relative = self.relative_path(raw)
        try:
            root = scanner.root.resolve(strict=True)
        except OSError as exc:
            raise Refused("The selected Obsidian vault is no longer readable.") from exc
        parent = scanner.root
        canonical: list[str] = []
        for part in relative.parts[:-1]:
            actual = self._on_disk_name(parent, part)
            if actual is None:
                raise Refused("The note's parent must be an existing ordinary vault directory.")
            parent /= actual
            if not parent.is_dir() or parent.is_symlink() or parent.is_junction():
                raise Refused("The note's parent must be an existing ordinary vault directory.")
            try:
                parent.resolve(strict=True).relative_to(root)
            except (OSError, ValueError) as exc:
                raise Refused("The note path leaves the selected vault.") from exc
            canonical.append(actual)
        name = self._on_disk_name(parent, relative.name) or relative.name
        if name != name.rstrip(" .") or name.casefold() in _RESERVED_NAMES:
            # Windows would write a different name than the one reported, or nothing at all.
            raise Refused("The note name is not a usable file name.")
        target = parent / name
        canonical_path = "/".join([*canonical, name])
        if not scanner.indexable(canonical_path):
            # A note the walk never enters would be reported executed and never sensed,
            # stranding its causal row too (#1521 F3).
            raise Refused("The note path is one this connector never indexes.")
        if target.is_symlink() or target.is_junction():
            raise Refused("The connector will not write through a symlink or junction.")
        try:
            target.resolve(strict=False).relative_to(root)
        except (OSError, ValueError) as exc:
            raise Refused("The note path leaves the selected vault.") from exc
        if require_existing and not target.is_file():
            raise Refused("The observed Obsidian note no longer exists.")
        return target, canonical_path

    @staticmethod
    def data(scanner: Scanner, content: str) -> bytes:
        """Encode one note within the same bound used by sensing."""
        data = content.encode("utf-8")
        if len(data) > scanner.max_note_bytes:
            raise Refused(
                f"The note exceeds this vault's {scanner.max_note_bytes}-byte safety limit."
            )
        return data

    @staticmethod
    def _temp(target: Path, command_id: str) -> Path:
        """Name the temp from the command alone; a long note name cannot overflow it (#1521 F13)."""
        return target.with_name(f".ppma-{command_id}.tmp")

    @staticmethod
    def _fsync_directory(directory: Path) -> None:
        """Persist a link or rename in the directory itself where the platform allows it."""
        try:
            descriptor = os.open(directory, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(descriptor)
        except OSError:
            pass
        finally:
            os.close(descriptor)

    def _write_temp(self, temp: Path, data: bytes) -> None:
        """Write one flushed temp file, replacing this command's own interrupted leftover."""
        temp.unlink(missing_ok=True)
        with temp.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())

    @staticmethod
    def _verified_receipt(scanner: Scanner, target: Path, expected: bytes) -> dict[str, Any]:
        """Confirm bytes on disk without returning note text or an absolute vault path.

        A failed read-back is deliberately uncertain: the write may already have
        landed. Callers must inspect the selected vault before trying again.
        """
        try:
            actual = read_bounded(target, scanner.max_note_bytes)
        except (OSError, Refused) as exc:
            raise Refused(
                "Obsidian could not verify the note after writing; inspect the selected "
                "vault before retrying."
            ) from exc
        if actual != expected:
            raise Refused(
                "Obsidian read-back did not match the requested note; inspect the selected "
                "vault before retrying."
            )
        return {"vault_label": scanner.root.name, "verified_on_disk": True}

    def create(self, args: CreateNote, command_id: str) -> dict[str, Any]:
        """Create one path exclusively, without overwriting an existing note."""
        try:
            scanner = self.scanner(args.vault_id)
            target, path = self.path(scanner, args.path, require_existing=False)
            if target.exists():
                raise Refused("An Obsidian note already exists at that path.")
            data = self.data(scanner, args.content)
            temp = self._temp(target, command_id)
            try:
                self._write_temp(temp, data)
                try:
                    os.link(temp, target)
                except FileExistsError:
                    raise Refused("An Obsidian note already exists at that path.") from None
                except OSError:
                    # exFAT, FAT32 and some SMB shares have no hard links; O_EXCL still gives
                    # the exclusive create this command promises (#1521 F5).
                    try:
                        descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    except FileExistsError:
                        raise Refused("An Obsidian note already exists at that path.") from None
                    try:
                        with os.fdopen(descriptor, "wb") as stream:
                            stream.write(data)
                            stream.flush()
                            os.fsync(stream.fileno())
                    except BaseException:
                        # O_EXCL proved this command created the target, so removing a partial
                        # write cannot discard anyone else's note (#1521 F10).
                        target.unlink(missing_ok=True)
                        raise
                self._fsync_directory(target.parent)
                verified = self._verified_receipt(scanner, target, data)
            finally:
                temp.unlink(missing_ok=True)
        except Refused:
            raise
        except (OSError, ValueError) as exc:
            raise Refused(f"The Obsidian note could not be created: {exc}") from exc
        return {
            "vault_id": scanner.vault_id,
            "path": path,
            "content_hash": hashlib.sha256(data).hexdigest(),
            **verified,
        }

    def observed(self, vault: str | None, note_id: str) -> tuple[Scanner, NoteRecord]:
        """Find one current note by its stable id inside the requested selected vault."""
        scanner = self.scanner(vault)
        state = self.connector.states[scanner.vault_id]
        note = next((item for item in state.notes.values() if item.note_id == note_id), None)
        if note is None:
            raise Refused("The connector has not observed that Obsidian note.")
        return scanner, note

    def _current_hash(self, target: Path, scanner: Scanner) -> str:
        """Hash what is on disk now, within the same byte cap sensing uses."""
        return hashlib.sha256(read_bounded(target, scanner.max_note_bytes)).hexdigest()

    def update(self, args: UpdateNote, command_id: str) -> dict[str, Any]:
        """Atomically replace a note only while its last observed content is still current."""
        try:
            scanner, note = self.observed(args.vault_id, args.note_id)
            target, _ = self.path(scanner, note.path, require_existing=True)
            current = self._current_hash(target, scanner)
            if current != note.content_hash:
                raise Refused("The note changed after PPMA observed it; wait for the next scan.")
            reviewed = self._reviewed.pop(command_id, None)
            if reviewed == UNSHOWN:
                # The question could not show the note, so no Allow covers what is there now.
                raise Refused(
                    "The note could not be shown to you when you were asked; nothing was written."
                )
            if reviewed is not None and current != reviewed:
                # The scan caught up with an edit made while the question was open: the owner
                # allowed a change to text that is no longer there (#1607).
                raise Refused(
                    "The note changed after you reviewed the update; nothing was written."
                )
            data = self.data(scanner, args.content)
            temp = self._temp(target, command_id)
            try:
                self._write_temp(temp, data)
                # The first comparison cannot cover the time spent writing and fsyncing the
                # replacement, so the destination is checked once more before the swap
                # (#1521 F2). A write that lands in the remaining instant is still lost.
                if self._current_hash(target, scanner) != note.content_hash:
                    raise Refused(
                        "The note changed while the update was prepared; nothing was written."
                    )
                os.replace(temp, target)
                self._fsync_directory(target.parent)
                verified = self._verified_receipt(scanner, target, data)
            finally:
                temp.unlink(missing_ok=True)
        except Refused:
            raise
        except (OSError, ValueError) as exc:
            raise Refused(f"The Obsidian note could not be updated: {exc}") from exc
        return {
            "vault_id": scanner.vault_id,
            "note_id": args.note_id,
            "path": note.path,
            "content_hash": hashlib.sha256(data).hexdigest(),
            **verified,
        }

    def matches_create(self, args: CreateNote) -> dict[str, Any] | None:
        """Return the landed create when its exact content is present."""
        try:
            scanner = self.scanner(args.vault_id)
            target, path = self.path(scanner, args.path, require_existing=True)
            expected = self.data(scanner, args.content)
        except (OSError, ValueError, Refused):
            return None
        try:
            actual = read_bounded(target, scanner.max_note_bytes)
        except (OSError, Refused):
            return None
        if actual != expected:
            return None
        return {
            "vault_id": scanner.vault_id,
            "path": path,
            "content_hash": hashlib.sha256(actual).hexdigest(),
            "vault_label": scanner.root.name,
            "verified_on_disk": True,
        }

    def matches_update(self, args: UpdateNote) -> dict[str, Any] | None:
        """Return the landed update when the observed note has the requested content."""
        try:
            scanner, note = self.observed(args.vault_id, args.note_id)
            target, _ = self.path(scanner, note.path, require_existing=True)
            expected = self.data(scanner, args.content)
        except (OSError, ValueError, Refused):
            return None
        try:
            actual = read_bounded(target, scanner.max_note_bytes)
        except (OSError, Refused):
            return None
        if actual != expected:
            return None
        return {
            "vault_id": scanner.vault_id,
            "note_id": args.note_id,
            "path": note.path,
            "content_hash": hashlib.sha256(actual).hexdigest(),
            "vault_label": scanner.root.name,
            "verified_on_disk": True,
        }


def register(runtime: AppRuntime, connector: Connector) -> VaultWriter:
    """Register opt-in write handlers and conservative crash reconciliation; return the writer."""
    writer = VaultWriter(connector)

    def remember(result: dict[str, Any], command_id: str) -> None:
        with runtime.transaction() as conn:
            conn.execute(
                f"INSERT OR REPLACE INTO {CAUSE_TABLE} "
                "(vault_id, path, content_hash, command_id) VALUES (?, ?, ?, ?)",
                (
                    str(result["vault_id"]),
                    str(result["path"]),
                    str(result["content_hash"]),
                    command_id,
                ),
            )

    @runtime.reconcile("obsidian.create_note")
    async def reconcile_create(command: Message) -> CommandOutcomePayload:
        async with connector.lock:
            try:
                result = await asyncio.to_thread(
                    writer.matches_create, CreateNote.model_validate(command.payload)
                )
            except Refused:
                result = None
            if result is None:
                return _failed("Interrupted Obsidian create was not repeated.")
            remember(result, command.id)
            return _executed(result)

    @runtime.tool("obsidian.create_note")
    async def create(call: ToolCall) -> dict[str, Any]:
        async with connector.lock:
            result = await asyncio.to_thread(
                writer.create, CreateNote.model_validate(call.args), call.command_id
            )
            remember(result, call.command_id)
            return result

    @runtime.reconcile("obsidian.update_note")
    async def reconcile_update(command: Message) -> CommandOutcomePayload:
        async with connector.lock:
            try:
                result = await asyncio.to_thread(
                    writer.matches_update, UpdateNote.model_validate(command.payload)
                )
            except Refused:
                result = None
            if result is None:
                return _failed("Interrupted Obsidian update was not repeated.")
            remember(result, command.id)
            return _executed(result)

    @runtime.tool("obsidian.update_note")
    async def update(call: ToolCall) -> dict[str, Any]:
        async with connector.lock:
            result = await asyncio.to_thread(
                writer.update, UpdateNote.model_validate(call.args), call.command_id
            )
            remember(result, call.command_id)
            return result

    return writer
