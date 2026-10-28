"""Feishu/Lark connector manifest: chat sensing and one approved, bounded outbound send.

The app declares the two things it can do on the north contract: it emits
``feishu.message_received`` for messages it may read, and it accepts ``feishu.send_text`` — a
message to other people, so ``effect: send``, which PPMA always asks before running and no
learned or pinned threshold can lower (docs/contract.md §6, PPMA#1033).

``acts_as: own_account`` is the honest declaration: a Feishu app posts as its own bot identity,
never as the person who installed it, so PPMA never claims these messages are the user's own
words (#1524). One text, one chat, bounded length: what the owner approves is exactly what is
sent.
"""

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ppma_contracts.flow import Sensitivity
from ppma_contracts.manifest import (
    ActsAs,
    AppManifest,
    EventTypeDecl,
    ResourceDecl,
    ToolDecl,
    ToolEffect,
)

APP = "feishu"
VERSION = "0.1.0"
DISPLAY_NAME = "Feishu / Lark"

MAX_TEXT = 4000
"""The longest text one approved send may carry. Bounded so the approval shows the whole message
and a single command can never become a bulk drop."""

CHAT_ID = r"^oc_[A-Za-z0-9_-]{1,120}$"
"""Feishu chat ids are ``oc_`` prefixed; the shape is checked before any network call."""


class ReadDocument(BaseModel):
    """An explicitly requested Feishu or Lark upgraded document URL."""

    model_config = ConfigDict(extra="forbid")
    url: str = Field(
        min_length=1, max_length=2048, description="HTTPS link to a shared docx document."
    )


class SendText(BaseModel):
    """Args of ``feishu.send_text``: one chat and one bounded plain-text message."""

    model_config = ConfigDict(extra="forbid")

    chat_id: str = Field(
        min_length=3,
        max_length=128,
        pattern=CHAT_ID,
        description="The chat the message goes to; it must be one this connector has observed.",
    )
    text: str = Field(
        min_length=1,
        max_length=MAX_TEXT,
        description="The message's plain text; no formatting, attachments or mentions of everyone.",
    )

    @model_validator(mode="after")
    def _bounded_plain_text(self) -> Self:
        if not self.text.strip():
            raise ValueError("text must not be blank")
        if "\x00" in self.text:
            raise ValueError("text must not carry NUL")
        lowered = self.text.lower()
        if "@_all" in lowered or "@all" in lowered:
            # A broadcast to everyone in a workspace chat is never one person's approval to make.
            raise ValueError("a PPMA send must not address everyone in the chat")
        return self


def manifest() -> AppManifest:
    """The connector's north-contract registration; the SDK fills in ``ui_commands``."""
    return AppManifest(
        app=APP,
        version=VERSION,
        display_name=DISPLAY_NAME,
        emits=[
            EventTypeDecl(
                type="feishu.message_received",
                description="A text message in a chat this connector may read was observed.",
                payload_schema={
                    "type": "object",
                    "required": ["upstream_id", "chat_id", "chat_name", "revision", "received_at"],
                    "properties": {
                        "upstream_id": {"type": "string"},
                        "chat_id": {"type": "string"},
                        "chat_name": {"type": "string"},
                        "revision": {"type": "string"},
                        "received_at": {"type": "string"},
                        "sender": {"type": "string"},
                        "sender_is_app": {"type": "boolean"},
                        "text": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
                sensitivity=Sensitivity.PERSONAL,
                responds_to_ppma=True,
            )
        ],
        tools=[
            ToolDecl(
                name="feishu.read_document",
                description=(
                    "Read bounded plain text from a Feishu/Lark docx URL shared with "
                    "this application. Reports truncation."
                ),
                effect=ToolEffect.NONE,
                reversible=True,
                input_schema=ReadDocument.model_json_schema(),
            ),
            ToolDecl(
                name="feishu.send_text",
                description="Send one bounded plain-text message to a Feishu/Lark chat as PPMA.",
                effect=ToolEffect.SEND,
                reversible=False,
                input_schema=SendText.model_json_schema(),
            ),
        ],
        resources=[
            ResourceDecl(
                uri_template="feishu://message/{chat_id}/{message_id}",
                name="Feishu message",
                description="Read one observed message: its text, sender and chat.",
                mime_type="application/json",
            )
        ],
        acts_as=ActsAs.OWN_ACCOUNT,
    )
