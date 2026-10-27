"""How an asked Obsidian write is put to the owner: the note, the vault and the change (#1607).

The SDK's confirmation loop shows every write PPMA was not sure enough to run on its own. Its
generic question would list ``note_id`` and the whole new body; this one names the note's path
and vault, and for an update shows a bounded diff against what is on disk now. The text the owner
reviewed is remembered: if the note changes before they press *Allow*, the update is refused
rather than replacing an edit nobody saw (``VaultWriter.update``). An update whose note cannot be
read when it is asked fails closed: the question says so and offers no *Allow*, and an Allow that
still arrives writes nothing (#1651 F1).
"""

from __future__ import annotations

import difflib
import hashlib

from ppma_bridge.sdk import Confirmation, Refused
from ppma_bridge.sdk.dialogs import ALLOW, DONT_ALLOW, Choice, Confirm, Why

from ppma_obsidian.tools import UNSHOWN, CreateNote, UpdateNote, VaultWriter, read_bounded

PREVIEW_CHARS = 4000
"""The most of a diff or a new note's text a question shows; the rest is summarised."""

_NO = Choice(DONT_ALLOW, "Nothing is written. PPMA is told you said no.")


def _bounded(text: str) -> str:
    """``text`` up to :data:`PREVIEW_CHARS`, saying how much more there is."""
    if len(text) <= PREVIEW_CHARS:
        return text
    return f"{text[:PREVIEW_CHARS]}\n… ({len(text) - PREVIEW_CHARS} more characters not shown)"


def _why(item: Confirmation) -> Why:
    return Why(space=item.space, decision_id=item.decision_id, rationale=item.rationale)


class Describer:
    """The SDK ``Confirmer``'s ``describe`` hook: word one asked Obsidian write, or ``None``."""

    def __init__(self, writer: VaultWriter) -> None:
        self.writer = writer

    def __call__(self, item: Confirmation) -> Confirm | None:
        if item.tool == "obsidian.update_note":
            try:
                return self._update(item, UpdateNote.model_validate(item.args))
            except Exception:
                # Never the generic question for a replacement: it would show the new text but
                # not the note it replaces, and an Allow would cover whatever is there by then.
                self.writer.reviewed(item.command_id, UNSHOWN)
                return self._unshown(item)
        try:
            if item.tool == "obsidian.create_note":
                return self._create(item, CreateNote.model_validate(item.args))
        except (Refused, OSError, ValueError):
            # The write itself will refuse for the same reason; the generic question says what
            # PPMA asked for, and the outcome says why it could not be done.
            return None
        return None

    def _unshown(self, item: Confirmation) -> Confirm:
        return Confirm(
            heading="PPMA wants to: replace a note it cannot show you right now",
            prompt=(
                "The note could not be read just now (it may not be scanned yet, or it is too "
                "large). Nothing is written without your seeing it: choose Don't allow, or close "
                "this and PPMA asks again with the note shown."
            ),
            choices=(_NO,),
            why=_why(item),
        )

    def _update(self, item: Confirmation, args: UpdateNote) -> Confirm:
        scanner, note = self.writer.observed(args.vault_id, args.note_id)
        target, path = self.writer.path(scanner, note.path, require_existing=True)
        current = read_bounded(target, scanner.max_note_bytes)
        self.writer.reviewed(item.command_id, hashlib.sha256(current).hexdigest())
        before = current.decode("utf-8", errors="replace").splitlines(keepends=True)
        after = args.content.splitlines(keepends=True)
        diff = "".join(
            difflib.unified_diff(before, after, f"{path} (now)", f"{path} (PPMA's version)")
        )
        label = scanner.root.name
        return Confirm(
            heading=f"PPMA wants to: replace the note {path} in the vault {label}",
            prompt=(
                "This replaces the whole note, and the old text is not kept. If the note "
                "changes before you allow it, nothing is written.\n\n"
                + _bounded(diff or "(no change to the text)")
            ),
            choices=(Choice(ALLOW, f"PPMA replaces {path} now with the version shown."), _NO),
            why=_why(item),
        )

    def _create(self, item: Confirmation, args: CreateNote) -> Confirm:
        scanner = self.writer.scanner(args.vault_id)
        _, path = self.writer.path(scanner, args.path, require_existing=False)
        label = scanner.root.name
        return Confirm(
            heading=f"PPMA wants to: create the note {path} in the vault {label}",
            prompt=_bounded(args.content),
            choices=(Choice(ALLOW, f"PPMA creates {path} now with the text shown."), _NO),
            why=_why(item),
        )
