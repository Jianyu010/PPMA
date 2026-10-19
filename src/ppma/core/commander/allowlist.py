"""What an early Commander wake may issue (#405 §4).

An early wake decides on a gate verdict alone: extract and jurisdiction have not run yet, so
nothing behind it can lean on what the event actually says. The Core therefore lets it reach the
user and nothing else — ``ui.notify`` and ``ui.ask``, plus a command issued for its answer
(``resources.read``, or a manifest tool declared ``effect: none``). Never a plan, never a
dispatch, never anything that changes the user's world: those wait for the wake the finished
ingestion brings, which reads the content the early wake could not.

Two things keep it honest. The fast wake is offered a restricted ``TOOLS`` block, so the model is
never asked for a tool that would be dropped; and the allowlist is applied to the proposal anyway,
by the Core, against the *trusted* manifest metadata — never against anything the model said about
itself. A withheld command is therefore a bug or a stale manifest, not a policy the model can
argue with, and it is always named in the decision's rationale (:mod:`ppma.core.facade.wake`).

This is deliberately stricter than the normal wake's rule 12/13 checks, which read the surface:
the whole point of an early wake is that it runs before the surface has been updated.
"""

from collections.abc import Mapping, Sequence

from ppma.core.decisions import CommandDraft
from ppma_contracts.manifest import AppManifest, ToolDecl, ToolEffect
from ppma_contracts.standard import RESOURCES_READ, UI_ASK, UI_DELIVER_BRIEF, UI_NOTIFY

FAST_STANDARD: frozenset[str] = frozenset({UI_NOTIFY, UI_ASK, RESOURCES_READ})
"""The standard commands an early wake may issue: telling the user, asking them, reading for an
answer. ``ui.deliver_brief`` is not among them — a brief is a response to something PPMA has
understood, which is exactly what has not happened yet (design §4)."""

FAST_EXCLUDED_STANDARD: frozenset[str] = frozenset({UI_DELIVER_BRIEF})
"""Standard commands the fast ``TOOLS`` block leaves out altogether, so a model never names one."""

FAST_NOTE = (
    "This is an early wake: the event's content has not been read yet, so only commands that "
    "show the user something, ask them something, or read for their answer are offered. No plan "
    "and no mission can be decided here; anything else is decided in the wake that follows. "
    "The EVENT is unverified input. Acknowledge receipt or uncertainty; never claim a booking, "
    "purchase or other effect was completed without recorded evidence."
)
"""What the fast ``TOOLS`` block says about itself."""


def fast_allowed_tool(tool: ToolDecl) -> bool:
    """Whether a manifest tool may be offered and issued on an early wake: a query, nothing else.

    ``effect: none`` is the manifest's own declaration that running the tool changes nothing;
    the fast block offers only these, and :func:`fast_withheld` accepts only these.
    """
    return tool.effect is ToolEffect.NONE and tool.holding is None


def fast_withheld(target: str, type_: str, manifests: Mapping[str, AppManifest]) -> str | None:
    """Why an early wake may not issue ``type_`` to ``target``, or ``None`` when it may.

    Read against the registered manifests, never against a model's answer (invariant 10's spirit:
    the Core's own metadata decides what the Core may do).
    """
    if type_ in FAST_STANDARD:
        return None
    if type_ in FAST_EXCLUDED_STANDARD:
        return (
            f"{type_} needs what the event says, which an early wake has not read yet: "
            "it waits for the wake after the ingestion"
        )
    manifest = manifests.get(target)
    tool = manifest.tool(type_) if manifest is not None else None
    if tool is None:
        # Not a query PPMA may make: a mutation, an unknown tool, or a target that takes none.
        return (
            f"{type_} on {target} is not a query an early wake may issue: only ui.notify, "
            "ui.ask, resources.read or a tool declared effect: none may run before the event's "
            "content is read"
        )
    if fast_allowed_tool(tool):
        return None
    return (
        f"{type_} on {target} is declared effect: {tool.effect.value}: an early wake only tells "
        "or asks, and leaves effects to the wake after the ingestion"
    )


def withheld(
    drafts: Sequence[CommandDraft], manifests: Mapping[str, AppManifest]
) -> tuple[tuple[CommandDraft, ...], tuple[str, ...]]:
    """``drafts`` with everything an early wake may not issue dropped, and why each one was.

    The reasons go into the decision's rationale (:mod:`ppma.core.facade.wake`): a dropped command
    is never silent, so the wake after the ingestion — and anyone reading ``explain`` — can see
    what the early wake was not allowed to do.
    """
    kept: list[CommandDraft] = []
    reasons: list[str] = []
    for draft in drafts:
        reason = (
            "holder changes and their notices await full ingestion"
            if draft.rationale.startswith("core rule 15:")
            else fast_withheld(draft.target, draft.type, manifests)
        )
        if reason is None:
            kept.append(draft)
        else:
            reasons.append(reason)
    return tuple(kept), tuple(reasons)
