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
    "defaults. Propose an effect only if its tool is declared in the app `manifests` or the "
    "provided `standard_commands` catalog. Standard commands may target a registered app and "
    "do not need to be redeclared as app tools. Every "
    "timestamp is timezone-aware ISO 8601. Answer only in the requested format, with no extra "
    "prose. For JSON, use compact JSON without indentation. Omit optional fields equal to "
    "their schema defaults (including empty arrays and nulls), but retain required fields and "
    "operation discriminators. Keep rationales to one short sentence; do not repeat the input. "
    "Keep claim.text a brief label; structured claim.data carries the detailed values."
)

_TASK_FRAMES: dict[str, str] = {
    "memory.interpret": (
        "You maintain PPMA's memory for one project. The JSON context holds the new fact in "
        "`event`/`trigger`, the committed memory items in `memory`, the surface hubs in `hubs`, "
        "the app manifests in `manifests`, the suite guide in `guide`, and the current time in "
        "`clock`. Propose only the memory operations the event supports. When the context holds "
        "`events` (a batch), answer `plans` with exactly one entry per event in `events`, each "
        "carrying that event's `event_id` and the operations for that event only; an event that "
        "changes nothing still gets an entry with no operations. When provenance, source, and "
        "observed_at are absent from the schema, the Core supplies them from the actual event; "
        "do not generate them. For episode claim.data, source and occurrence_id may also be "
        "omitted: the Core supplies their actual event identity. If the response event_id schema "
        "is integer, use the event's index (not its long id). Preserve semantic claim data, "
        "categories and nondefault flags. "
        "A command.outcome is new evidence, especially a read-only query result needed for "
        "unfinished work. Preserve its actual result as an episode with claim.data containing "
        "type, payload and causation_id. Set always_surface=true for results requiring follow-up "
        "under the guide, so action can continue. A query result is not a no-op just because it "
        "does not change a profile or goal. Do not surface routine acknowledgements of finished "
        "notifications or completed side effects without a guide reason."
    ),
    "surface.action": (
        "You review a committed surface change for one project. The JSON context holds the "
        "committed memory items in `memory`, the surface hubs in `hubs`, the app manifests in "
        "`manifests`, the reviewed change in `diff`, the suite guide in `guide`, and the current "
        "time in `clock`. Describe the actions PPMA should take next; effects are proposed in a "
        "later step. Keep the review brief. Include the exact tool argument names and values "
        "from its input_schema, with memory source ids and the originating hub_id. Do not invent "
        "shorthand argument names. Continue unfinished guide procedures using received query "
        "results; do not repeat queries already answered in the current context. Stop only when "
        "the required effects and user-facing response are complete, or explain missing inputs."
    ),
    "surface.action_plan": (
        "You turn a prose action review into a typed action plan for one project. Return JSON "
        "with `commands` (each `target`, `type`, `args`, `rationale`, and optionally "
        "`expires_at`, `hub_id`, `effect_key`), an optional `dispatch`, optional `timers`, and a "
        "`rationale`. Input may wrap the review as `review` alongside `manifests` and `clock`. "
        "Only propose app tools or provided standard commands. Each args object must match its "
        "input_schema: "
        "include all required fields, use exact property names and types, and respect "
        "additionalProperties. Resolve times against clock; never guess aliases for arguments."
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

DEFAULT_FRAMING = f"{_DEFAULT_FRAME} {_SHARED}"


def framing_for(task: str) -> str:
    """Return the framing string for ``task``, or the generic default when it is unknown."""
    return TASK_FRAMING.get(task, DEFAULT_FRAMING)
