"""Bounded, privacy-first scanner for explicitly selected Markdown vaults.

This module is deliberately filesystem-only: it has no PPMA, model, network, or write access.
The connector persists each resulting snapshot and its queued events in one SDK transaction.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import logging
import os
import re
import time
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

logger = logging.getLogger(__name__)

DEFAULT_MAX_FILES = 5000
DEFAULT_MAX_NOTE_BYTES = 1_000_000
MAX_EXCERPT_CHARS = 800
MAX_LINKS = 100
MAX_LINK_TARGET_CHARS = 240
MAX_TAGS = 100
MAX_IGNORE_BYTES = 64 * 1024
_ALWAYS_SKIP = frozenset({".obsidian", ".trash", ".git", "node_modules", "__pycache__"})
# The write tools' only temporary name: a bare ULID, so sweeping cannot match an owner's file.
_TEMP_FILE = re.compile(r"\.ppma-[0-9A-HJKMNP-TV-Z]{26}\.tmp")
_FRONTMATTER = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?", re.DOTALL)
_PRIVATE_FRONTMATTER = re.compile(
    r"(?im)^\s*(?:private|ppma_private|exclude_from_ppma)\s*:\s*(?:true|yes|1)\s*(?:#.*)?$"
)
_TAG_FIELD = re.compile(r"(?i)^\s*tags?\s*:\s*(.*)$")
_PRIVATE_WORD = re.compile(r"(?i)(?<![\w-])#?private(?![\w-])")
_WIKI_LINK = re.compile(r"(?<!!)\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
_MD_LINK = re.compile(r"(?<!!)\[([^\]]+)\]\(([^)\s]+)(?:\s+[^)]*)?\)")
_TAG = re.compile(r"(?<![\w])#([A-Za-z0-9_/-]{1,64})")
_H1 = re.compile(r"^\s*#\s+(.+?)\s*#*\s*$")
_FENCED_CODE = re.compile(r"(?ms)^\s{0,3}(\x60{3,}|~~~+).*?^\s{0,3}\1[^\n]*$")
# A field name may be wrapped in quotes and, when it is, its own closing quote comes
# before the separator, so an inline JSON/config snippet is redacted as well
# (#1000 review F18).
_AUTH = re.compile(r"(?i)\b([\"']?(?:authorization|proxy-authorization)[\"']?)(\s*[:=]\s*)[^\r\n]*")
_SECRET = re.compile(
    # No leading boundary and a whole-line value: openai_api_key, db_password and other
    # underscore-prefixed names are matched, and a multi-word value is dropped whole
    # (#1000 review F15). A bare ``key`` is only redacted when it is quoted: unquoted
    # prose such as "the key: it matters" must survive (#1000 review F18). A plural is
    # part of the field name (#1000 review F22), and the prefix run is bounded so a long
    # unbroken alphanumeric line costs a constant per start position instead of
    # backtracking over itself on every offset (#1000 review F23).
    r"(?i)([\"']?(?:api[_ -]?keys?|access[_ -]?tokens?|client[_ -]?secrets?"
    r"|[a-z0-9]{1,32}[_-]keys?|[a-z0-9]{1,32}[_-]tokens?|[a-z0-9]{1,32}[_-]secrets?"
    r"|tokens?|secrets?|passw(?:or)?ds?)[\"']?|[\"']keys?[\"'])"
    r"(\s*[:=]\s*)[^\r\n]*"
)
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")


class ScanError(RuntimeError):
    """A vault could not be scanned completely within the configured safety bounds."""


Signature = tuple[int, int, int, int]


@dataclass(frozen=True)
class FileMeta:
    """A safe relative path and its filesystem signature, without reading note content."""

    path: Path
    relative: str
    signature: Signature
    file_id: str | None
    modified_at: str


@dataclass(frozen=True)
class NoteRecord:
    """A bounded local representation of one note; never stores the complete note body."""

    note_id: str
    path: str
    title: str
    modified_at: str
    signature: Signature
    file_id: str | None
    content_hash: str
    tags: tuple[str, ...]
    links: tuple[str, ...]
    relations: tuple[dict[str, Any], ...]
    excerpt: str | None


@dataclass(frozen=True)
class Change:
    """One declared event and the source time to preserve in the north-contract envelope."""

    type: str
    payload: dict[str, Any]
    occurred_at: datetime


@dataclass
class VaultState:
    """Durable cursor for one selected vault, including debounce and deletion grace state."""

    initialized: bool = False
    include_excerpts: bool | None = None
    max_note_bytes: int | None = None
    """The size cap that decided which notes were cached as excluded (#1000 review F12)."""
    notes: dict[str, NoteRecord] = field(default_factory=dict)
    pending: dict[str, dict[str, Any]] = field(default_factory=dict)
    missing: dict[str, int] = field(default_factory=dict)
    excluded: dict[str, Signature] = field(default_factory=dict)

    def dump(self) -> str:
        """Serialize only bounded note metadata and excerpts, never full source files."""
        return json.dumps(
            {
                "initialized": self.initialized,
                "include_excerpts": self.include_excerpts,
                "max_note_bytes": self.max_note_bytes,
                "notes": {path: asdict(note) for path, note in self.notes.items()},
                "pending": self.pending,
                "missing": self.missing,
                "excluded": self.excluded,
            },
            ensure_ascii=False,
            sort_keys=True,
        )

    @classmethod
    def load(cls, raw: str | None) -> VaultState:
        """Restore saved state; corrupt state fails closed instead of triggering a false history."""
        if raw is None:
            return cls()
        try:
            value = json.loads(raw)
            notes: dict[str, NoteRecord] = {}
            for path, item in value["notes"].items():
                signature_values = tuple(int(part) for part in item["signature"])
                if len(signature_values) != 4:
                    raise ValueError("invalid signature")
                signature: Signature = (
                    signature_values[0],
                    signature_values[1],
                    signature_values[2],
                    signature_values[3],
                )
                notes[path] = NoteRecord(
                    note_id=str(item["note_id"]),
                    path=str(item["path"]),
                    title=str(item["title"]),
                    modified_at=str(item["modified_at"]),
                    signature=signature,
                    file_id=item.get("file_id"),
                    content_hash=str(item["content_hash"]),
                    tags=tuple(str(tag) for tag in item["tags"]),
                    links=tuple(str(link) for link in item["links"]),
                    relations=tuple(dict(relation) for relation in item["relations"]),
                    excerpt=item.get("excerpt"),
                )
            excluded: dict[str, Signature] = {}
            for path, signature_parts in value.get("excluded", {}).items():
                parts = tuple(int(part) for part in signature_parts)
                if len(parts) != 4:
                    raise ValueError("invalid excluded signature")
                excluded[str(path)] = (parts[0], parts[1], parts[2], parts[3])
            return cls(
                initialized=bool(value["initialized"]),
                include_excerpts=value.get("include_excerpts"),
                max_note_bytes=value.get("max_note_bytes"),
                notes=notes,
                pending=dict(value.get("pending", {})),
                missing={str(path): int(count) for path, count in value.get("missing", {}).items()},
                excluded=excluded,
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ScanError(
                "saved Obsidian state is invalid; refusing to reset the cursor"
            ) from exc


@dataclass(frozen=True)
class ScanResult:
    """The next durable cursor and the events that must commit with it."""

    state: VaultState
    changes: tuple[Change, ...]
    files: int


@dataclass(frozen=True)
class IgnoreRule:
    """One exclusion-only ignore rule scoped to the directory that declared it."""

    base: str
    pattern: str
    # Every path is tested directly, so a trailing slash needs no separate branch; the flag
    # is kept because it is part of how one ignore line is read.
    directory_only: bool
    # Git anchors a pattern with a leading or embedded slash to its own directory; a
    # slash-free pattern matches a name at any depth (#1000 review F28).
    anchored: bool = False


def _parse_ignore_pattern(raw: str) -> tuple[str, bool, bool] | None:
    """Split one ignore line into pattern, directory-only and anchored, or None if empty."""
    line = raw.strip()
    if not line or line.startswith("#"):
        return None
    negated = line.lstrip("!")
    pattern = negated.lstrip("/")
    if not pattern.strip("/"):
        return None
    stripped = pattern.rstrip("/")
    return stripped, line.rstrip().endswith("/"), pattern != negated or "/" in stripped


@lru_cache(maxsize=256)
def _pattern_tokens(pattern: str) -> tuple[str, ...]:
    """Split an anchored pattern into the path segments it matches one at a time."""
    return tuple(pattern.split("/"))


def _close_double_stars(reachable: list[bool], tokens: tuple[str, ...]) -> None:
    """Let each `**` advance over zero path segments, marking the segments it can reach."""
    for index, token in enumerate(tokens):
        if reachable[index] and token == "**":
            reachable[index + 1] = True


def _matches_anchored(local: str, pattern: str) -> bool:
    """Whether an anchored pattern matches `local` or one of its ancestor directories.

    Git reads `**` as zero or more directories, but fnmatch keeps each slash literal, so
    `docs/**/generated` would never match `docs/generated`. Expanding every
    zero-directory spelling missed patterns that combine two or more `**/` segments
    (#1000 reviews F29/F31), so this walks the pattern segment by segment and lets a
    `**` segment consume as many of them as it needs.
    """
    tokens = _pattern_tokens(pattern)
    reachable = [False] * (len(tokens) + 1)
    reachable[0] = True
    _close_double_stars(reachable, tokens)
    for part in local.split("/"):
        following = [False] * (len(tokens) + 1)
        for index, token in enumerate(tokens):
            if not reachable[index]:
                continue
            if token == "**":
                following[index] = True
            elif fnmatch.fnmatchcase(part, token):
                following[index + 1] = True
        _close_double_stars(following, tokens)
        reachable = following
        # A fully consumed pattern also excludes everything below the directory it named,
        # which covers both file rules and directory rules.
        if reachable[len(tokens)]:
            return True
    return reachable[len(tokens)]


def _rules_from(patterns: tuple[str, ...]) -> tuple[IgnoreRule, ...]:
    """Parse --exclude patterns into rules scoped to the vault root."""
    rules: list[IgnoreRule] = []
    for raw in patterns:
        parsed = _parse_ignore_pattern(raw)
        if parsed is not None:
            pattern, directory_only, anchored = parsed
            rules.append(IgnoreRule("", pattern, directory_only, anchored))
    return tuple(rules)


def vault_id_for(resolved: Path) -> str:
    """The stable id of a canonical vault root: 24 hex digits of its case-folded path."""
    return hashlib.sha256(str(resolved).casefold().encode("utf-8")).hexdigest()[:24]


class Scanner:
    """Poll one explicitly selected vault without following symlinks or indexing config files."""

    def __init__(
        self,
        root: Path,
        *,
        max_files: int = DEFAULT_MAX_FILES,
        max_note_bytes: int = DEFAULT_MAX_NOTE_BYTES,
        include_excerpts: bool = False,
        excludes: tuple[str, ...] = (),
    ) -> None:
        if max_files < 1 or max_note_bytes < 1:
            raise ValueError("scan limits must be positive")
        try:
            resolved = root.expanduser().resolve(strict=True)
        except OSError as exc:
            raise ScanError("selected vault does not exist or cannot be resolved") from exc
        if not resolved.is_dir():
            raise ScanError("each --vault path must be a directory")
        self.root = resolved
        self.vault_id = vault_id_for(resolved)
        self.max_files = max_files
        self.max_note_bytes = max_note_bytes
        self.include_excerpts = include_excerpts
        self.excludes = tuple(pattern for pattern in excludes if pattern.strip())

    def count_markdown(self) -> int:
        """Count eligible Markdown files without reading their content or emitting events."""
        return len(self._walk())

    def observe(self, previous: VaultState) -> ScanResult:
        """Observe stable changes; a cursor advances only after its events can be committed."""
        entries = self._walk()
        new_pending: dict[str, dict[str, Any]] = {}
        new_missing: dict[str, int] = {}
        new_excluded: dict[str, Signature] = {}
        stable_notes: dict[str, NoteRecord] = {}
        new_paths: set[str] = set()
        excluded: dict[str, str] = {}
        renamed: dict[str, tuple[str, NoteRecord]] = {}
        # A cap change re-opens notes cached as "oversized"; so does an excerpt toggle
        # (#1000 review F12). Both rewrite the snapshot rather than the notes.
        mode_changed = (
            previous.include_excerpts is not None
            and previous.include_excerpts != self.include_excerpts
        ) or (
            previous.max_note_bytes is not None and previous.max_note_bytes != self.max_note_bytes
        )
        earlier_spellings: dict[str, list[str]] = {}
        for path in previous.notes:
            earlier_spellings.setdefault(path.casefold(), []).append(path)
        entry_spellings: dict[str, list[str]] = {}
        for path in entries:
            entry_spellings.setdefault(path.casefold(), []).append(path)
        handled_earlier: dict[str, str] = {}
        excluded_from: dict[str, NoteRecord] = {}

        def alias_of(relative: str, meta: FileMeta) -> str | None:
            """The one prior spelling this entry is the same file as, if any.

            Case folding covers both Windows and macOS here; requiring the file identity
            (or an identical signature where the filesystem has no stable id) keeps two
            genuinely different files on a case-sensitive filesystem apart
            (#1000 review F11).
            """
            prior = earlier_spellings.get(relative.casefold(), [])
            if len(prior) != 1 or prior[0] in entries:
                return None
            old = previous.notes[prior[0]]
            if (old.file_id is not None and old.file_id == meta.file_id) or (
                old.signature == meta.signature
            ):
                return prior[0]
            return None

        def carry(relative: str, old: NoteRecord, earlier: str | None) -> NoteRecord:
            """Keep a note's identity while only its path spelling settles (#1000 review F11)."""
            if old.path != relative:
                note = replace(
                    old,
                    path=relative,
                    # Relations cite the path they were read from, so a carried note must
                    # not keep the old spelling in its provenance (#1000 review F21).
                    relations=tuple(
                        {**relation, "source_path": relative} for relation in old.relations
                    ),
                )
            else:
                note = old
            if earlier is not None:
                renamed[relative] = (earlier, old)
                handled_earlier[earlier] = relative
            return note

        for relative, meta in entries.items():
            old = previous.notes.get(relative)
            earlier = alias_of(relative, meta) if old is None else None
            if earlier is not None:
                old = previous.notes[earlier]
            # Auxiliary state is keyed by the spelling the previous scan used, so a
            # rename that only changes case must read it under that spelling
            # (#1000 review F16).
            key = earlier or relative
            if (
                old is not None
                and old.signature == meta.signature
                and not mode_changed
                # A pending entry is a read still owed: an unchanged signature must not
                # short-circuit it, or a mode change would never re-read the note.
                and key not in previous.pending
            ):
                stable_notes[relative] = carry(relative, old, earlier)
                continue
            if previous.excluded.get(key) == meta.signature and not mode_changed:
                new_excluded[relative] = meta.signature
                if earlier is not None:
                    handled_earlier[earlier] = relative
                continue

            pending = previous.pending.get(key)
            same_pending = (
                pending is not None and tuple(pending.get("signature", ())) == meta.signature
            )
            if (
                same_pending
                and pending is not None
                and float(pending.get("retry_after", 0)) > time.time()
            ):
                new_pending[relative] = pending
                if old is not None:
                    stable_notes[relative] = carry(relative, old, earlier)
                continue
            seen = int(pending.get("seen", 0)) + 1 if same_pending and pending is not None else 1
            if seen < 2:
                new_pending[relative] = {"signature": list(meta.signature), "seen": seen}
                if old is not None:
                    stable_notes[relative] = carry(relative, old, earlier)
                continue

            note, reason, stable = self._read_note(meta)
            if not stable:
                failures = (
                    int(pending.get("failures", 0)) + 1
                    if same_pending and pending is not None
                    else 1
                )
                new_pending[relative] = {
                    "signature": list(meta.signature),
                    "seen": 2,
                    "failures": failures,
                    "retry_after": time.time() + min(2 ** min(failures, 6), 60),
                }
                if old is not None:
                    stable_notes[relative] = carry(relative, old, earlier)
                continue
            if note is None:
                excluded[relative] = reason or "oversized"
                new_excluded[relative] = meta.signature
                if earlier is not None and old is not None:
                    # The renamed note is now private or oversized: report the exclusion
                    # under the identity PPMA still knows (#1000 review F17).
                    excluded_from[relative] = old
                    handled_earlier[earlier] = relative
                continue
            if old is not None:
                note = replace(note, note_id=old.note_id)
                if earlier is not None:
                    renamed[relative] = (earlier, old)
                    handled_earlier[earlier] = relative
            else:
                new_paths.add(relative)
            stable_notes[relative] = note

        removed: dict[str, NoteRecord] = {}
        for relative, old in previous.notes.items():
            if relative in entries or relative in stable_notes or relative in excluded:
                continue
            if relative in handled_earlier:
                # The same file is present under another spelling and carried its
                # identity, exclusion or owed read through the loop above.
                continue
            spellings = entry_spellings.get(relative.casefold(), [])
            alias = (
                spellings[0] if len(spellings) == 1 and spellings[0] not in previous.notes else None
            )
            if alias is not None and self._names_same_file(relative, alias):
                # The entry still names this file under another letter case, but the file
                # was replaced in the same poll (or the filesystem exposes no stable id),
                # so the identity check above could not match it. Keep the note's identity
                # and its spelling instead of a false exclusion (#1000 review F19).
                if alias in excluded:
                    excluded_from[alias] = old
                elif alias not in new_excluded:
                    new_paths.discard(alias)
                    stable_notes[alias] = carry(alias, old, relative)
                continue
            if self._exists_but_excluded(relative):
                excluded[relative] = "ignored_or_symlink"
                continue
            seen_missing = previous.missing.get(relative, 0) + 1
            if seen_missing < 2:
                stable_notes[relative] = old
                new_missing[relative] = seen_missing
            else:
                removed[relative] = old

        unmatched_removed = dict(removed)
        unmatched_new = {path: stable_notes[path] for path in new_paths if path in stable_notes}
        for attribute in ("file_id", "content_hash"):
            old_groups: dict[str, list[str]] = {}
            new_groups: dict[str, list[str]] = {}
            for path, note in unmatched_removed.items():
                key = getattr(note, attribute)
                if key:
                    old_groups.setdefault(str(key), []).append(path)
            for path, note in unmatched_new.items():
                key = getattr(note, attribute)
                if key:
                    new_groups.setdefault(str(key), []).append(path)
            for key, old_paths in old_groups.items():
                new_paths_for_key = new_groups.get(key, [])
                if len(old_paths) != 1 or len(new_paths_for_key) != 1:
                    continue
                old_path = old_paths[0]
                new_path = new_paths_for_key[0]
                old_note = unmatched_removed.pop(old_path)
                new_note = replace(unmatched_new.pop(new_path), note_id=old_note.note_id)
                stable_notes[new_path] = new_note
                renamed[new_path] = (old_path, old_note)

        changes: list[Change] = []
        for relative, reason in excluded.items():
            old = previous.notes.get(relative)
            if old is None:
                old = excluded_from.get(relative)
            if old is not None:
                changes.append(
                    Change(
                        "obsidian.note_excluded",
                        {
                            "vault_id": self.vault_id,
                            "vault_label": self.root.name,
                            "note_id": old.note_id,
                            "path": relative,
                            "reason": reason,
                        },
                        datetime.now(UTC),
                    )
                )

        for relative, note in stable_notes.items():
            old = previous.notes.get(relative)
            if old is not None:
                if old.path != note.path:
                    changes.append(
                        Change(
                            "obsidian.note_renamed",
                            {**self._payload(note), "old_path": old.path},
                            datetime.now(UTC),
                        )
                    )
                elif old.content_hash != note.content_hash:
                    # The excerpt is a projection of the note the owner opted in or out of:
                    # a mode change rewrites the snapshot without claiming the notes
                    # changed (#1000 review F14).
                    changes.append(
                        Change(
                            "obsidian.note_updated",
                            self._payload(note),
                            _as_time(note.modified_at),
                        )
                    )
                continue
            if relative in renamed:
                old_path, _ = renamed[relative]
                changes.append(
                    Change(
                        "obsidian.note_renamed",
                        {**self._payload(note), "old_path": old_path},
                        datetime.now(UTC),
                    )
                )
            elif relative in new_paths:
                type_ = (
                    "obsidian.note_observed"
                    if not previous.initialized
                    else "obsidian.note_created"
                )
                changes.append(Change(type_, self._payload(note), _as_time(note.modified_at)))

        now = datetime.now(UTC)
        for relative, note in unmatched_removed.items():
            changes.append(
                Change(
                    "obsidian.note_deleted",
                    {
                        "vault_id": self.vault_id,
                        "vault_label": self.root.name,
                        "note_id": note.note_id,
                        "path": relative,
                        "title": note.title,
                        "deleted_at": now.isoformat(),
                    },
                    now,
                )
            )

        initialized = previous.initialized or not new_pending
        state = VaultState(
            initialized=initialized,
            include_excerpts=self.include_excerpts,
            max_note_bytes=self.max_note_bytes,
            notes=stable_notes,
            pending=new_pending,
            missing=new_missing,
            excluded=new_excluded,
        )
        changes.sort(key=lambda change: (change.occurred_at, str(change.payload.get("path", ""))))
        return ScanResult(state=state, changes=tuple(changes), files=len(entries))

    def _walk(self) -> dict[str, FileMeta]:
        """Walk without following symlinks; any bound or I/O failure aborts the whole scan."""
        result: dict[str, FileMeta] = {}
        extra_rules = _rules_from(self.excludes)

        def visit(directory: Path, base: str, inherited: tuple[IgnoreRule, ...]) -> None:
            # Windows directory junctions are reparse points that are not always symlinks.
            # Check before opening a nested .gitignore or enumerating a directory.
            if base:
                if directory.is_symlink() or directory.is_junction():
                    return
                try:
                    directory.resolve(strict=True).relative_to(self.root)
                except (OSError, ValueError):
                    return
            rules = (*inherited, *self._read_ignore_file(directory, base))
            try:
                entries = sorted(os.scandir(directory), key=lambda entry: entry.name.casefold())
            except OSError as exc:
                raise ScanError("a vault directory could not be read completely") from exc
            for entry in entries:
                name = entry.name
                if name.startswith(".") or name in _ALWAYS_SKIP:
                    continue
                relative = f"{base}/{name}" if base else name
                if self._private_path(relative):
                    continue
                try:
                    if entry.is_symlink():
                        continue
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError as exc:
                    raise ScanError("a vault entry could not be inspected") from exc
                if self._ignored(relative, rules, extra_rules):
                    continue
                if is_dir:
                    child = Path(entry.path)
                    if child.is_junction() or child.is_symlink():
                        continue
                    try:
                        child.resolve(strict=True).relative_to(self.root)
                    except (OSError, ValueError):
                        continue
                    visit(child, relative, rules)
                    continue
                if (
                    not entry.is_file(follow_symlinks=False)
                    or Path(name).suffix.casefold() != ".md"
                ):
                    continue
                if len(result) >= self.max_files:
                    raise ScanError(
                        f"vault exceeds the {self.max_files} Markdown-file limit; "
                        "no cursor advanced"
                    )
                path = Path(entry.path)
                try:
                    resolved = path.resolve(strict=True)
                    resolved.relative_to(self.root)
                    info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                except (OSError, ValueError):
                    continue
                signature = _signature(info)
                inode = int(getattr(info, "st_ino", 0))
                file_id = f"{int(info.st_dev)}:{inode}" if inode else None
                modified = datetime.fromtimestamp(info.st_mtime, UTC).isoformat()
                result[relative] = FileMeta(path, relative, signature, file_id, modified)

        visit(self.root, "", ())
        return result

    def indexable(self, relative: str) -> bool:
        """Report whether a scan would ever observe this vault-relative path (#1521 F3).

        The write tools ask before touching the filesystem: a note created in a directory the
        walk never enters would be reported as executed and then never sensed, which would also
        strand the row that makes its event causal.
        """
        parts = PurePosixPath(relative).parts
        if not parts or Path(parts[-1]).suffix.casefold() != ".md":
            return False
        if self._private_path(relative):
            return False
        extra = _rules_from(self.excludes)
        try:
            rules = self._read_ignore_file(self.root, "")
        except (OSError, ScanError):
            return False
        directory = self.root
        base = ""
        for index, part in enumerate(parts):
            if part.startswith(".") or part in _ALWAYS_SKIP:
                return False
            candidate = f"{base}/{part}" if base else part
            if self._ignored(candidate, rules, extra):
                return False
            if index == len(parts) - 1:
                return True
            directory = directory / part
            if not directory.is_dir() or directory.is_symlink() or directory.is_junction():
                return False
            try:
                rules = (*rules, *self._read_ignore_file(directory, candidate))
            except (OSError, ScanError):
                return False
            base = candidate
        return False

    def sweep_temporary_files(self, *, max_directories: int = DEFAULT_MAX_FILES) -> int:
        """Delete hidden write temps an interrupted command left in this vault (#1521 F7).

        Only the connector's own ``.<name>.ppma-<command>.tmp`` names are removed, only below
        ordinary directories, and only up to the scan's own directory bound, so a hostile or
        enormous vault cannot turn startup into an unbounded walk.
        """
        removed = 0
        visited = 0
        stack = [self.root]
        while stack and visited < max_directories:
            directory = stack.pop()
            visited += 1
            try:
                if directory.is_symlink() or directory.is_junction():
                    continue
                directory.resolve(strict=True).relative_to(self.root)
                entries = list(os.scandir(directory))
            except (OSError, ValueError):
                continue
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if not entry.name.startswith(".") and entry.name not in _ALWAYS_SKIP:
                            stack.append(Path(entry.path))
                        continue
                    if not _TEMP_FILE.fullmatch(entry.name):
                        continue
                    if entry.is_file(follow_symlinks=False):
                        os.unlink(entry.path)
                        removed += 1
                except OSError:
                    continue
        return removed

    def _read_ignore_file(self, directory: Path, base: str) -> tuple[IgnoreRule, ...]:
        """Read a bounded .gitignore only; Obsidian configuration is never opened."""
        path = directory / ".gitignore"
        if path.is_symlink():
            raise ScanError("a .gitignore symlink may escape the approved vault")
        if not path.is_file():
            return ()
        try:
            if path.stat().st_size > MAX_IGNORE_BYTES:
                raise ScanError(".gitignore exceeds the 64 KiB safety limit")
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError) as exc:
            raise ScanError("a .gitignore file could not be read safely") from exc
        rules: list[IgnoreRule] = []
        for line in lines:
            parsed = _parse_ignore_pattern(line)
            if parsed is not None:
                pattern, directory_only, anchored = parsed
                rules.append(IgnoreRule(base, pattern, directory_only, anchored))
        return tuple(rules)

    @staticmethod
    def _ignored(
        relative: str, rules: tuple[IgnoreRule, ...], extra: tuple[IgnoreRule, ...]
    ) -> bool:
        """Apply conservative gitignore-style exclusions; negations never re-include a path."""
        for rule in (*rules, *extra):
            if rule.base and relative != rule.base and not relative.startswith(rule.base + "/"):
                continue
            local = relative[len(rule.base) + 1 :] if rule.base else relative
            pattern = rule.pattern
            if rule.anchored:
                # Anchored patterns are relative to the rule's own directory and may still
                # glob-match a whole path, such as `**/drafts/` or `docs/*/generated/`
                # (#1000 review F27). Each `**` segment also matches zero directories
                # (#1000 reviews F29/F31).
                if _matches_anchored(local, pattern):
                    return True
                continue
            # An unanchored pattern names a path segment at any depth, as in Git, so
            # `drafts/` also excludes `notes/drafts/note.md` (#1000 review F26).
            if any(fnmatch.fnmatchcase(part, pattern) for part in local.split("/")):
                return True
        return False

    def _read_note(self, meta: FileMeta) -> tuple[NoteRecord | None, str | None, bool]:
        """Read at most one note's configured byte cap, checking its identity before and after."""
        try:
            if meta.path.is_symlink():
                return None, "ignored_or_symlink", True
            resolved = meta.path.resolve(strict=True)
            resolved.relative_to(self.root)
            before = meta.path.stat(follow_symlinks=False)
            if not _same_file_version(meta.signature, _signature(before)):
                return None, None, False
            with meta.path.open("rb") as stream:
                raw = stream.read(self.max_note_bytes + 1)
            after = meta.path.stat(follow_symlinks=False)
            # Both of these come from Path.stat, so their identities are comparable even when
            # the directory entry's is zero; a replacement during the read must be caught by
            # the pair, not only against the entry (#1521 F11).
            if (
                _signature(before) != _signature(after)
                or not _same_file_version(meta.signature, _signature(after))
                or meta.path.is_symlink()
            ):
                return None, None, False
        except FileNotFoundError:
            return None, None, False
        except (OSError, ValueError):
            return None, None, False

        if len(raw) > self.max_note_bytes:
            return None, "oversized", True
        text = raw.decode("utf-8-sig", errors="replace")
        frontmatter = _FRONTMATTER.match(text)
        metadata = frontmatter.group(1) if frontmatter else ""
        if (
            _PRIVATE_FRONTMATTER.search(metadata)
            or _frontmatter_is_private(metadata)
            or "private" in {tag.casefold() for tag in _TAG.findall(text)}
        ):
            return None, "private", True

        line_offset = text[: frontmatter.end()].count("\n") if frontmatter else 0
        body = text[frontmatter.end() :] if frontmatter else text
        title = next(
            (match.group(1).strip() for line in body.splitlines() if (match := _H1.match(line))),
            meta.path.stem,
        )
        tags = tuple(
            dict.fromkeys(
                tag
                for tag in (*_frontmatter_tags(metadata), *_TAG.findall(body))
                if tag.casefold() != "private"
            )
        )[:MAX_TAGS]
        links: list[str] = []
        relations: list[dict[str, Any]] = []
        lines = body.splitlines()
        for line_number, line in enumerate(lines, start=1):
            targets = [
                (match.group(1).strip(), match.group(0)) for match in _WIKI_LINK.finditer(line)
            ]
            for match in _MD_LINK.finditer(line):
                target = match.group(2).strip()
                if target and not target.startswith(
                    ("#", "http://", "https://", "mailto:", "data:")
                ):
                    targets.append((target, match.group(0)))
            for target, evidence in targets:
                target = target.split("#", 1)[0].strip()
                if not target or len(target) > MAX_LINK_TARGET_CHARS or target in links:
                    continue
                links.append(target)
                relations.append(
                    {
                        "kind": "links_to",
                        "target": target,
                        "source_path": meta.relative,
                        "line": line_number + line_offset,
                        "evidence": _safe_evidence(evidence),
                    }
                )
                if len(links) >= MAX_LINKS:
                    break
            if len(links) >= MAX_LINKS:
                break

        seen_tags: set[str] = set()
        for line_number, line in enumerate(lines, start=1):
            for match in _TAG.finditer(line):
                tag = match.group(1)
                target = f"#{tag}"
                if tag.casefold() == "private" or target.casefold() in seen_tags:
                    continue
                seen_tags.add(target.casefold())
                if len(relations) >= MAX_LINKS:
                    break
                relations.append(
                    {
                        "kind": "tagged_with",
                        "target": target,
                        "source_path": meta.relative,
                        "line": line_number + line_offset,
                        "evidence": _safe_evidence(match.group(0)),
                    }
                )
            if len(relations) >= MAX_LINKS:
                break

        excerpt = _safe_excerpt(body) if self.include_excerpts else None
        note = NoteRecord(
            note_id=uuid4().hex,
            path=meta.relative,
            title=title[:200],
            modified_at=meta.modified_at,
            signature=meta.signature,
            file_id=meta.file_id,
            content_hash=hashlib.sha256(raw).hexdigest(),
            tags=tags,
            links=tuple(links),
            relations=tuple(relations),
            excerpt=excerpt,
        )
        return note, None, True

    @staticmethod
    def _private_path(relative: str) -> bool:
        """Skip obviously private path names even when no ignore file is present."""
        parts = PurePosixPath(relative).parts
        private_dirs = {"private", "privates", "confidential", "secrets"}
        if any(part.casefold() in private_dirs for part in parts[:-1]):
            return True
        name = parts[-1].casefold() if parts else ""
        return (
            name in {"private.md", "secret.md", "secrets.md", "confidential.md"}
            or name.startswith(("private-", "private_"))
            or name.endswith(("_private.md", "_secret.md"))
        )

    def _names_same_file(self, relative: str, other: str) -> bool:
        """Whether two spellings name one file, as a case-insensitive filesystem folds them."""
        first = self.root.joinpath(*PurePosixPath(relative).parts)
        second = self.root.joinpath(*PurePosixPath(other).parts)
        try:
            return first.samefile(second)
        except OSError:
            return False

    def _exists_but_excluded(self, relative: str) -> bool:
        """Distinguish a deletion from a file now hidden by privacy/ignore/symlink boundaries."""
        candidate = self.root.joinpath(*PurePosixPath(relative).parts)
        try:
            if not candidate.exists() and not candidate.is_symlink():
                return False
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(self.root)
            return True
        except (OSError, ValueError):
            return candidate.exists() or candidate.is_symlink()

    def _payload(self, note: NoteRecord) -> dict[str, Any]:
        """Build the bounded event payload; the content hash and full note body stay local."""
        payload: dict[str, Any] = {
            "vault_id": self.vault_id,
            "vault_label": self.root.name,
            "note_id": note.note_id,
            "path": note.path,
            "title": note.title,
            "modified_at": note.modified_at,
            "tags": list(note.tags),
            "links": list(note.links),
            "relations": [dict(relation) for relation in note.relations],
        }
        if note.excerpt is not None:
            payload["excerpt"] = note.excerpt
        return payload


def _tag_list_item(line: str) -> str | None:
    """Return one multiline tag-list item, or None when the line is not a list item.

    YAML list items may be indented under their key or aligned with it, and a ``#``
    preceded by whitespace starts a comment, so ``- private  # keep local`` still tags
    the note private (#1000 review F25).
    """
    item = line.strip()
    if not item.startswith("-"):
        return None
    value = item.lstrip("-").strip()
    return re.split(r"\s+#", value, maxsplit=1)[0].strip().strip("'\"")


def _tag_field_value(value: str) -> str:
    """Return the inline `tags:` value, dropping a YAML comment that starts it.

    `tags:  # my tags` has no inline value and its items follow on later lines, while
    `tags: [#private]` keeps the tag (#1000 review F25).
    """
    inline = re.split(r"\s+#", value, maxsplit=1)[0].strip()
    return "" if inline.startswith("#") else inline


def _ends_tag_block(line: str) -> bool:
    """Whether a line ends a YAML tag list; blank lines and comments continue it."""
    stripped = line.strip()
    return bool(stripped) and not stripped.startswith("#")


def _frontmatter_is_private(metadata: str) -> bool:
    """Fail closed for simple YAML tags: [private] and multiline tag lists."""
    if _PRIVATE_WORD.search(
        next(
            (match.group(1) for line in metadata.splitlines() if (match := _TAG_FIELD.match(line))),
            "",
        )
    ):
        return True
    in_tags = False
    for line in metadata.splitlines():
        match = _TAG_FIELD.match(line)
        if match:
            value = match.group(1)
            if _PRIVATE_WORD.search(value):
                return True
            in_tags = not _tag_field_value(value)
            continue
        item = _tag_list_item(line)
        if in_tags and item is not None:
            if _PRIVATE_WORD.fullmatch(item):
                return True
        elif _ends_tag_block(line):
            in_tags = False
    return False


def _frontmatter_tags(metadata: str) -> tuple[str, ...]:
    """Extract only explicit YAML tag fields; arbitrary metadata words are not tags."""
    tags: list[str] = []
    in_tags = False
    for line in metadata.splitlines():
        match = _TAG_FIELD.match(line)
        if match:
            value = _tag_field_value(match.group(1))
            in_tags = not value
            tags.extend(re.findall(r"(?<![\w-])#?([A-Za-z0-9_/-]{1,64})(?![\w-])", value))
            continue
        item = _tag_list_item(line)
        if in_tags and item is not None:
            if item:
                tags.extend(re.findall(r"(?<![\w-])#?([A-Za-z0-9_/-]{1,64})(?![\w-])", item))
        elif _ends_tag_block(line):
            in_tags = False
    return tuple(tags)


def _signature(info: os.stat_result) -> Signature:
    """Return the signature used for change detection and atomic-save reconciliation."""
    return (
        int(getattr(info, "st_mtime_ns", int(info.st_mtime * 1_000_000_000))),
        int(info.st_size),
        int(info.st_dev),
        int(getattr(info, "st_ino", 0)),
    )


def _same_file_version(expected: Signature, observed: Signature) -> bool:
    """Compare one version even when a Windows directory entry lacks identity fields.

    Some Windows Python/filesystem combinations return zero ``st_dev`` and ``st_ino`` from
    ``DirEntry.stat()`` while ``Path.stat()`` returns real values for the same file. Size and
    modification time still provide the stable-poll guard; compare identity only when both
    observations actually supplied one.
    """
    if expected[:2] != observed[:2]:
        return False
    expected_identity = expected[2:]
    observed_identity = observed[2:]
    if expected_identity[1] == 0 or observed_identity[1] == 0:
        return True
    return expected_identity == observed_identity


def _as_time(value: str) -> datetime:
    """Parse the aware UTC modification timestamp saved in a note record."""
    parsed = datetime.fromisoformat(value)
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _redact(text: str) -> str:
    """Remove credentials from anything derived from a note before it leaves the vault.

    An authorization header is dropped whole, not just its scheme word, so ``Basic`` and
    the other non-Bearer schemes cannot leave their credential behind (#1000 review F13).
    """
    text = _AUTH.sub(r"\1\2[redacted]", text)
    text = _BEARER.sub("Bearer [redacted]", text)
    return _SECRET.sub(r"\1\2[redacted]", text)


def _safe_evidence(token: str) -> str:
    """Cite only the actual Markdown link/tag token, never unrelated source-line secrets."""
    return _redact(token)[:160]


def _safe_excerpt(body: str) -> str:
    """Return a redacted, code-free excerpt capped below one kilobyte."""
    # Redact before collapsing lines so an authorization header drops only its own value.
    without_code = _FENCED_CODE.sub("[code block omitted]", _redact(body))
    compact = " ".join(without_code.split())
    return compact[:MAX_EXCERPT_CHARS]
