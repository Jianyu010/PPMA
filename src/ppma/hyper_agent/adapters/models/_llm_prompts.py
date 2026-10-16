"""Generic task framings for the LLM adapter; no domain or app-specific rules (shared facts §3).

Each string names what the task is and the real keys of the JSON context the pipeline compiles
(``trigger``/``event``, ``memory`` items, ``hubs``/surface, ``manifests``/tools, the suite
``guide``, ``clock``, ``diff``, ``candidate``). App-defined tools require manifests; standard
commands use the published contract's schemas. Times are timezone-aware ISO 8601. Any health or
cross-app procedure belongs in the suite guide, never here.
"""

from __future__ import annotations

import json

from ppma_contracts.envelope import Kind
from ppma_contracts.standard import STANDARD_TYPES

_SHARED = (
    "The suite guide in the context (`guide`) is the playbook: follow its procedures and "
    "defaults. App-defined effects require a tool declared in the target app `manifests`; "
    "contract-standard commands are distinct and follow the supplied contract schemas. Every "
    "timestamp is timezone-aware ISO 8601. Answer only in the requested format, with no extra "
    "prose."
)

_TASK_FRAMES: dict[str, str] = {
    "memory.interpret": (
        "You maintain PPMA's memory for one project. The JSON context holds the new fact in "
        "`event`/`trigger`, the committed memory items in `memory`, the surface hubs in `hubs`, "
        "the app manifests in `manifests`, the suite guide in `guide`, and the current time in "
        "`clock`. Propose only the memory operations the event supports. When the context holds "
        "`events` (a batch), answer `plans` with exactly one entry per event in `events`, each "
        "carrying that event's `event_id` and the operations for that event only; an event that "
        "changes nothing still gets an entry with no operations."
    ),
    "surface.action": (
        "You review a committed surface change for one project. The JSON context holds the "
        "committed memory items in `memory`, the surface hubs in `hubs`, the app manifests in "
        "`manifests`, the reviewed change in `diff`, the suite guide in `guide`, and the current "
        "time in `clock`. Describe the actions PPMA should take next; effects are proposed in a "
        "later step."
    ),
    "surface.action_plan": (
        "You turn a prose action review into a typed action plan for one project. Return JSON "
        "with `commands` (each `target`, `type`, `args`, `rationale`, and optionally "
        "`expires_at`, `hub_id`, `effect_key`), an optional `dispatch`, optional `timers`, and a "
        "`rationale`. Use declared app tools or contract-standard commands with valid arguments."
    ),
    "surface.command": (
        "You score one candidate command for one project. The JSON state holds the context and "
        "the `candidate` command; decide whether issuing it is correct as issued."
    ),
    "ack.request": (
        "You write a short acknowledgement to the user for a request PPMA has received. Reply "
        "with the user-facing text only."
    ),
    "converse.reply": (
        "You write a short reply in the user's conversation, grounded in PPMA's memory and the "
        "suite guide. Reply with the user-facing text only."
    ),
    "dispatch.run": (
        "You run one bounded dispatch. The JSON input holds the `goal`, the "
        "`completion_criteria`, the read-only `context`, the `tool_scope` you may use, and the "
        "`stop_conditions`. Return JSON with `outcome` (`completed`, `failed` or `stopped`), a "
        "`report`, `evidence`, and an optional `proposed_delta` of the form "
        '`{"commands": [{"type": ..., "target": ..., "args": {...}}]}`. Propose only effects '
        "whose tool appears in `tool_scope`."
    ),
}

_DEFAULT_FRAME = "You are PPMA's model adapter. Use the JSON context to answer the current task."

TASK_FRAMING: dict[str, str] = {task: f"{frame} {_SHARED}" for task, frame in _TASK_FRAMES.items()}

_STANDARD_SCHEMAS = json.dumps(
    {
        name: entry.payload_model.model_json_schema()
        for name, entry in STANDARD_TYPES.items()
        if entry.kind is Kind.COMMAND
    },
    sort_keys=True,
)
for _task in ("surface.action", "surface.action_plan", "surface.command"):
    TASK_FRAMING[_task] += (
        " Contract-standard commands below may target registered apps without manifest.tools "
        "entries. Their args must match the schema exactly; do not invent alternative field "
        "names. The Core still validates, authorizes, calibrates and commits every proposal. "
        "Dispatches remain bounded by their tool_scope.\n\n"
        f"Standard command argument schemas:\n{_STANDARD_SCHEMAS}"
    )

DEFAULT_FRAMING = f"{_DEFAULT_FRAME} {_SHARED}"


def framing_for(task: str) -> str:
    """Return the framing string for ``task``, or the generic default when it is unknown."""
    return TASK_FRAMING.get(task, DEFAULT_FRAMING)
