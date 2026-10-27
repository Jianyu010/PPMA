"""Core-owned verb contracts in the existing JSON ask shape (#1672)."""

from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel

from ppma.core.surface.entry import Tier
from ppma.core.surface.verb_types import Verb


def schema(
    model: type[BaseModel], verbs: Iterable[Verb], *, records: int | None = None
) -> dict[str, Any]:
    """Constrain known verb bindings before an engine's proposal leaves HyperAgent.

    No entry IDs or private surface content enter the schema: clearance reductions can keep the
    same shape. This expresses binding structure, not a factual oracle or commit authority.
    """
    kinds: dict[str, dict[str, Any]] = {
        "entry_id": {"type": "string"},
        "record": {"type": "integer", "minimum": 0},
        "string": {"type": "string"},
        "number": {"type": "number"},
        "object": {"type": "object"},
        "time": {"type": ["string", "null"]},
        "tier": {"enum": [tier.value for tier in Tier]},
        "links": {"type": "array", "items": {"type": "object"}},
        "category": {"type": "string"},
    }
    if records is not None:
        kinds["record"]["maximum"] = records - 1
    choices: list[dict[str, Any]] = []
    for verb in verbs:
        choices.append(
            {
                "type": "object",
                "required": ["verb", "args"],
                "properties": {
                    "verb": {"const": verb.name},
                    "args": {
                        "type": "object",
                        "properties": {arg.name: dict(kinds[arg.type]) for arg in verb.args},
                        "required": [arg.name for arg in verb.args if arg.required],
                        # Core ignores non-argument metadata (including claimed authority).
                        # Preserve that tolerant path; the event alone determines provenance.
                        "additionalProperties": True,
                    },
                    "reason": {"type": "string"},
                },
            }
        )
    # Unknown applications still reach Core's existing isolated drop/report path. They never
    # gain authority, and must not discard the valid applications beside them (#1672).
    choices.append(
        {
            "type": "object",
            "required": ["verb"],
            "properties": {
                "verb": {
                    "type": "string",
                    "not": {"enum": [v["properties"]["verb"]["const"] for v in choices]},
                },
                "args": {"type": "object"},
                "reason": {"type": "string"},
            },
        }
    )
    result = model.model_json_schema()
    result["properties"]["apply"] = {
        "type": "array",
        "items": {"oneOf": choices} if choices else False,
    }
    return result
