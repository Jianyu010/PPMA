"""Native inbox tools: discover mission results and ask the owner before publishing (#1952)."""

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ppma.core.delivery import DeliveryRecord, PromotionState
from ppma.core.feed import confirmation_item
from ppma.runtime.outbound import OutboundDelivery
from ppma_contracts.envelope import Message
from ppma_contracts.ids import Ulid
from ppma_contracts.manifest import ToolDecl, ToolEffect
from ppma_contracts.standard import CommandOutcomePayload, OutcomePath, OutcomeStatus

LIST = "inbox.list_deliverable_missions"
DELIVER = "inbox.deliver_mission"

NEEDS_OWNER = (PromotionState.PENDING, PromotionState.FAILED)
"""A promotion the owner still decides or retries: what a delivery waits on a person for."""


class DeliveryArgs(BaseModel):
    """Exactly the publication proposed by the Commander; credentials are never arguments."""

    model_config = ConfigDict(extra="forbid")
    dispatch_id: Ulid
    target: str = Field(pattern=r"^github://[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", max_length=512)
    title: str = Field(min_length=1, max_length=240)
    body: str = Field(default="", max_length=20000)
    update_of: Ulid | None = None

    @field_validator("target")
    @classmethod
    def canonical_target(cls, value: str) -> str:
        """Native discovery uses one repository spelling and never a query/base variant."""
        return value.casefold()


TOOLS = (
    ToolDecl(
        name=LIST,
        description=(
            "List completed code missions with persisted patches and prior publication URLs. "
            "Use this before publishing existing work; missing workspace remotes "
            "are not a blocker. "
            "Do not choose between ambiguous tasks without asking the owner."
        ),
        input_schema={"type": "object", "properties": {}, "additionalProperties": False},
        effect=ToolEffect.NONE,
        reversible=True,
    ),
    ToolDecl(
        name=DELIVER,
        description=(
            "Prepare an owner confirmation card for publishing one completed mission as a GitHub "
            "draft PR. Use the exact dispatch_id and target from list_deliverable_missions. "
            "To advance an existing PPMA PR with a later repair, set update_of to its delivery_id; "
            "the repair must be based on that publication's commit. "
            "This proposal alone never publishes. Only the owner's confirmation publishes; "
            "command.outcome then returns the real PR URL or error. Never claim a PR exists before "
            "that successful outcome. Reuse an existing URL instead of creating duplicate work."
        ),
        input_schema=DeliveryArgs.model_json_schema(),
        effect=ToolEffect.EXTERNAL,
        reversible=False,
        requires_confirmation=True,
    ),
)


class InboxDelivery:
    """App-owned confirmation state; only the owner HTTP handler calls ``confirm``."""

    def __init__(
        self,
        outbound: OutboundDelivery | None,
        space: str,
        report: Callable[[Message, CommandOutcomePayload], Awaitable[None]],
    ) -> None:
        self.outbound = outbound
        self.space = space
        self.report = report
        self.pending: dict[str, tuple[Message, dict[str, Any]]] = {}
        self.closed: dict[str, dict[str, Any]] = {}
        self.locks: dict[str, asyncio.Lock] = {}

    async def receive(self, command: Message) -> None:
        """Accept a Core-issued tool command, with no external write on this path."""
        if command.id in self.pending or command.id in self.closed:
            return
        try:
            if self.outbound is None:
                raise ValueError("mission publishing is not configured on this backend")
            if command.type == LIST:
                if command.payload:
                    raise ValueError("list_deliverable_missions takes no arguments")
                result = {"missions": await self.outbound.candidates(self.space)}
                await self.report(
                    command,
                    CommandOutcomePayload(
                        status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result=result
                    ),
                )
                return
            args = DeliveryArgs.model_validate(command.payload)
            preview = await self.outbound.preview(self.space, **args.model_dump())
        except ValueError as exc:
            # Never echo model/user payloads through Pydantic's input_value diagnostics.
            await self.report(
                command,
                CommandOutcomePayload(
                    status=OutcomeStatus.REJECTED,
                    path=OutcomePath.AUTO,
                    detail=(
                        "Cannot prepare publication: invalid tool arguments."
                        if isinstance(exc, ValidationError)
                        else f"Cannot prepare publication: {exc}"
                    ),
                ),
            )
            return
        if preview["url"]:
            await self.report(
                command,
                CommandOutcomePayload(
                    status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result=preview
                ),
            )
            return
        self.pending[command.id] = (command, preview)

    async def items(self) -> list[dict[str, Any]]:
        """Pending confirmations and durable actual publication results for the Feed."""
        items = []
        for command, preview in list(self.pending.values()):
            if self._expired(command) and not self._lock(command.id).locked():
                await self.expire(command.id)
                continue
            items.append(self._card(command, preview))
        # Delivery records survive restarts; pending commands are replayed by Inbox._follow.
        if self.outbound is not None:
            for record in await self.outbound.recent(self.space):
                items.append(_record_card(record))
        return items

    async def waiting(self, space: str | None = None) -> list[dict[str, Any]]:
        """The deliveries that ask the owner for something, for the release timer (#2232).

        A publication the owner's policy withheld, or one PPMA could not activate, is the one
        thing a delivery waits on a person for; everything else it records is already settled.
        One it is activating at this moment is not waiting for anyone, even though ``auto``
        commits it ``pending`` before the target is called (review F3) — and that has to be
        judged on the record as it stands after the read, because a promotion can commit while
        the Feed's snapshot is being read (review F5).

        Every committed delivery is read, not the Feed's newest twenty (review F6): a proposal
        held through quiet hours or a full day's budget drops out of that window as newer
        publications commit, and the release timer would then prune its hold and never announce
        it, which is the opposite of what a waiting publication is for. Only the two states that
        ask are confirmed one by one, so the extra reads stay with the rare candidates.
        """
        if self.outbound is None:
            return []
        scope = space or self.space
        asking: list[dict[str, Any]] = []
        for record in await self.outbound.list(scope):
            if record.promotion not in NEEDS_OWNER:
                continue
            current = await self.outbound.committed(scope, record.delivery_id)
            if (
                current is not None
                and current.promotion in NEEDS_OWNER
                and not self.outbound.activating(current)
            ):
                asking.append(_record_card(current))
        return asking

    async def expire(self, command_id: str) -> None:
        """Settle an expired proposal even when no owner is watching the Feed."""
        async with self._lock(command_id):
            pending = self.pending.get(command_id)
            if pending is not None and self._expired(pending[0]):
                await self._finish(*pending, OutcomeStatus.EXPIRED)

    def owns(self, command_id: str) -> bool:
        """Whether a confirmation id belongs to this native app."""
        return command_id in self.pending or command_id in self.closed

    async def confirm(self, command_id: str, action: str, digest: str) -> dict[str, Any]:
        """Publish only the immutable preview that the authenticated owner approved."""
        async with self._lock(command_id):
            if command_id in self.closed:
                done = self.closed[command_id]
                if done["digest"] != digest:
                    raise ValueError("The request changed. Look at it again.")
                return done
            waiting = self.pending.get(command_id)
            if waiting is None:
                raise ValueError("Nothing waits for that answer any more.")
            command, preview = waiting
            card = self._card(command, preview)
            if digest != card["digest"]:
                raise ValueError("The request changed. Look at it again.")
            if self._expired(command):
                return await self._finish(command, preview, OutcomeStatus.EXPIRED)
            if action != "allow":
                status = OutcomeStatus.DISMISSED if action == "dismiss" else OutcomeStatus.REJECTED
                return await self._finish(command, preview, status)
            assert self.outbound is not None
            try:
                record = await self.outbound.request(
                    self.space,
                    preview["dispatch_id"],
                    preview["target"],
                    title=preview["title"],
                    body=preview["body"],
                    expected=(preview["base"], preview["patch_sha256"]),
                    update_of=preview.get("update_of"),
                    command_id=command.id,
                    decision_id=command.decision_id,
                )
            except ValueError as exc:
                return await self._finish(command, preview, OutcomeStatus.FAILED, error=str(exc))
            result = record.model_dump(mode="json")
            status = OutcomeStatus.EXECUTED if record.url else OutcomeStatus.FAILED
            return await self._finish(command, preview, status, result=result, error=record.error)

    async def _finish(
        self,
        command: Message,
        preview: dict[str, Any],
        status: OutcomeStatus,
        *,
        result: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        await self.report(
            command,
            CommandOutcomePayload(
                status=status, path=OutcomePath.ASKED, result=result, detail=error
            ),
        )
        done = self._card(command, preview) | {
            "status": status.value,
            "result": result,
            "detail": error,
        }
        self.closed[command.id] = done
        self.pending.pop(command.id, None)
        while len(self.closed) > 200:
            oldest = next(iter(self.closed))
            del self.closed[oldest]
            self.locks.pop(oldest, None)
        return done

    def _lock(self, command_id: str) -> asyncio.Lock:
        """Serialize one proposal without blocking other cards or Feed reads."""
        return self.locks.setdefault(command_id, asyncio.Lock())

    @staticmethod
    def deadline(command: Message) -> datetime:
        """Message validation requires an expiry on every command (events alone may omit it)."""
        assert command.expires_at is not None
        return command.expires_at

    def _expired(self, command: Message) -> bool:
        return self.deadline(command) <= datetime.now(UTC)

    def _card(self, command: Message, preview: dict[str, Any]) -> dict[str, Any]:
        digest = hashlib.sha256(
            json.dumps(
                {"command_id": command.id, **preview}, sort_keys=True, separators=(",", ":")
            ).encode()
        ).hexdigest()
        prompt = (
            f"{preview['target']}\n{preview['title']}\n{preview['body']}\n"
            f"Mission: {preview['dispatch_id']}\nBase: {preview['base']}\n"
            f"SHA-256: {preview['patch_sha256']} ({preview['patch_bytes']} bytes)\n"
            f"[mission.patch]({preview['patch_url']})"
        )
        if preview.get("update_url"):
            prompt += (
                f"\nUpdate existing PR: {preview['update_url']}"
                f"\nExpected head: {preview['expected_head']}"
            )
        return confirmation_item(
            app="inbox",
            command_id=command.id,
            tool=DELIVER,
            heading="Update mission PR?"
            if preview.get("update_of")
            else "Publish mission as draft PR?",
            prompt=prompt,
            choices=[
                {
                    "label": "Allow",
                    "effect": "Update the shown PR"
                    if preview.get("update_of")
                    else "Publish this patch as a draft PR",
                },
                {"label": "Don't allow", "effect": "Do not publish"},
            ],
            decision_id=command.decision_id,
            occurred_at=command.occurred_at,
            expires_at=self.deadline(command),
            digest=digest,
            now=datetime.now(UTC),
        )


def _record_card(record: DeliveryRecord) -> dict[str, Any]:
    """One committed delivery as the Feed lists it (#2223).

    A publication the target withheld is not delivered in the sense the Feed means: it waits for
    the owner, because the target's policy asks before anything becomes active (ADR-0053). That
    card therefore reads ``pending`` and carries the record's own target, kind and state, so the
    owner's surface can activate it without parsing an id. A refused activation says why instead
    of hiding behind the URL the delivery already has.

    The artifact the owner is asked about is the one the target withheld: ``promotion_url`` is the
    location the target named for it, and a receipt URL may name something else entirely — a commit,
    or nothing the owner can open (ADR-0053 §1). Where such a location exists it comes first, so the
    card never asks the owner to activate something it will not show them.

    A card that waits on a person says so at announcement weight (#2232 review F1): a withheld or
    refused publication is ``warning`` and names the wait in its title, because the desktop turns a
    released item into a notification and an ``info`` notice reads as news, not as a request. A
    delivery that succeeded and was published active keeps the quiet shape it always had.
    """
    waiting = record.promotion is PromotionState.PENDING
    failed = record.promotion is PromotionState.FAILED
    where = record.promotion_url or record.url
    if waiting:
        title = "Publication waiting for you"
    elif failed:
        title = "Publication could not be activated"
    else:
        title = "Mission publication"
    return {
        "id": "delivery." + record.delivery_id,
        "kind": "notification",
        "app": "inbox",
        "tool": DELIVER,
        "decision_id": record.decision_id,
        "created_at": record.updated_at.isoformat(),
        "status": "pending" if waiting else "delivered",
        "severity": "warning" if waiting or failed or not where else "info",
        "title": title,
        "body": record.promotion_error or where or record.error or "Publishing…",
        "delivery_url": where,
        "delivery_id": record.delivery_id,
        "target": record.target,
        "promotion": record.promotion.value,
        "promotion_kind": record.promotion_kind,
        "options": None,
        "allow_free_text": False,
        "link": None,
        "answer": None,
    }
