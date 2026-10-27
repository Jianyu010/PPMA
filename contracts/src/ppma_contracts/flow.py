"""Flow policy: sensitivity labels and the owner's clearances (docs/contract.md §6a, ADR-0033).

Sensing is open; egress is cleared. An app labels each event type it emits
(``EventTypeDecl.sensitivity``); the owner may relabel an event type per space and pins, per
``(label, target app)``, whether information carrying that label may reach that app: ``full``,
``deny``, ``limited`` (only with the values removed) or ``ask`` (not decided, the default). PPMA
withholds a command whose provenance carries
a label its target is not cleared for, and lists the undecided ones as pending flows. Every route
here is the owner's (ADR-0030); an app can never widen its own clearance.
"""

import logging
import re
from enum import StrEnum

from pydantic import Field

from ppma_contracts.base import AppId, ContractModel, MessageType, UtcDatetime

logger = logging.getLogger(__name__)
_LEVEL_VALUE = re.compile(r"[a-z][a-z_]*")


class Sensitivity(StrEnum):
    """How sensitive an event type's information is (ADR-0033 decision 1).

    An event type with no label, declared or set by the owner, counts as ``health``,
    ``financial`` and ``personal`` at once. ``general`` needs no clearance.
    """

    HEALTH = "health"
    FINANCIAL = "financial"
    PERSONAL = "personal"
    GENERAL = "general"


class ClearanceLevel(StrEnum):
    """Whether a label may flow to a target app (ADR-0033 decisions 4 and 9).

    ``limited`` lets a command through only in a reduced form: the arguments the tool's
    ``input_schema`` marks as carrying values are removed, times and generic titles stay. A
    consumer that does not know the value reads it as ``ask`` (undecided, so commands are held).
    """

    ASK = "ask"
    FULL = "full"
    DENY = "deny"
    LIMITED = "limited"

    @classmethod
    def _missing_(cls, value: object) -> "ClearanceLevel | None":
        """ADR-0024 fallback: a level this reader does not know is read as ``ask``, so the pair
        counts as undecided and PPMA holds its commands rather than guessing a permission.

        Only a well-formed value (lowercase letters and ``_``) falls back, and it is logged; a
        wrong-case, empty or non-string value still fails validation, as for ``ToolEffect``.
        """
        if not isinstance(value, str) or _LEVEL_VALUE.fullmatch(value) is None:
            return None
        logger.warning("unknown clearance level %r read as 'ask'", value)
        return cls.ASK


class ClearanceRequest(ContractModel):
    """Body of ``PUT /v0/spaces/{space}/flow/clearances/{label}/{target}``."""

    level: ClearanceLevel = Field(
        description="``full`` lets the label reach the target, ``deny`` never, ``limited`` only "
        "with the values removed (times and generic titles stay), ``ask`` resets the pair to "
        "undecided (commands carrying it are held and listed as pending)."
    )


class Clearance(ContractModel):
    """One pinned clearance of a space: may ``label`` reach ``target``?"""

    label: Sensitivity
    target: AppId
    level: ClearanceLevel
    set_at: UtcDatetime


class LabelRequest(ContractModel):
    """Body of ``PUT /v0/spaces/{space}/flow/labels/{type}``."""

    sensitivity: Sensitivity = Field(
        description="The label this event type carries in this space; wins over the manifest."
    )


class LabelSetting(ContractModel):
    """The owner's label for one event type in a space."""

    type: MessageType
    sensitivity: Sensitivity
    set_at: UtcDatetime


class PendingFlow(ContractModel):
    """A ``(label, target)`` pair PPMA held commands for because the owner has not decided.

    The ask-once question ("Allow health details in Calendar?") is answered by setting the pair's
    clearance to ``full`` or ``deny``, which removes it from this list.
    """

    label: Sensitivity
    target: AppId
    first_held_at: UtcDatetime
    last_held_at: UtcDatetime
    held: int = Field(ge=1, description="How many commands were held for this pair.")
    example: MessageType = Field(description="The type of the latest command held for it.")


class FlowPolicy(ContractModel):
    """``GET /v0/spaces/{space}/flow``: the space's clearances, labels and pending flows."""

    space: str
    clearances: list[Clearance] = Field(default_factory=list)
    labels: list[LabelSetting] = Field(default_factory=list)
    pending: list[PendingFlow] = Field(default_factory=list)
