"""``ReplayAgent``: record/replay for the ``ask`` port over a cassette.

In ``record`` mode a request whose key is already recorded is answered from the cassette (a
*hit*), otherwise the inner agent answers live and the answer is appended; in ``replay`` mode the
inner agent is never called and a request with no recorded answer raises ``ReplayMiss``
(permanent) after an ERROR log. The key is the sha256 of the canonical request: task,
instructions, question, shape, context blocks, tools, attachment digests, optional history,
an answer schema moved into the instructions (``shape_in_instructions``), and source/sensitivity
metadata. The latter prevents otherwise identical content from being reused across distinct trust
contexts (#158). Budget and deadline are excluded so replay
can use a different clock. Legacy recordings made with different labels/source metadata
need re-recording; there is deliberately no unsafe fallback to the old key.

Every answer says where it came from (invariant 9, PPMA#324): a live answer in record mode keeps
the inner agent's provenance with its adapter marked ``record:`` (``record:claude-code``), and a
hit, in either mode, keeps the recorded provenance with its adapter marked ``replay:``. The
cassette stores the inner provenance unmarked. Confidence is never promoted (invariant 10).

In record mode an identical request that arrives while the first is still being answered waits
for it instead of calling the model again, and is then a hit: the take makes one live call per
key, so the live/hit counts match the calls actually made. If the first fails for good, the
waiters fail the same way; if it is cancelled or fails transiently, each waiter asks again.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from ppma.hyper_agent.adapters.replay.cassette import (
    RECORD_MARK,
    AskPayload,
    AskRecord,
    CassetteError,
    CassetteStore,
    ReplayMiss,
    provenance_from_payload,
    provenance_payload,
    request_key,
    usage_from_payload,
    usage_payload,
)
from ppma.hyper_agent.ports import (
    Agent,
    AskAnswer,
    AskRequest,
    Attachment,
    HistoryMessage,
    JsonShape,
    OptionsShape,
    TransientInferenceError,
)

_logger = logging.getLogger(__name__)


def _key_metadata(identity: dict[str, Any], sensitivity: frozenset[str] | None) -> dict[str, Any]:
    """Isolate policy contexts, including the unstamped-vs-public distinction."""
    if sensitivity is not None:
        identity["sensitivity"] = sorted(sensitivity)
    return identity


def _history_identity(message: HistoryMessage) -> dict[str, Any]:
    identity = _key_metadata({"role": message.role, "text": message.text}, message.sensitivity)
    if message.sources:
        # Source IDs are an unordered provenance set, unlike conversation history.
        identity["sources"] = sorted(message.sources)
    return identity


def _attachment_identity(attachment: Attachment) -> dict[str, Any]:
    identity = _key_metadata(
        {"name": attachment.name, "mime_type": attachment.mime_type}, attachment.sensitivity
    )
    if attachment.data is not None:
        identity["sha256"] = hashlib.sha256(attachment.data).hexdigest()
    else:
        identity["uri"] = attachment.uri
    return identity


def _shape_identity(request: AskRequest) -> dict[str, Any]:
    shape = request.shape
    if isinstance(shape, JsonShape):
        return {"kind": "json", "schema": dict(shape.schema)}
    if isinstance(shape, OptionsShape):
        identity: dict[str, Any] = {"kind": "options", "options": list(shape.options)}
        if shape.abstain is not None:
            # Two asks that differ only in which option means "no choice" are different asks;
            # absent, the key is unchanged, so cassettes recorded before #155 still match.
            identity["abstain"] = shape.abstain
        return identity
    return {"kind": "text"}


def ask_request_key(request: AskRequest) -> str:
    """Key the request's prompt and its stable source/trust context, not its clock.

    This distinguishes equal text from differently labelled or sourced contexts (#158).
    Unstamped requests without history retain their prior key for cassette compatibility.
    """
    payload: dict[str, Any] = {
        "port": "ask",
        "task": request.task,
        "instructions": request.instructions,
        "question": request.question,
        "shape": _shape_identity(request),
        "context": [
            _key_metadata(
                {"label": block.label, "content": block.content, "media_type": block.media_type},
                block.sensitivity,
            )
            for block in request.context
        ],
        "tools": [
            {"name": tool.name, "description": tool.description, "schema": dict(tool.schema)}
            for tool in request.tools
        ],
        "attachments": [_attachment_identity(item) for item in request.attachments],
    }
    _key_metadata(payload, request.sensitivity)
    if request.history:
        payload["history"] = [_history_identity(message) for message in request.history]
    if request.shape_in_instructions:
        # Off (the default) the key is unchanged, so old cassettes still match (#1009).
        payload["shape_in_instructions"] = True
    return request_key(payload)


def s1_request_key(request: AskRequest, *, engine: str, version: str) -> str:
    """Version-isolated S1 key: immutable engine version plus the full request identity.

    Opt-in only; the legacy S2 cassette key and file format are unchanged.
    Missing identities never fall back to a potentially cross-version cache hit.
    """
    if not isinstance(engine, str) or not isinstance(version, str):
        raise CassetteError("S1 cache requires an engine identity and immutable version")
    engine, version = engine.strip(), version.strip()
    if not engine or not version:
        raise CassetteError("S1 cache requires an engine identity and immutable version")
    return request_key(
        {
            "namespace": "s1-key-v1",
            "engine": engine,
            "version": version,
            "ask": ask_request_key(request),
        }
    )


def local_request_key(
    request: AskRequest,
    *,
    provider: str,
    model: str,
    base_url: str,
    policy_version: str,
) -> str:
    """The optional local leg's own cassette namespace (#773 A01, A02).

    One store holds both legs of an ask, so each leg has to name itself. Without that, a take
    recorded while the API answered would be replayed to the local model, and a local answer would
    be handed back as the API's own work — the confusion A02's "the winner and its purpose are
    right" forbids. The engine is in the key because a recording belongs to the model that made
    it: replaying `qwen3:4b`'s answer to `qwen3:8b` is a wrong answer, not a stale one, and two
    endpoints that happen to serve the same model name are different engines too.

    The dial is deliberately *not* here. ``strictness`` decides which leg is asked first, not what
    an engine answers, so moving it must not invalidate recordings — otherwise sliding the
    preference would look like a change of engine. ``policy_version`` is here, because it is what
    the prompts and labels mean: an answer recorded under older routing semantics is not an answer
    this build's policy would have produced.

    Opt-in, like ``s1_request_key``: the legacy key and the cassette file format are unchanged, and
    a leg that does not ask for a namespace keeps the old hash.
    """
    return request_key(
        {
            "namespace": "local-key-v1",
            "leg": "local",
            "provider": provider,
            "model": model,
            "base_url": base_url,
            "policy": policy_version,
            "ask": ask_request_key(request),
        }
    )


def api_request_key(
    request: AskRequest,
    *,
    adapter: str,
    model: str,
    base_url: str,
    policy_version: str,
) -> str:
    """The API leg's own cassette namespace, so a take names the engine that gave it (#773 A01).

    The local leg has named itself since A01's first half; this is the same treatment for the side
    that answers first. Without it the API leg keeps the plain request key, which names no engine
    at all: a take recorded from an ``openai`` main replays without complaint to a ``claude-code``
    main, and those two mains answer the same free-form question very differently. Handing one
    engine's words to another is not a stale answer but a wrong one, so the adapter, the model and
    the endpoint go in the key beside the request itself.

    ``model`` and ``base_url`` are empty strings when the main slot does not name them, which is
    ordinary for a CLI or the gateway. A take is then filed under its adapter alone, and the gap is
    stated rather than filled in from a guess, the way ``EngineIdentity`` states an unstated model.
    Two endpoints that happen to serve one model name are different engines here too.

    ``policy_version`` is here for the reason the local key gives it: it is what the prompts and
    labels mean, so an answer recorded under older routing semantics is not one this build would
    have produced. The dial is deliberately absent: sliding the preference between the two legs is
    not a change of engine, and must not invalidate a recording.

    Opt-in, like ``s1_request_key`` and ``local_request_key``: a leg that does not ask for a
    namespace keeps the hash it had, and the cassette file format is unchanged.
    """
    return request_key(
        {
            "namespace": "api-key-v1",
            "leg": "api",
            "adapter": adapter,
            "model": model,
            "base_url": base_url,
            "policy": policy_version,
            "ask": ask_request_key(request),
        }
    )


def _payload(answer: AskAnswer) -> AskPayload:
    try:
        return AskPayload(
            text=answer.text,
            value=answer.json,
            options=dict(answer.options) if answer.options is not None else None,
            calibrated=answer.calibrated,
            usage=usage_payload(answer.usage),
            provenance=provenance_payload(answer.provenance),
            calls=answer.calls,
            abstained=answer.abstained,
        )
    except ValidationError as exc:
        raise CassetteError(f"inner answer is not recordable: {exc}") from exc


class ReplayAgent:
    """Record/replay wrapper for the ``ask`` port; see the module docstring.

    ``clock`` is accepted for uniform wiring with the other replay wrappers; replay preserves
    the recorded provenance time, so it is not used.
    """

    def __init__(
        self,
        cassette: CassetteStore,
        inner: Agent | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
        key: Callable[[AskRequest], str] | None = None,
        s1_engine: tuple[str, str] | None = None,
    ) -> None:
        if cassette.mode == "record" and inner is None:
            raise CassetteError("ReplayAgent in record mode requires an inner agent")
        if s1_engine is not None:
            if key is not None:
                raise CassetteError("S1 key cannot be combined with a custom cassette key")
            if not isinstance(s1_engine, tuple) or len(s1_engine) != 2:
                raise CassetteError("S1 cache requires an (engine, version) pair")
            engine, version = s1_engine
            if not isinstance(engine, str) or not isinstance(version, str):
                raise CassetteError("S1 cache requires an engine identity and immutable version")
            engine, version = engine.strip(), version.strip()
            if not engine or not version:
                raise CassetteError("S1 cache requires an engine identity and immutable version")

            def s1_key(request: AskRequest) -> str:
                return s1_request_key(request, engine=engine, version=version)

            key = s1_key
        self._cassette = cassette
        self._inner = inner
        self._key = key if key is not None else ask_request_key
        self._in_flight: dict[str, asyncio.Future[AskRecord | Exception | None]] = {}

    @property
    def name(self) -> str:
        """The adapter id."""
        return "replay"

    async def ask(self, request: AskRequest) -> AskAnswer:
        """Answer from the cassette, recording the inner agent's answer first in record mode."""
        key = self._key(request)
        cached = self._cassette.get("ask", key)
        if isinstance(cached, AskRecord):
            # In record mode a hit means part of the take is not live, so say so.
            level = logging.INFO if self._cassette.mode == "record" else logging.DEBUG
            _logger.log(level, "cassette hit: task=%s key=%s", request.task, key[:12])
            return self._replay(cached)
        if self._cassette.mode == "replay":
            _logger.error("replay miss: task=%s key=%s", request.task, key[:12])
            raise ReplayMiss(f"no recorded ask for task {request.task!r} (key {key})")
        pending = self._in_flight.get(key)
        if pending is not None:
            # The same question is being answered right now: wait for that answer.
            waited = await asyncio.shield(pending)
            if waited is None:  # the first ask was cancelled or failed transiently: ask again
                return await self.ask(request)
            if isinstance(waited, Exception):  # it failed for good: so does this identical ask
                raise waited
            _logger.info(
                "cassette hit: task=%s key=%s (asked concurrently)", request.task, key[:12]
            )
            return self._replay(waited)
        future: asyncio.Future[AskRecord | Exception | None] = (
            asyncio.get_running_loop().create_future()
        )
        self._in_flight[key] = future
        try:
            return await self._record(request, key, future)
        except TransientInferenceError:
            raise
        except Exception as exc:
            if not future.done():
                future.set_result(exc)
            raise
        finally:
            if not future.done():
                future.set_result(None)
            self._in_flight.pop(key, None)

    async def _record(
        self, request: AskRequest, key: str, future: asyncio.Future[AskRecord | Exception | None]
    ) -> AskAnswer:
        """Ask the inner agent, store the answer and hand it to any identical request waiting."""
        assert self._inner is not None
        answer = await self._inner.ask(request)
        payload = _payload(answer)
        record = AskRecord(key=key, task=request.task, response=payload)
        stored = await self._cassette.put(record)
        assert isinstance(stored, AskRecord)
        future.set_result(stored)
        if stored is not record:
            # Another agent on the same cassette (an earlier reset generation still finishing)
            # recorded this key first. This answer was still a live call, so it says so; the
            # cassette keeps the first answer, and a replay gives that one.
            _logger.info("cassette kept an earlier answer: task=%s key=%s", request.task, key[:12])
        marked = replace(answer.provenance, adapter=RECORD_MARK + answer.provenance.adapter)
        return replace(answer, provenance=marked)

    @staticmethod
    def _replay(record: AskRecord) -> AskAnswer:
        payload = record.response
        return AskAnswer(
            text=payload.text,
            json=payload.value,
            options=dict(payload.options) if payload.options is not None else None,
            calibrated=payload.calibrated,
            provenance=provenance_from_payload(payload.provenance),
            usage=usage_from_payload(payload.usage),
            calls=payload.calls,
            abstained=payload.abstained,
        )


if TYPE_CHECKING:
    from pathlib import Path

    _check_agent: Agent = ReplayAgent(CassetteStore(Path("x"), mode="replay"))
