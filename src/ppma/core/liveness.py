"""Types of trusted transport observations; app reports use the north contract."""

from typing import Literal

from ppma_contracts.base import AppId, ContractModel, UtcDatetime
from ppma_contracts.envelope import Message

STREAM_STATUS = "ppma.app_stream_status"


class StreamStatus(ContractModel):
    """PPMA's observation, never an app-supplied assertion about another app."""

    app: AppId
    state: Literal["ok", "disconnected"]
    reason: str
    since: UtcDatetime
    initial: bool = False


def stream_status(message: Message) -> StreamStatus | None:
    """PPMA's own transport observation carried by ``message``, or ``None``."""
    if message.source.app != "ppma" or message.type != STREAM_STATUS:
        return None
    return StreamStatus.model_validate(message.payload)
