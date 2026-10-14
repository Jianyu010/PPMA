"""Generic task framings for the LLM adapter; no domain or app-specific rules (shared facts §3).

Each string names what the task is and the real keys of the JSON context the pipeline compiles
(``trigger``/``event``, ``memory`` items, ``hubs``/surface, ``manifests``/tools, the suite
``guide``, ``clock``, ``diff``, ``candidate``). The suite guide is the playbook; only tools
present in the manifests may be proposed; times are timezone-aware ISO 8601. Any health or
cross-app procedure belongs in the suite guide, never here.
"""

from __future__ import annotations

_SHARED = (
    "The suite guide in the context (`guide`) is the playbook: follow its procedures and "
    "defaults. Propose an effect only if its tool is declared in the app `manifests`, or its "
    "type is listed in `standard_commands` and is targeted at the app the suite guide names for "
    "it. Every timestamp is timezone-aware ISO 8601. Answer only in the requested format, with "
    "no extra prose."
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
        "You turn a prose action review into a typed action plan for one project. The JSON input "
        "holds the review's prose in `review` and the commands you may propose in "
        "`allowed_commands` (each a `target` and a `type`). Return JSON with `commands` (each "
        "`target`, `type`, `args`, `rationale`, and optionally `expires_at`, `hub_id`, "
        "`effect_key`), an optional `dispatch`, optional `timers`, and a `rationale`. Every "
        "command's `target` and `type` must be one of `allowed_commands`; for a standard command "
        "the target is the app the suite guide names for it. A dispatch that proposes effects "
        "must carry an `authorized_scope` (see the action-plan schema's field description)."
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
        '`{"commands": [{"type": ..., "target": ..., "args": {...}}]}`. Report `outcome: '
        "completed` when you proposed what the goal asks; `stopped` or `failed` only when you "
        "could not. Each proposed command's `target` is the app that declares its tool. Propose "
        "only effects whose tool appears in `tool_scope`."
    ),
}

_DEFAULT_FRAME = "You are PPMA's model adapter. Use the JSON context to answer the current task."

TASK_FRAMING: dict[str, str] = {task: f"{frame} {_SHARED}" for task, frame in _TASK_FRAMES.items()}

DEFAULT_FRAMING = f"{_DEFAULT_FRAME} {_SHARED}"


def framing_for(task: str) -> str:
    """Return the framing string for ``task``, or the generic default when it is unknown."""
    return TASK_FRAMING.get(task, DEFAULT_FRAMING)
