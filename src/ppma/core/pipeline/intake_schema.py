"""Bind batch proposal metadata from admitted events rather than generating it (#263).

The model still proposes all semantic operations. Only fields that admission unconditionally
replaces are removed from its schema, then supplied from the actual per-event message before
normal typed validation. The memory kernel and its required provenance remain unchanged.
"""

import copy
from collections.abc import Sequence
from typing import Any

from pydantic import GetJsonSchemaHandler, model_validator
from pydantic_core import CoreSchema

from ppma.core.pipeline.plans import BatchIntakePlan
from ppma_contracts.envelope import Message


def batch_schema(messages: Sequence[Message]) -> type[BatchIntakePlan]:
    """Return a call-local schema bound to this batch, with no mutable global bindings."""
    known = {message.id: message for message in messages}

    class BoundBatch(BatchIntakePlan):
        @classmethod
        def __get_pydantic_json_schema__(
            cls, core_schema: CoreSchema, handler: GetJsonSchemaHandler
        ) -> dict[str, Any]:
            schema = handler(core_schema)
            visited: set[str] = set()

            def visit(node: Any) -> None:
                if isinstance(node, list):
                    for value in node:
                        visit(value)
                elif isinstance(node, dict):
                    ref = node.get("$ref")
                    if isinstance(ref, str):
                        if ref in visited:
                            return
                        visited.add(ref)
                        visit(handler.resolve_ref_schema(node))
                    props = node.get("properties", {})
                    if "event_id" in props and "operations" in props:
                        props["event_id"] = {
                            "type": "integer",
                            "minimum": 0,
                            "maximum": len(messages) - 1,
                            "description": "The index of this event in the input events array.",
                        }
                    omitted: tuple[str, ...] = ()
                    if "op" in props and "provenance" in props:
                        omitted = ("provenance",)
                    elif all(
                        key in props for key in ("category", "claim", "observed_at", "source")
                    ):
                        omitted = ("observed_at", "source")
                    for key in omitted:
                        props.pop(key, None)
                    if omitted:
                        node["required"] = [
                            key for key in node.get("required", []) if key not in omitted
                        ]
                    for value in list(node.values()):
                        visit(value)

            visit(schema)
            return schema

        @model_validator(mode="before")
        @classmethod
        def bind_events(cls, value: Any) -> Any:
            if not isinstance(value, dict):
                return value
            result = copy.deepcopy(value)
            plans = result.get("plans")
            if not isinstance(plans, list):
                return result
            for plan in plans:
                if not isinstance(plan, dict):
                    continue
                event_id = plan.get("event_id")
                if type(event_id) is int and 0 <= event_id < len(messages):
                    event_id = messages[event_id].id
                    plan["event_id"] = event_id
                message = known.get(event_id) if isinstance(event_id, str) else None
                if message is None or not isinstance(plan.get("operations", []), list):
                    continue
                for operation in plan.get("operations", []):
                    if not isinstance(operation, dict):
                        continue
                    operation["provenance"] = {"at": message.occurred_at.isoformat()}
                    observation = operation.get("observation")
                    if isinstance(observation, dict):
                        observation["source"] = {"app": message.source.app, "event_id": message.id}
                        observation["observed_at"] = message.occurred_at.isoformat()
                        if observation.get("category") == "episode":
                            claim = observation.get("claim")
                            if isinstance(claim, dict):
                                data = claim.setdefault("data", {})
                                if isinstance(data, dict):
                                    # Same defaults as admission's _with_event_identity.
                                    data.setdefault("source", message.source.app)
                                    data.setdefault("occurrence_id", message.id)
            return result

    return BoundBatch
