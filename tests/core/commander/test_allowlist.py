"""``core.commander.allowlist``: what an early wake may issue (#405 §4).

An early wake decides on a gate verdict, before the event's content is read: it may reach the
user and nothing else. The policy is read against the *trusted* manifests, never against what a
model said about itself, and the same policy renders the ``TOOLS`` block — so the ask is never
offered a command the Core would withhold.
"""

import json

from ppma.core.commander import allowlist
from ppma.core.commander.tools import render_tools
from ppma.core.decisions import CommandDraft
from ppma_contracts.manifest import AppManifest, ToolDecl, ToolEffect
from ppma_contracts.standard import RESOURCES_READ, UI_ASK, UI_DELIVER_BRIEF, UI_NOTIFY

NOTES = "notes"


def _tool(name: str, effect: ToolEffect, *, reversible: bool = True) -> ToolDecl:
    return ToolDecl(
        name=name,
        description=f"{name} on notes.",
        input_schema={"type": "object", "properties": {}},
        effect=effect,
        reversible=reversible,
    )


def _manifest() -> AppManifest:
    return AppManifest(
        app=NOTES,
        version="1.0.0",
        display_name="Notes",
        tools=(
            _tool("notes.search", ToolEffect.NONE),
            _tool("notes.archive", ToolEffect.UPDATE, reversible=False),
            _tool("notes.write", ToolEffect.CREATE),
        ),
    )


def _bare() -> AppManifest:
    return AppManifest(app="diet", version="1.0.0", display_name="Diet")


def _draft(type_: str, target: str = NOTES) -> CommandDraft:
    return CommandDraft(
        target=target,
        type=type_,
        args={"title": "t", "body": "b"},
        confidence=0.9,
        calibrated=False,
        rationale="r",
    )


def test_the_user_facing_standards_and_a_query_are_all_an_early_wake_may_issue() -> None:
    manifests = {NOTES: _manifest()}
    for type_ in (UI_NOTIFY, UI_ASK, RESOURCES_READ, "notes.search"):
        assert allowlist.fast_withheld(NOTES, type_, manifests) is None, type_


def test_a_brief_waits_for_the_wake_that_read_the_event() -> None:
    reason = allowlist.fast_withheld(NOTES, UI_DELIVER_BRIEF, {NOTES: _manifest()})
    assert reason is not None
    assert UI_DELIVER_BRIEF in reason
    assert "waits for the wake after the ingestion" in reason


def test_a_mutation_is_withheld_and_its_declared_effect_is_named() -> None:
    reason = allowlist.fast_withheld(NOTES, "notes.archive", {NOTES: _manifest()})
    assert reason is not None
    assert "declared effect: update" in reason
    assert "leaves effects to the wake after the ingestion" in reason


def test_an_unknown_command_or_an_unregistered_app_is_withheld() -> None:
    manifests = {NOTES: _manifest()}
    assert "notes.delete" in (allowlist.fast_withheld(NOTES, "notes.delete", manifests) or "")
    assert "diet.log" in (allowlist.fast_withheld("diet", "diet.log", manifests) or "")


def test_withheld_splits_the_drafts_and_names_every_drop_in_order() -> None:
    kept, reasons = allowlist.withheld(
        [_draft(UI_NOTIFY), _draft("notes.archive"), _draft("notes.write")],
        {NOTES: _manifest()},
    )
    assert [draft.type for draft in kept] == [UI_NOTIFY]
    assert len(reasons) == 2
    assert "notes.archive" in reasons[0]
    assert "notes.write" in reasons[1]


def test_the_fast_tools_block_offers_only_what_the_allowlist_would_keep() -> None:
    manifests = {NOTES: _manifest(), "diet": _bare()}
    block = json.loads(render_tools(manifests, {}, space=None, fast=True))
    apps = {app["app"]: app for app in block["apps"]}
    # ``diet`` declares no ``effect: none`` tool but the standard commands still reach it, so it
    # stays listed with an empty ``tools``: dropping it would be a strict subset of what the
    # allowlist keeps (#405 F3) and hid the app the event might have come in.
    assert [app["app"] for app in block["apps"]] == ["diet", NOTES]
    assert apps["diet"]["tools"] == []
    assert [tool["name"] for tool in apps[NOTES]["tools"]] == ["notes.search"]
    assert [item["name"] for item in block["standard_commands"]] == [UI_NOTIFY, UI_ASK]
    assert allowlist.FAST_NOTE in block["note"]


def test_the_fast_tools_block_matches_what_the_allowlist_would_keep_for_a_bare_app() -> None:
    """#405 F3: every app the block lists must be able to take what ``fast_withheld`` accepts,
    and the app the event came in — with no ``effect: none`` tool at all — must be listed."""
    manifests = {NOTES: _manifest(), "diet": _bare()}
    block = json.loads(render_tools(manifests, {}, space=None, fast=True))
    listed = [app["app"] for app in block["apps"]]
    assert "diet" in listed
    for app in listed:
        assert allowlist.fast_withheld(app, UI_NOTIFY, manifests) is None or app == NOTES
    for type_ in (UI_NOTIFY, UI_ASK, RESOURCES_READ):
        assert allowlist.fast_withheld("diet", type_, manifests) is None, type_


def test_the_fast_tools_block_drops_an_app_no_user_sees() -> None:
    """A no-user app takes no command at all, so the Core withholds anything aimed at it: TOOLS
    never names it to the model (#508)."""
    files = AppManifest(app="files", version="1", display_name="Files you import")
    block = json.loads(
        render_tools({NOTES: _manifest(), "files": files}, {}, space=None, fast=True)
    )
    assert "files" not in [app["app"] for app in block["apps"]]


def test_the_normal_tools_block_is_unchanged() -> None:
    manifests = {NOTES: _manifest(), "diet": _bare()}
    block = json.loads(render_tools(manifests, {}, space=None))
    assert [app["app"] for app in block["apps"]] == ["diet", NOTES]
    assert [tool["name"] for tool in block["apps"][1]["tools"]] == [
        "notes.search",
        "notes.archive",
        "notes.write",
    ]
    assert [item["name"] for item in block["standard_commands"]] == [
        UI_NOTIFY,
        UI_ASK,
        UI_DELIVER_BRIEF,
    ]
    assert allowlist.FAST_NOTE not in block["note"]
