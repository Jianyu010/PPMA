"""Intake reads (ADR-0036, #535): an event's own app resources are read before the model asks.

Apps report raw artifacts by reference (``diet://photo/<id>``) and serve the bytes through
``resources.read``. Before the gate, an app event that names a picture or PDF of its own app gets
one ``resources.read`` per resource (at most ``MAX_READS``) and an intake hold
``intake/held/<event_id>``, with no model call and no work record (the Commander never sees these
reads). Each answer is kept in the file store (``files://sha256/<hex>``); a failed, empty or
silent read is noted on the hold. When every read is in, the same commit schedules the resume
timer ``intake_resume:<event_id>``, due now: the Events handler then runs the event's normal
intake with each read resource re-pointed to its stored file (``repointed``) and deletes the hold.
A committed timer, so a restart loses nothing and ``Core.start`` still asks no model.
"""

import base64
import binascii
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from ppma.core.commander.plan_timers import timer_record
from ppma.core.commander.tools import load_manifests
from ppma.core.commit import command_id
from ppma.core.core import Handled
from ppma.core.decisions import BasisRef, CommandDraft, Delta
from ppma.core.facade.commits import Commit, decision, label_delta
from ppma.core.ingestor.ingestor import Ingestor, event_summary
from ppma_contracts.envelope import Message, ResourceRef
from ppma_contracts.manifest import AppManifest
from ppma_contracts.standard import (
    COMMAND_OUTCOME,
    RESOURCES_READ,
    CommandOutcomePayload,
    OutcomeStatus,
)

HELD_PREFIX = "intake/held/"
INTAKE_RESUME = "intake_resume"
"""``TimerTrigger.payload["kind"]`` of the timer that resumes a held event's intake."""

MAX_READS = 4
"""Resources read for one event; the rest stay references."""

MAX_READ_BYTES = 20 * 1024 * 1024
"""The largest answer kept: the agents' inline limit (``_media.MAX_INLINE_BYTES``)."""

READ_DEADLINE = timedelta(minutes=2)
"""How long intake waits for an app's answer before it reads the event without it."""

FILE_SCHEME = "files"
"""The file store's URI scheme (``files://sha256/<hex>``), which the agents resolve."""

_PREFIXES_READ = ("image/",)
_TYPES_READ = ("application/pdf",)
_EXPIRY_PREFIX = "scheduler/timers/expiry:"


def _textual(media: str) -> bool:
    """Whether ``resources.read`` carries ``media`` as itself, not base64 (docs/contract.md §8).
    Parameters (``; charset=utf-8``) and case do not matter (review F10)."""
    base = _base_type(media)
    return base.startswith("text/") or base == "application/json" or base.endswith("+json")


def held_key(event_id: str) -> str:
    """The state key of an event's intake hold."""
    return f"{HELD_PREFIX}{event_id}"


def resume_timer_id(event_id: str) -> str:
    """The id of the timer that resumes an event's intake."""
    return f"{INTAKE_RESUME}:{event_id}"


def _base_type(media: str) -> str:
    """``media`` without parameters, lower-cased (``Image/JPEG; q=1`` → ``image/jpeg``)."""
    return media.split(";", 1)[0].strip().lower()


def _model_reads(media: str | None) -> bool:
    """Whether a model reads ``media`` as a picture or document; case and parameters do not
    matter (review F12)."""
    if media is None:
        return False
    base = _base_type(media)
    return base.startswith(_PREFIXES_READ) or base in _TYPES_READ


def _declared(manifest: AppManifest | None, uri: str) -> str | None:
    """The media type the manifest declares for ``uri``'s resource template, if any."""
    if manifest is None:
        return None
    for decl in manifest.resources:
        fixed = decl.uri_template.split("{", 1)[0]
        if uri.startswith(fixed):
            return decl.mime_type
    return None


def readable(message: Message, manifests: Mapping[str, AppManifest]) -> list[ResourceRef]:
    """The resources of ``message`` that intake reads first: its own app's, of a media type a
    model reads, at most ``MAX_READS``, each with its media type filled in."""
    app = message.source.app
    if app == "ppma" or message.type == COMMAND_OUTCOME or message.type.startswith("import."):
        return []
    found: list[ResourceRef] = []
    for ref in message.resources:
        if not ref.uri.startswith(f"{app}://"):
            continue
        media = ref.mime_type or _declared(manifests.get(app), ref.uri)
        if _model_reads(media):
            found.append(ref.model_copy(update={"mime_type": media}))
    return found[:MAX_READS]


def repointed(message: Message, hold: Mapping[str, Any]) -> Message:
    """``message`` with each resource that was read pointing at its stored file; the original URI
    stays in its title, and a read that gave nothing leaves its resource as it was."""
    stored = {
        str(read["uri"]): read
        for read in dict(hold.get("reads", {})).values()
        if read.get("status") == "read" and read.get("file")
    }
    resources = []
    for ref in message.resources:
        read = stored.get(ref.uri)
        if read is None:
            resources.append(ref)
            continue
        name = ref.title or ref.uri
        resources.append(
            ResourceRef(
                uri=str(read["file"]),
                mime_type=str(read.get("mime_type") or ref.mime_type or ""),
                title=f"{name} ({ref.uri})" if name != ref.uri else ref.uri,
            )
        )
    return message.model_copy(update={"resources": resources})


def complete(hold: Mapping[str, Any]) -> bool:
    """Whether every read of ``hold`` is in (answered, failed or silent)."""
    return all(read.get("status") != "open" for read in dict(hold.get("reads", {})).values())


class IntakeReads:
    """The reads, holds and resume timers of intake (holds no state of its own)."""

    def __init__(self, commit: Commit, ingestor: Ingestor) -> None:
        self._commit = commit
        self._ingestor = ingestor

    # ------------------------------------------------------------------ fetch
    async def start(self, space: str, message: Message, *, decision_id: str) -> Handled | None:
        """Issue the reads and hold ``message``; ``None`` when it has nothing to read."""
        if not message.resources:  # the common case: no manifest read (review F5)
            return None
        refs = readable(message, await load_manifests(self._commit.state))
        if not refs:
            return None
        held = await self._commit.state.get(space, held_key(message.id))
        if held is not None and held.value is not None:  # a deleted hold is no hold (F11)
            # A replay of an event already held (recovery is at-least-once): its reads are out,
            # and its hold, maybe complete, must not be replaced (review F8).
            return await self._noop(
                space, message, decision_id, f"{message.id} is already held for its reads"
            )
        now = self._commit.clock()
        drafts = [
            CommandDraft(
                target=message.source.app,
                type=RESOURCES_READ,
                args={"uri": ref.uri},
                confidence=1.0,
                calibrated=True,
                rationale=f"read {ref.uri} before reading {message.type}",
                expires_at=now + READ_DEADLINE,
            )
            for ref in refs
        ]
        issued = self._commit.issue(drafts)
        if not issued.commands:
            return None
        deltas: list[Delta] = []
        reads: dict[str, dict[str, Any]] = {}
        for index, (position, draft) in enumerate(zip(issued.kept, issued.commands, strict=True)):
            read_id = command_id(decision_id, index)
            ref = refs[position]
            if draft.expires_at is not None:
                deltas.append(self._commit.expiry_timer(read_id, draft.expires_at))
            reads[read_id] = {
                "uri": ref.uri,
                "mime_type": ref.mime_type,
                "title": ref.title,
                "status": "open",
            }
        hold = {
            "event_id": message.id,
            "reads": reads,
            "created_at": now.isoformat(),
            "decision_id": decision_id,
        }
        deltas.append(Delta(key=held_key(message.id), value=hold))
        basis = (
            BasisRef("event", message.id),
            *(BasisRef("resource", ref.uri) for ref in refs),
        )

        async def build(version: int) -> Any:
            return decision(
                decision_id,
                rationale=(
                    f"read {len(reads)} resource(s) of {message.source.app} before reading "
                    f"{message.type} (ADR-0036)"
                ),
                basis=basis,
                deltas=deltas,
                commands=issued.commands,
                expected_version=version,
            )

        return await self._commit.apply(
            space,
            build,
            trigger=message.id,
            confidences=issued.confidences,
            causation_id=message.id,
            correlation_id=message.correlation_id,
        )

    async def _noop(self, space: str, message: Message, decision_id: str, why: str) -> Handled:
        noop = decision(decision_id, rationale=why, basis=(BasisRef("event", message.id),))

        async def build(version: int) -> Any:
            return decision(decision_id, rationale=why, basis=noop.basis, expected_version=version)

        return await self._commit.apply(space, build, trigger=message.id)

    # ------------------------------------------------------------------ answers
    async def holds(self, space: str) -> dict[str, tuple[str, dict[str, Any]]]:
        """Every open hold of ``space``, indexed by read id: its key and value (one scan)."""
        index: dict[str, tuple[str, dict[str, Any]]] = {}
        for record in await self._commit.state.list(space, prefix=HELD_PREFIX):
            if record.value is None:
                continue
            value = dict(record.value)
            for read_id in dict(value.get("reads", {})):
                index[read_id] = (record.key, value)
        return index

    async def hold_of(self, space: str, read_id: str) -> tuple[str, dict[str, Any]] | None:
        """The hold that waits for read ``read_id``: its key and value, else ``None``."""
        return (await self.holds(space)).get(read_id)

    async def issued_read(self, space: str, command_id_: str) -> bool:
        """Whether ``command_id_`` is a ``resources.read`` PPMA issued (an intake read has no
        work record, so this, with no work record, names one whose hold is gone)."""
        issued = await self._commit.state.get(space, f"commands/{command_id_}")
        return issued is not None and issued.value.get("type") == RESOURCES_READ

    async def answer(self, space: str, message: Message, *, decision_id: str) -> Handled | None:
        """A ``command.outcome`` of an intake read: keep its bytes, note it on the hold, discard
        its expiry and, when it was the last, schedule the resume. ``None`` for any other
        outcome. No model is asked (#297)."""
        read_id = message.causation_id or ""
        if not await self.issued_read(space, read_id):  # most outcomes: no hold scan (F9)
            return None
        found = await self.hold_of(space, read_id)
        if found is None:
            return None
        key, hold = found
        payload = CommandOutcomePayload.model_validate(message.payload)
        read = dict(hold["reads"][read_id])
        read.update(await self._kept(space, payload, read))
        hold["reads"] = {**hold["reads"], read_id: read}
        now = self._commit.clock()
        deltas: list[Delta] = [
            label_delta(
                read_id, status=payload.status.value, path=payload.path.value, outcome_id=message.id
            ),
            *await self._discard_expiry(space, read_id, now),
            *self._held(key, hold, now),
        ]
        proposal = await self._ingestor.record(
            space,
            message,
            decision_id=decision_id,
            summary=f"{event_summary(message)}: intake read {read['uri']} ({read['status']})",
        )
        rationale = f"intake read {read['uri']}: {read['status']}"

        async def build(version: int) -> Any:
            return decision(
                decision_id,
                rationale=rationale,
                basis=(*proposal.basis, BasisRef("event", str(hold["event_id"]))),
                deltas=(*proposal.deltas, *deltas),
                expected_version=version,
            )

        return await self._commit.apply(
            space,
            build,
            trigger=message.id,
            causation_id=message.id,
            correlation_id=message.correlation_id,
        )

    async def _kept(
        self, space: str, payload: CommandOutcomePayload, read: Mapping[str, Any]
    ) -> dict[str, Any]:
        """What the answer leaves on the read: the stored file, or why there is none."""
        if payload.status != OutcomeStatus.EXECUTED:
            return {"status": "failed", "detail": f"outcome {payload.status.value}"}
        result = payload.result if isinstance(payload.result, dict) else {}
        text = result.get("text")
        if not isinstance(text, str) or not text:
            return {"status": "failed", "detail": "no inline content (a url is not fetched)"}
        media = str(result.get("mime_type") or read.get("mime_type") or "")
        if len(text) > (MAX_READ_BYTES * 4) // 3 + 4 + len(text) // 76 * 2:
            # Bounded before decoding (review F3); line breaks of wrapped base64 allowed for.
            return {"status": "failed", "detail": "the content is over the inline limit"}
        if _textual(media):
            data = text.encode("utf-8")  # text/* and JSON travel as themselves (contract §8)
        else:
            try:
                # Line-wrapped (MIME) base64 is still base64 (review F6).
                data = base64.b64decode("".join(text.split()), validate=True)
            except (binascii.Error, ValueError):
                return {"status": "failed", "detail": "the content is not base64"}
        if len(data) > MAX_READ_BYTES:
            return {"status": "failed", "detail": f"{len(data)} bytes is over the inline limit"}
        stored = await self._commit.committer.store_file(
            space, data, mime_type=media or "application/octet-stream", origin_uri=str(read["uri"])
        )
        return {
            "status": "read",
            "file": f"{FILE_SCHEME}://sha256/{stored.file_id}",
            "mime_type": media or read.get("mime_type"),
            "size": stored.size,
        }

    async def _discard_expiry(self, space: str, read_id: str, at: datetime) -> list[Delta]:
        timer = await self._commit.state.get(space, f"{_EXPIRY_PREFIX}{read_id}")
        if timer is None or timer.value.get("status") != "pending":
            return []
        return [
            Delta(
                key=timer.key,
                value=self._commit.timer_done(dict(timer.value), status="discarded", at=at),
            )
        ]

    def _held(self, key: str, hold: dict[str, Any], at: datetime) -> list[Delta]:
        """The hold as it is now and, once complete, its resume timer, due now."""
        deltas = [Delta(key=key, value=hold)]
        if complete(hold):
            event_id = str(hold["event_id"])
            deltas.append(
                timer_record(
                    resume_timer_id(event_id),
                    at,
                    "pending",
                    {"kind": INTAKE_RESUME, "event_id": event_id},
                )
            )
        return deltas

    # ------------------------------------------------------------------ silence
    async def silent(self, space: str, read_ids: Sequence[str]) -> list[Delta]:
        """The hold deltas for reads whose deadline passed with no answer (the labels and timers
        are the expiry handler's); one delta per hold, however many of its reads went silent.
        Empty when none of ``read_ids`` is an intake read."""
        read_ids = [read_id for read_id in read_ids if await self.issued_read(space, read_id)]
        if not read_ids:  # an ordinary command's silence: no hold scan (review F13)
            return []
        holds: dict[str, dict[str, Any]] = {}
        index = await self.holds(space)  # one scan for every read id (review F4)
        for read_id in read_ids:
            if (found := index.get(read_id)) is None:
                continue
            key, hold = found
            hold = holds.get(key, hold)
            reads = dict(hold["reads"])
            if reads[read_id].get("status") == "open":
                reads[read_id] = {
                    **reads[read_id],
                    "status": "silent",
                    "detail": "no answer in time",
                }
            holds[key] = {**hold, "reads": reads}
        now = self._commit.clock()
        return [delta for key, hold in holds.items() for delta in self._held(key, hold, now)]
