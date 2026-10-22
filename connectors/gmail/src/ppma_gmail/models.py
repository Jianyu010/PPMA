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

    def subject(self) -> str:
        """The subject header, or ``""``; the title an ``app.holder`` report carries."""
        headers = self.payload.get("headers", [])
        for header in headers if isinstance(headers, list) else []:
            if not isinstance(header, dict):
                continue
            value = header.get("value")
            if str(header.get("name", "")).lower() == "subject" and isinstance(value, str):
                return value[:10000]
        return ""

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
            )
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
