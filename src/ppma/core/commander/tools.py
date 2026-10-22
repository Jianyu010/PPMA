"""Tools: the ``TOOLS`` block the Commander reads and the per-command check (plan §8).

The block is built from the registered manifests (``apps/<app>/manifest`` in
``records.SYSTEM_SPACE``): per app its tools with their argument schemas plus the app's usage
instructions (a plug-in), and the standard ``ui.*`` commands every app accepts. The check is
**per command, never a whole-decision gate** (spec §8.3): an unknown ``(target, type)`` or a
standard command whose arguments its payload model rejects is an unmet capability; a manifest
tool passes as declared (arg shape is the app's concern). Any command to an app no user sees
(``records.NO_USER_APPS``: the importer, which reads no ``/stream``) is unmet too, and TOOLS
marks that app (#508). An app whose manifest lists ``ui_commands`` takes only those
``ui.*``; TOOLS shows the list and any other ``ui.*`` to it is unmet, pointing to ``inbox``
(#738) — but only where the inbox reads, the TOOLS note included. The PPMA inbox itself
answers only in the space it follows (v0: ``records.OWNER_SPACE``): anywhere else it is left
out of TOOLS and a command to it is unmet, the type and payload reasons first with the space
note appended (#646).

Fast mode offers only the early-wake allowlist (#405).

"""

import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import ValidationError

from ppma.core import records
from ppma.core.commander.allowlist import FAST_EXCLUDED_STANDARD, FAST_NOTE, fast_allowed_tool
from ppma.storage.ports.read import StateReader
from ppma_contracts.base import RESERVED_NAMESPACES
from ppma_contracts.envelope import Kind
from ppma_contracts.manifest import AppManifest, ToolEffect, ToolHolding
from ppma_contracts.standard import (
    RESOURCES_READ,
    STANDARD_TYPES,
    UI_ASK,
    UI_DELIVER_BRIEF,
    UI_NOTIFY,
    Direction,
)

logger = logging.getLogger(__name__)


MANIFESTS_PREFIX = "apps/"
"""Prefix, in ``SYSTEM_SPACE``, of the manifest records (``apps/<app>/manifest``)."""

STANDARD_COMMANDS: Mapping[str, str] = {
    UI_NOTIFY: "Show the user a notification: a title, a body and a severity.",
    UI_ASK: "Ask the user a question (free text or options); the answer comes back as the "
    "command's outcome and wakes you.",
    UI_DELIVER_BRIEF: "Deliver a longer brief to the user (markdown, optional resources).",
}
"""The standard commands shown for every app, with one line each."""


def _inbox_unmet(space: str | None) -> str | None:
    """Why the PPMA inbox cannot take a command in ``space``, or ``None`` when it can (#646).

    The inbox follows one stream, the owner's (``records.OWNER_SPACE``); anywhere else it reads
    no ``/stream``, so a ``ui.*`` to it would never be shown or answered and would wait for its
    expiry. The space's ``streams/inbox`` record is not the signal: the liveness observer
    writes it only after its first poll, so a freshly started owner's space would read as
    unfollowed too. ``OWNER_SPACE`` is the documented constant for exactly this knowledge.
    """
    if space is None or space == records.OWNER_SPACE:
        return None
    return (
        f"the PPMA inbox reads only space `{records.OWNER_SPACE}`, not `{space}`; "
        "tell or ask the user through an app the user uses here"
    )


def _inbox_elsewhere(space: str | None) -> str | None:
    """The clause ``check_command`` appends to another unmet reason when the target is the
    inbox in a space it does not read (#646): the other reason names what to fix first, this
    says the inbox is the wrong place here too."""
    if space is None or space == records.OWNER_SPACE:
        return None
    return f"the PPMA inbox also reads only space `{records.OWNER_SPACE}`, not `{space}`"


def _with_space_note(reason: str, elsewhere: str | None) -> str:
    """``reason``, with the inbox's space clause appended when there is one (#646)."""
    return f"{reason}; {elsewhere}" if elsewhere is not None else reason


async def load_manifests(state: StateReader) -> dict[str, AppManifest]:
    """Every registered manifest, by app id; a record that does not parse is skipped."""
    found: dict[str, AppManifest] = {}
    for record in await state.list(records.SYSTEM_SPACE, prefix=MANIFESTS_PREFIX):
        if not record.key.endswith("/manifest"):
            continue
        try:
            manifest = AppManifest.model_validate(dict(record.value))
        except ValidationError as exc:
            logger.warning("Manifest %r does not parse; skipped: %s", record.key, exc)
            continue
        found[manifest.app] = manifest
    return found


def _inbox_not_yet_seen(app: str, streams: Mapping[str, str], space: str | None) -> bool:
    """The inbox in a space it follows, before liveness wrote its first stream record: it runs
    inside PPMA, so a missing record means the first poll has not run yet, not that it is gone.
    An explicit ``disconnected`` record still marks it (#646 review F4)."""
    return app == records.INBOX_APP and _inbox_unmet(space) is None and app not in streams


def render_tools(
    manifests: Mapping[str, AppManifest],
    usage: Mapping[str, str],
    streams: Mapping[str, str] | None = None,
    *,
    space: str | None,
    fast: bool = False,
) -> str:
    """The ``TOOLS`` block: JSON text, apps by id with their tools and usage, then the standard
    commands every app accepts. With ``streams`` (the space's stream records), an app with a
    user that does not hold its stream now, or never did, is marked ``connected: false``: a
    ``ui.*`` to it would wait for its expiry (#609). ``space`` is the space the block is
    rendered for (``None`` only where no space applies, a pure unit test): an inbox that
    follows no stream there is left out entirely — it could take no command of this space —
    and the note never points at it (#646)."""

    apps: list[dict[str, Any]] = []
    for app in sorted(manifests):
        manifest = manifests[app]
        if app == records.INBOX_APP and _inbox_unmet(space) is not None:
            # it follows no stream in this space; a `ui.*` to it would wait unseen (#646)
            continue
        tools = [tool for tool in manifest.tools if not fast or fast_allowed_tool(tool)]
        if fast and app in records.NO_USER_APPS:
            # An app no user sees takes no command at all (``check_command`` rejects every one),
            # so the Core would withhold anything the model named against it: never a target.
            continue
        # Every other app stays listed even with an empty ``tools``: the standard commands
        # (``ui.notify``/``ui.ask``/``resources.read``) reach *any* target, so dropping such an
        # app would leave the model unable to tell or ask the very app the event came in — a
        # strict subset of what ``allowlist.fast_withheld`` accepts (#405 F3).
        apps.append(
            {
                "app": app,
                "display_name": manifest.display_name,
                "usage": usage.get(app, ""),
                **({"no_user": True} if app in records.NO_USER_APPS else {}),
                **(
                    {"connected": False}
                    if streams is not None
                    and app not in records.NO_USER_APPS
                    and streams.get(app) != "ok"
                    and not _inbox_not_yet_seen(app, streams, space)
                    else {}
                ),
                **(
                    {"ui_commands": list(manifest.ui_commands)}
                    if manifest.ui_commands is not None
                    else {}
                ),
                "tools": [
                    {
                        "name": tool.name,
                        "description": tool.description,
                        "args": tool.input_schema,
                        "effect": tool.effect.value,
                        "requires_confirmation": tool.requires_confirmation,
                    }
                    for tool in tools
                ],
            }
        )
    standard = [
        {
            "name": name,
            "description": description,
            "args": STANDARD_TYPES[name].payload_model.model_json_schema(),
        }
        for name, description in STANDARD_COMMANDS.items()
        if not fast or name not in FAST_EXCLUDED_STANDARD
    ]
    # where a `ui.*` an app that lists `ui_commands` does not take goes: the inbox only in a
    # space it reads — elsewhere it is not even listed, so the note must not name it (#646)
    ui_where = (
        "send any other `ui.*` to `inbox`"
        if _inbox_unmet(space) is None
        else "send any other `ui.*` to an app whose TOOLS entry takes it"
    )
    block = {
        "apps": apps,
        "standard_commands": standard,
        "note": (
            "Every app listed accepts the standard commands, except an app marked `no_user` "
            "(no user sees it; it takes no commands at all) and an app that lists "
            f"`ui_commands` (it takes only those; {ui_where}); an app "
            "marked `connected: false` "
            "is not reading its commands now, so a `ui.*` to it waits unseen; `target` is always "
            "the app id, never a command name, and `type` the tool or standard command name."
        ),
    }
    if fast:
        block["note"] = f"{block['note']} {FAST_NOTE}"
    return json.dumps(block, ensure_ascii=False, sort_keys=True)


def qualified_type(target: str, type_: str, manifests: Mapping[str, AppManifest]) -> str:
    """``type_`` with its app's namespace when the model left it off, else ``type_`` unchanged.

    Every app tool is named ``<app>.<name>``, so a bare ``suggest_meal`` to ``diet`` can only mean
    ``diet.suggest_meal`` when diet declares it. The live model wrote it that way in three of five
    answers to a request, and the request then went unanswered (#1008).
    """
    manifest = manifests.get(target)
    if manifest is None or "." in type_ or manifest.tool(f"{target}.{type_}") is None:
        return type_
    return f"{target}.{type_}"


def check_command(
    target: str,
    type_: str,
    args: Mapping[str, Any],
    manifests: Mapping[str, AppManifest],
    *,
    space: str | None,
) -> str | None:
    """Why ``target`` cannot execute ``type_`` with ``args``, or ``None`` when it can.

    No manifest for the app, a type that is neither one of its declared tools nor a standard
    command, or a standard command whose args fail its payload model: an unmet capability. A
    command to the PPMA inbox outside the space it follows is unmet too (#646), *after* those
    checks: their reasons name what to fix and carry the space note appended, and a command
    valid otherwise is unmet with the space reason alone. ``space`` is where the command would
    run; ``None`` only where no space applies (a pure unit test).
    """
    manifest = manifests.get(target)
    if manifest is None:
        if target in STANDARD_TYPES or target.partition(".")[0] in RESERVED_NAMESPACES:
            # #428: a message type went into `target`; say so, so the next wake can fix it
            what = "a command (`type`)" if _is_command(target) else "a reserved message type"
            return (
                f"no app '{target}' is registered: `target` is an app id from TOOLS, "
                f"and '{target}' is {what}"
            )
        return f"no app '{target}' is registered"
    if target in records.NO_USER_APPS:
        # it reads no /stream: a command to it is never delivered, only expires (#508)
        return (
            f"app '{target}' has no user in front of it (it imports files) and takes no "
            "commands; send `ui.*` to an app the user uses"
        )
    # The inbox follows no stream in this space (#646): the standard-type, `takes_ui` and
    # payload reasons come first, with the space clause appended; only a command valid
    # otherwise is unmet with the space reason alone.
    unfollowed = _inbox_unmet(space) if target == records.INBOX_APP else None
    elsewhere = None if unfollowed is None else _inbox_elsewhere(space)
    standard = STANDARD_TYPES.get(type_)
    if (
        standard is not None
        and standard.kind is Kind.COMMAND
        and standard.direction is Direction.PPMA_TO_APP
    ):
        if type_.startswith("ui.") and not manifest.takes_ui(type_):
            # it would reject it and the user would never see it (#738)
            inbox = manifests.get(records.INBOX_APP)
            where = (
                f"send '{type_}' to `inbox`, PPMA's own app"
                if target != records.INBOX_APP
                and inbox is not None
                and inbox.takes_ui(type_)
                and _inbox_unmet(space) is None
                else f"send '{type_}' to an app whose TOOLS entry takes it"
            )
            return _with_space_note(
                f"app '{target}' does not take '{type_}' (its `ui_commands` list what it "
                f"shows); {where}",
                elsewhere,
            )
        try:
            standard.payload_model.model_validate(dict(args))
        except ValidationError as exc:
            return _with_space_note(f"invalid args for {type_}: {_first_error(exc)}", elsewhere)
        return unfollowed
    if type_.partition(".")[0] in RESERVED_NAMESPACES:
        return _with_space_note(f"'{type_}' is not a standard command", elsewhere)
    if manifest.tool(type_) is None:
        return _with_space_note(f"app '{target}' does not declare tool '{type_}'", elsewhere)
    return unfollowed


def user_target(target: str, type_: str, manifests: Mapping[str, AppManifest], space: str) -> str:
    """Where a command for the user goes in ``space`` (#738): in the owner's space a ``ui.ask``
    goes to ``inbox``, where the feed takes its one answer, and so does any ``ui.*`` its target
    does not take; anything else keeps its target. Only for a registered target, and only when
    ``inbox`` is there and takes it."""
    inbox = manifests.get(records.INBOX_APP)
    if (
        not type_.startswith("ui.")
        or target == records.INBOX_APP
        or space != records.OWNER_SPACE
        or inbox is None
        or not inbox.takes_ui(type_)
    ):
        return target
    named = manifests.get(target)
    if named is None:
        return target  # not an app: check_command says so, so the next wake can fix it (#428)
    if type_ == UI_ASK or not named.takes_ui(type_):
        return records.INBOX_APP
    return target


def _is_command(type_: str) -> bool:
    standard = STANDARD_TYPES.get(type_)
    return standard is not None and standard.kind is Kind.COMMAND


def _first_error(exc: ValidationError) -> str:
    errors: Sequence[Mapping[str, Any]] = exc.errors()
    if not errors:
        return str(exc)
    first = errors[0]
    location = ".".join(str(part) for part in first.get("loc", ()))
    message = str(first.get("msg", ""))
    return f"{location}: {message}" if location else message


def awaits_answer(target: str, type_: str, manifests: Mapping[str, AppManifest]) -> bool:
    """True for a command issued for its answer: ``ui.ask``, ``resources.read`` or a tool
    declared ``effect: none``."""
    if type_ in (UI_ASK, RESOURCES_READ):
        return True
    manifest = manifests.get(target)
    if manifest is None:
        return False
    return any(tool.name == type_ and tool.effect is ToolEffect.NONE for tool in manifest.tools)


def changes_item(target: str, type_: str, manifests: Mapping[str, AppManifest]) -> bool:
    """True for a manifest tool that updates or deletes an existing item (#1092)."""
    manifest = manifests.get(target)
    tool = manifest.tool(type_) if manifest is not None else None
    return tool is not None and tool.effect in (ToolEffect.UPDATE, ToolEffect.DELETE)


def holding_tool(
    target: str, type_: str, manifests: Mapping[str, AppManifest]
) -> ToolHolding | None:
    """``claim`` or ``release`` for a tool tagged ``holding`` (ADR-0039 point 6), else ``None``."""
    manifest = manifests.get(target)
    tool = manifest.tool(type_) if manifest is not None else None
    return tool.holding if tool is not None else None


def is_query(target: str, type_: str, manifests: Mapping[str, AppManifest]) -> bool:
    """True for a tool declared ``effect: none`` or ``resources.read``: reading, never acting."""
    return type_ != UI_ASK and awaits_answer(target, type_, manifests)


def holding_tool_of(manifest: AppManifest | None, holding: ToolHolding) -> str | None:
    """The name of the app's first tool tagged ``holding``, if it declares one."""
    if manifest is None:
        return None
    return next((tool.name for tool in manifest.tools if tool.holding is holding), None)
