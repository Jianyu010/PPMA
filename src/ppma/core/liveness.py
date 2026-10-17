"""Types of trusted transport observations; app reports use the north contract."""

from typing import Literal

from ppma_contracts.base import AppId, ContractModel, UtcDatetime

STREAM_STATUS = "ppma.app_stream_status"


class StreamStatus(ContractModel):
    """PPMA's observation, never an app-supplied assertion about another app."""

    app: AppId
    state: Literal["ok", "disconnected"]
    reason: str
    since: UtcDatetime
    initial: bool = False
