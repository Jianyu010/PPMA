"""Saved named API connections: metadata, per-profile keychain entries and crash recovery (#1464).

Only non-secret metadata reaches ``engines.json``: an item names its credential by a random,
non-derivable reference (``profile:<id>:credential:<revision>``) and the key itself stays in the
native OS credential store under that account. Two saved connections therefore keep separate keys
for the same URL, and neither can overwrite the other.

A write of a new credential revision is bookkept in a recovery journal that holds references only
(never a key): the journal entry is written and fsynced before the keychain, and cleared after the
settings file is published. A process that dies in between leaves known, unreferenced references
that the next load cleans up without scanning any other service's passwords.

This module stays free of ``ppma.api`` and of the engine manager so both can use it without a
cycle; the manager owns validation, slot publication and the write lock.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ppma.hyper_agent.ports.engine_profiles import MAX_PROFILE_NAME, MAX_PROFILES, AccountStore
from ppma_contracts.ids import new_ulid

logger = logging.getLogger(__name__)

PROFILE_SCHEMA_VERSION = 1
"""The only ``connection_profiles`` schema this build writes; a newer one is preserved untouched."""

MAX_IDEMPOTENCY = 50
"""How many create/activate idempotency records are kept, newest first."""

JOURNAL_SUFFIX = ".credentials-journal.json"
"""The recovery journal sits beside ``engines.json`` and holds references, never secrets."""

CredentialState = Literal["present", "absent", "unavailable"]


def pack_credential(base_url: str, key: str) -> str:
    """The keychain value for a credential: the key and the URL it was saved for (#936)."""
    return json.dumps({"base_url": base_url, "key": key})


def unpack_credential(value: str | None) -> tuple[str | None, str | None]:
    """A keychain entry as ``(bound base URL, key)``; a malformed entry yields no key (#936)."""
    if not isinstance(value, str) or not value:
        return None, None
    try:
        entry = json.loads(value)
    except ValueError:
        return None, value
    if not isinstance(entry, dict):
        return None, value
    if (
        isinstance(entry.get("base_url"), str)
        and entry["base_url"]
        and isinstance(entry.get("key"), str)
        and entry["key"]
    ):
        return entry["base_url"], entry["key"]
    return None, None


def credential_ref(profile_id: str, now: datetime | None = None) -> str:
    """A fresh, non-derivable account name for one credential revision of a saved connection."""
    return f"profile:{profile_id}:credential:{new_ulid(now)}"


def clean_name(value: str) -> str:
    """A name as it is stored and rendered: NFC, trimmed; empty or over-long is invalid."""
    name = unicodedata.normalize("NFC", value).strip()
    if not name:
        raise ValueError("Enter a name for this connection")
    if len(name) > MAX_PROFILE_NAME:
        raise ValueError(f"Connection names are at most {MAX_PROFILE_NAME} characters")
    return name


def name_key(value: str) -> str:
    """The comparison key for a name: NFC + casefold, so two names never differ only by case."""
    return unicodedata.normalize("NFC", value).strip().casefold()


def _now(value: datetime | None = None) -> datetime:
    return value or datetime.now(UTC)


class ProfileRecord(BaseModel):
    """One saved connection's non-secret metadata, as persisted."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1, max_length=64)
    revision: int = Field(default=1, ge=1)
    name: str
    kind: Literal["openai"] = "openai"
    base_url: str = Field(min_length=1)
    model: str = Field(min_length=1)
    allow_insecure_http: bool = False
    credential_ref: str | None = None
    created_at: str
    updated_at: str
    tier: int | None = Field(default=None, ge=0, le=2)

    @field_validator("created_at", "updated_at")
    @classmethod
    def _readable(cls, value: str) -> str:
        """Refuse an unreadable timestamp here, so one bad item is skipped, not the whole list.

        ``view_fields`` parses these; validating at load turns a hand-edited or truncated value
        into a reported problem instead of a 500 on every read (#1464 F5).
        """
        datetime.fromisoformat(value)
        return value

    def view_fields(self) -> dict[str, Any]:
        """The fields a :class:`ProfileView` shares with the record (never the reference)."""
        return {
            "id": self.id,
            "revision": self.revision,
            "name": self.name,
            "kind": "openai",
            "base_url": self.base_url,
            "model": self.model,
            "allow_insecure_http": self.allow_insecure_http,
            "created_at": datetime.fromisoformat(self.created_at),
            "updated_at": datetime.fromisoformat(self.updated_at),
            "tier": self.tier,
        }


class Tombstone(BaseModel):
    """A delete whose credential cleanup has not been observed yet; retried after a restart."""

    id: str
    credential_ref: str | None = None
    requested_at: str


class IdempotencyRecord(BaseModel):
    """One create/activate result, replayable by key; never a secret or a key fingerprint."""

    key: str
    operation: str
    fingerprint: str
    result: dict[str, Any]
    credential_ref: str | None = None
    created_at: str


class ProfileBook:
    """The saved connections, their revisions, tombstones and idempotency records."""

    def __init__(self) -> None:
        self.revision = 0
        self.items: dict[str, ProfileRecord] = {}
        self.tombstones: dict[str, Tombstone] = {}
        self.orphans: list[str] = []
        """Credential references a newer revision replaced; erased once the new one is saved."""
        self.idempotency: list[IdempotencyRecord] = []
        self.problems: list[str] = []
        self.unreadable: list[Any] = []
        """Raw ``items`` entries that failed validation: skipped here, written back as they are.

        Dropping them would let the next save delete a saved connection this build merely could
        not read, and leave its credential unreachable (#1464 F16).
        """
        self.foreign: dict[str, Any] | None = None
        """A region this build does not understand; written back verbatim, never overwritten."""

    @property
    def supported(self) -> bool:
        """Whether this build may write the region (a newer schema is read-only)."""
        return self.foreign is None

    def copy(self) -> ProfileBook:
        """A copy to change before the file is published, so a failed save keeps the old one."""
        other = ProfileBook()
        other.revision = self.revision
        other.items = dict(self.items)
        other.tombstones = dict(self.tombstones)
        other.orphans = list(self.orphans)
        other.idempotency = list(self.idempotency)
        other.problems = list(self.problems)
        other.unreadable = list(self.unreadable)
        other.foreign = self.foreign
        return other

    def live_refs(self) -> set[str]:
        """Every credential reference the saved connections still name.

        An item this build cannot read is still the owner's saved connection and stays in the
        file (F16), so the credential it names is live too: erasing that reference would leave
        the preserved item without its key (#1464 F21).
        """
        refs = {item.credential_ref for item in self.items.values() if item.credential_ref}
        for entry in self.unreadable:
            if not isinstance(entry, dict):
                continue
            ref = entry.get("credential_ref")
            if isinstance(ref, str) and ref:
                refs.add(ref)
        return refs

    @classmethod
    def load(cls, raw: object) -> ProfileBook:
        """Load the region; unreadable items are isolated and reported, never fatal (P13)."""
        book = cls()
        if raw is None:
            return book
        if not isinstance(raw, dict) or raw.get("schema_version") != PROFILE_SCHEMA_VERSION:
            # A newer build's region (or a corrupt one) is preserved as it stands. Writing our
            # own shape over it would destroy saved connections this build cannot see.
            book.foreign = cast("dict[str, Any]", raw) if isinstance(raw, dict) else {"raw": raw}
            book.problems.append("Saved connections use a newer format; they are read-only here")
            return book
        revision = raw.get("revision", 0)
        book.revision = revision if isinstance(revision, int) and revision >= 0 else 0
        items = raw.get("items", [])
        for entry in items if isinstance(items, list) else ():
            try:
                record = ProfileRecord.model_validate(entry)
            except (ValidationError, ValueError):
                book.problems.append("One saved connection could not be read and was skipped")
                book.unreadable.append(entry)
                continue
            if not record.id or record.id in book.items or len(book.items) >= MAX_PROFILES:
                # Readable, but this build cannot hold it: a repeated id or a region beyond the
                # cap. It is still the owner's saved connection, so it stays in the file verbatim
                # and keeps its key named, exactly like an item that fails validation (#1464 F28).
                book.problems.append(
                    "One saved connection was left untouched because this build cannot hold it"
                )
                book.unreadable.append(entry)
                continue
            book.items[record.id] = record
        deletions = raw.get("deletions", {})
        if isinstance(deletions, dict):
            for key, entry in deletions.items():
                try:
                    tombstone = Tombstone.model_validate(entry)
                except (ValidationError, ValueError):
                    continue
                book.tombstones[str(key)] = tombstone
        orphans = raw.get("orphans", [])
        if isinstance(orphans, list):
            book.orphans = [ref for ref in orphans if isinstance(ref, str) and ref]
        records = raw.get("idempotency", [])
        for entry in records if isinstance(records, list) else ():
            try:
                book.idempotency.append(IdempotencyRecord.model_validate(entry))
            except (ValidationError, ValueError):
                continue
        book.idempotency = book.idempotency[-MAX_IDEMPOTENCY:]
        return book

    def document(self) -> dict[str, Any]:
        """The region as persisted; a foreign region comes back exactly as it arrived."""
        if self.foreign is not None:
            return self.foreign
        items = sorted(self.items.values(), key=lambda item: (item.created_at, item.id))
        return {
            "schema_version": PROFILE_SCHEMA_VERSION,
            "revision": self.revision,
            "items": [item.model_dump() for item in items] + list(self.unreadable),
            "deletions": {
                key: tombstone.model_dump() for key, tombstone in sorted(self.tombstones.items())
            },
            "orphans": list(self.orphans),
            "idempotency": [record.model_dump() for record in self.idempotency],
        }

    def by_name(self, name: str, *, exclude: str | None = None) -> ProfileRecord | None:
        """The saved connection with this name, ignoring case; never the excluded one."""
        wanted = name_key(name)
        return next(
            (
                item
                for item in self.items.values()
                if item.id != exclude and name_key(item.name) == wanted
            ),
            None,
        )

    def remember(self, record: IdempotencyRecord) -> None:
        """Keep one replayable result per request, bounded to ``MAX_IDEMPOTENCY`` records.

        The key alone does not identify a request: a client that reuses one ``Idempotency-Key``
        for a create and then for an activation would otherwise let the second evict the first,
        losing an answer a retry of the first still has to be given (#1464 F41). ``replay``
        reads a key and an operation together, so the store keeps them together too.
        """
        self.idempotency = [
            item
            for item in self.idempotency
            if (item.key, item.operation) != (record.key, record.operation)
        ]
        self.idempotency.append(record)
        self.idempotency = self.idempotency[-MAX_IDEMPOTENCY:]

    def replay(self, key: str, operation: str) -> IdempotencyRecord | None:
        """The result recorded for this key and operation, if any."""
        return next(
            (item for item in self.idempotency if item.key == key and item.operation == operation),
            None,
        )


class ProfileCredentials:
    """Per-profile keychain entries behind this install's isolated credential service."""

    def __init__(self, store: AccountStore) -> None:
        self._store = store

    def read(self, ref: str) -> tuple[str | None, str | None]:
        """``(bound base URL, key)`` for a reference; raises ``RuntimeError`` if unavailable."""
        return unpack_credential(self._store.get(ref))

    def write(self, ref: str, base_url: str, key: str) -> None:
        """Store a key bound to its URL under a fresh reference."""
        self._store.set(ref, pack_credential(base_url, key))

    def erase(self, ref: str) -> None:
        """Remove one reference's entry; raises ``RuntimeError`` if the store refuses."""
        self._store.delete(ref)


class JournalEntry(BaseModel):
    """One in-flight credential reference; a reference, a state and a URL — never a key."""

    ref: str
    state: Literal["writing", "cleanup"]
    base_url: str | None = None
    at: str


class JournalUnreadable(OSError):
    """The journal exists but could not be read, so no write may replace what it still holds."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"the credential journal {path} cannot be read")


def _ref_of(entry: object) -> str | None:
    """The reference an entry names, read without parsing it.

    An entry this build cannot validate still has to be matched — so that settling its reference
    removes it — and carried through every other write unchanged (#1464 F42).
    """
    ref = entry.get("ref") if isinstance(entry, dict) else None
    return ref if isinstance(ref, str) else None


class CredentialJournal:
    """The recovery journal for credential writes and deletes, fsynced before each side effect."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @staticmethod
    def path_for(settings_path: Path) -> Path:
        """The journal beside ``engines.json`` for one installation."""
        return settings_path.with_name(settings_path.name + JOURNAL_SUFFIX)

    def entries(self) -> list[JournalEntry]:
        """The pending entries this build can act on; a missing journal is empty.

        A read that failed cannot be told from an empty journal, and writing what this call
        did see would drop every reference it could not: the journal is the only record of a
        key that still has to be erased, so the caller aborts instead (#1464 F22). A file that
        parses into a shape this build does not know is treated the same way — it is not
        "nothing pending", and overwriting it from that empty view would drop what it holds
        (#1464 F42). One entry this build cannot parse inside a readable journal is skipped
        here and carried through the next write unchanged, so it is never acted on and never
        lost (#1464 F42).
        """
        parsed: list[JournalEntry] = []
        for entry in self._pending():
            try:
                parsed.append(JournalEntry.model_validate(entry))
            except (ValidationError, ValueError):
                continue
        return parsed

    def record(self, entry: JournalEntry) -> None:
        """Add one pending entry and fsync it before the keychain is touched."""
        pending = [item for item in self._pending() if _ref_of(item) != entry.ref]
        pending.append(entry.model_dump())
        self._write(pending)

    def settle(self, ref: str) -> None:
        """Forget one reference once its keychain entry and metadata are consistent."""
        self._write([item for item in self._pending() if _ref_of(item) != ref])

    def _pending(self) -> list[Any]:
        """The journal's ``pending`` list as stored; a missing file is empty, else an error."""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            logger.warning("Could not read the credential journal; leaving it untouched")
            raise JournalUnreadable(self.path) from exc
        pending = raw.get("pending") if isinstance(raw, dict) else None
        if not isinstance(pending, list):
            logger.warning("The credential journal is not in a shape this build can read")
            raise JournalUnreadable(self.path)
        return pending

    def _write(self, pending: list[Any]) -> None:
        if not pending:
            with contextlib.suppress(FileNotFoundError):
                self.path.unlink()
            return
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        write_atomic(self.path, {"version": 1, "pending": pending})


def write_atomic(path: Path, payload: dict[str, Any]) -> None:
    """Publish JSON atomically: a same-directory temp file, fsync, mode 0600, ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".engine-profiles-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(payload, out, sort_keys=True, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def observed(
    states: dict[str, tuple[CredentialState, datetime | None]],
    ref: str | None,
    *,
    state: CredentialState | None = None,
) -> tuple[CredentialState, datetime | None]:
    """The credential state of one reference: an observation if there is one, else unavailable.

    Nothing is inferred from metadata: a reference this process has neither written nor read
    reports ``unavailable``, so the browser never claims a key is saved when it cannot be read.
    """
    if ref is None:
        return "absent", None
    if state is not None:
        states[ref] = (state, _now())
    return states.get(ref, ("unavailable", None))
