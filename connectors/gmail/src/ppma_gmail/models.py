"""Gmail-owned facts, bounded plain-text resources and a manifest with no write tools."""

import base64
import binascii
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from ppma_contracts.flow import Sensitivity
from ppma_contracts.manifest import AppManifest, EventTypeDecl, ResourceDecl
from ppma_gmail.holders import work


class Mail(BaseModel):
    """Whitelist business fields; provider authorization and transport fields are excluded."""

    id: str = Field(pattern=r"^[a-zA-Z0-9_-]+$")
    threadId: str
    internalDate: str = Field(pattern=r"^[0-9]{1,15}$")
    snippet: str = Field(default="", max_length=10000)
    labelIds: list[str] = Field(default_factory=list)
    payload: dict[str, Any] = Field(default_factory=dict)

    @property
    def occurred_at(self) -> datetime:
        return datetime.fromtimestamp(int(self.internalDate) / 1000, UTC)

    def fact(self) -> dict[str, Any]:
        headers = self.payload.get("headers", [])
        selected = {}
        for header in headers if isinstance(headers, list) else []:
            if not isinstance(header, dict):
                continue
            name, value = header.get("name"), header.get("value")
            if (
                isinstance(name, str)
                and name.lower() in {"subject", "from", "to", "date", "list-id"}
                and isinstance(value, str)
            ):
                selected[name.lower()] = value[:10000]
        return {
            "upstream_id": self.id,
            "thread_id": self.threadId,
            # The thread's work URI, the same the app.holder report and a Worker use (ADR-0041).
            "work": work(self.threadId),
            "received_at": self.occurred_at.isoformat(),
            "snippet": self.snippet,
            "headers": selected,
            # Gmail's own labels (``CATEGORY_PROMOTIONS``, ``INBOX``, …): facts the mailbox
            # reports, which PPMA's intake filters may group by (ADR-0042).
            "labels": [label for label in self.labelIds if isinstance(label, str)][:20],
        }

    def header(self, name: str) -> str:
        """One header's value, case-insensitive and bounded, or ``""``; the first one wins."""
        headers = self.payload.get("headers", [])
        wanted = name.lower()
        for header in headers if isinstance(headers, list) else []:
            if not isinstance(header, dict):
                continue
            value = header.get("value")
            if str(header.get("name", "")).lower() == wanted and isinstance(value, str):
                return value[:10000]
        return ""

    def subject(self) -> str:
        """The subject header, or ``""``; the title an ``app.holder`` report carries."""
        return self.header("subject")

    def text(self) -> str:
        """Read inline text/plain MIME parts only; never fetch attachments or render HTML."""
        pending = [self.payload]
        content: list[str] = []
        size, count = 0, 0
        while pending and count < 100:
            part = pending.pop()
            count += 1
            children = part.get("parts", [])
            if isinstance(children, list):
                pending.extend(child for child in children[:100] if isinstance(child, dict))
            body = part.get("body", {})
            if part.get("mimeType") != "text/plain" or not isinstance(body, dict):
                continue
            data = body.get("data", "")
            if not isinstance(data, str) or len(data) > 1400000:
                continue
            try:
                raw = base64.b64decode(data + "=" * (-len(data) % 4), altchars=b"-_", validate=True)
            except (ValueError, binascii.Error):
                continue
            size += len(raw)
            if size > 1024 * 1024:
                break
            content.append(raw.decode("utf-8", errors="replace"))
        return "\n".join(content)


_CANDIDATE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["text", "evidence", "at", "precision", "timezone", "reason", "days", "clock"],
    "properties": {
        "text": {"type": "string", "description": "The date expression as the mail wrote it."},
        "evidence": {"type": "string", "description": "The sentence the expression came from."},
        "at": {
            "type": ["string", "null"],
            "description": "The instant (ISO 8601, with its offset) or the date, once settled.",
        },
        "precision": {"enum": ["date", "datetime", None]},
        "timezone": {"type": ["string", "null"]},
        "reason": {
            "enum": ["year", "date_order", "timezone", "relative", None],
            "description": "Why this candidate is unresolved; null once it is an instant.",
        },
        "days": {
            "type": "array",
            "items": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
            "description": (
                "Every month/day this statement can name, as ``[month, day]``, even when the year, "
                "the zone or a numeric date's order is open; empty when it names no day."
            ),
        },
        "clock": {
            "type": ["string", "null"],
            "description": (
                "The time of day the statement wrote, as written, when it wrote one; null when it "
                "named a day only."
            ),
        },
    },
}
"""One deadline candidate: what the mail wrote and what could not be settled (#1003)."""

ASSIGNMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "id",
        "upstream_id",
        "thread_id",
        "work",
        "received_at",
        "sender",
        "course",
        "task",
        "task_evidence",
        "due",
        "due_candidates",
        "ambiguous",
        "change",
        "previous_due",
    ],
    "properties": {
        "id": {
            "type": "string",
            "description": (
                "The assignment's own id: one thread and one task. PPMA keeps one entry per "
                "assignment and updates it as the notice moves (ADR-0046 point 2, #1279)."
            ),
        },
        "upstream_id": {"type": "string"},
        "thread_id": {"type": "string"},
        "work": {"type": "string", "description": "The thread's work URI (ADR-0041)."},
        "received_at": {"type": "string"},
        "sender": {"type": "string"},
        "course": {"type": ["string", "null"], "description": "e.g. ``CS 101``, else null."},
        "task": {"type": "string", "minLength": 1},
        "task_evidence": {"type": "string"},
        "due": {
            "type": ["object", "null"],
            "description": "The one deadline the mail settles; null when PPMA has to ask.",
        },
        "due_candidates": {"type": "array", "items": _CANDIDATE_SCHEMA},
        "ambiguous": {
            "type": ["object", "null"],
            "additionalProperties": False,
            "required": ["reason"],
            "properties": {
                "reason": {
                    "enum": ["conflicting", "year", "date_order", "timezone", "relative", "no_date"]
                }
            },
        },
        "change": {
            "enum": ["new", "changed"],
            "description": "``new`` for the first report of this task, ``changed`` after it moved.",
        },
        "previous_due": {
            "type": ["string", "null"],
            "description": "The instant last reported for this task, when this report changes it.",
        },
    },
}
"""A course notice as the connector reports it: facts with provenance, never a chosen date."""


def manifest() -> AppManifest:
    """Mailbox reads never authorize sending, labelling, deleting or marking mail read.

    Every event is labelled ``personal`` for the flow policy (ADR-0033): what is in someone's
    mailbox may reach another app only once the owner clears that app for personal information.
    """
    return AppManifest(
        app="gmail",
        version="0.1.0",
        display_name="Gmail (read-only)",
        emits=[
            EventTypeDecl(
                type="gmail.message_received",
                description="An incoming message was observed.",
                payload_schema={"type": "object", "required": ["upstream_id", "received_at"]},
                sensitivity=Sensitivity.PERSONAL,
            ),
            EventTypeDecl(
                type="gmail.assignment_notice",
                description=(
                    "A course or assignment notice was read: its task, course and every deadline "
                    "candidate with the sentence it came from. ``due`` is null when the mail does "
                    "not settle one, so PPMA asks rather than guess."
                ),
                payload_schema=ASSIGNMENT_SCHEMA,
                sensitivity=Sensitivity.PERSONAL,
            ),
        ],
        tools=[],
        resources=[
            ResourceDecl(
                uri_template="gmail://message/{id}",
                name="Gmail message",
                description="Read headers, snippet and inline plain text from this test mailbox.",
                mime_type="application/json",
            )
        ],
    )
