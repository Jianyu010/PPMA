"""``tools``: the ``TOOLS`` block and the per-command check."""

import asyncio
import json
from typing import Any

from ppma.core.commander.tools import check_command, load_manifests, render_tools, user_target
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma_contracts.manifest import AppManifest
from tests.core.commander.helpers import (
    HEALTH,
    RECORD_ECG,
    SHELL,
    clock,
    health_manifest,
    seed_system,
    shell_manifest,
)

MANIFESTS = {HEALTH: health_manifest(), SHELL: shell_manifest()}


def test_tools_block_names_every_tool_usage_and_the_standard_commands() -> None:
    rendered = render_tools(MANIFESTS, {HEALTH: "Health logs readings; ask it for an ECG."})
    block = json.loads(rendered)
    apps = {app["app"]: app for app in block["apps"]}
    assert set(apps) == {HEALTH, SHELL}
    health = apps[HEALTH]
    assert [tool["name"] for tool in health["tools"]] == [RECORD_ECG]
    assert health["tools"][0]["args"]["properties"]["lead"] == {"type": "string"}
    assert health["tools"][0]["description"] == "Record an ECG reading now."
    assert health["usage"] == "Health logs readings; ask it for an ECG."
    assert apps[SHELL]["tools"] == []
    assert apps[SHELL]["usage"] == ""
    standard = {item["name"]: item for item in block["standard_commands"]}
    assert set(standard) == {"ui.notify", "ui.ask", "ui.deliver_brief"}
    assert "question" in standard["ui.ask"]["args"]["properties"]
    assert "severity" in standard["ui.notify"]["args"]["properties"]
    assert "body_markdown" in standard["ui.deliver_brief"]["args"]["properties"]


def test_tools_marks_apps_that_do_not_read_their_commands() -> None:
    """#609: an app with no stream record, or one not ``ok``, is ``connected: false``; without
    stream records (no space read) nothing is marked."""
    files = AppManifest(app="files", version="1", display_name="Files")
    manifests = {**MANIFESTS, "files": files}

    def flags(streams: dict[str, str] | None) -> dict[str, object]:
        block = json.loads(render_tools(manifests, {}, streams))
        return {app["app"]: app.get("connected") for app in block["apps"]}

    assert flags({HEALTH: "ok", SHELL: "disconnected"}) == {
        HEALTH: None,
        SHELL: False,
        "files": None,  # no_user says it already
    }
    assert flags({})[HEALTH] is False
    assert flags(None) == {HEALTH: None, SHELL: None, "files": None}
    assert "`connected: false`" in json.loads(render_tools(manifests, {}, {}))["note"]


def test_check_command_rules() -> None:
    assert check_command(HEALTH, RECORD_ECG, {"lead": "I"}, MANIFESTS) is None
    assert check_command(HEALTH, RECORD_ECG, {"anything": 1}, MANIFESTS) is None  # app's concern
    assert check_command(SHELL, "ui.notify", {"title": "Hi", "body": ""}, MANIFESTS) is None
    assert (
        check_command(SHELL, "ui.deliver_brief", {"title": "B", "body_markdown": "x"}, MANIFESTS)
        is None
    )
    reason = check_command(SHELL, "ui.notify", {"body": "no title"}, MANIFESTS)
    assert reason is not None
    assert reason.startswith("invalid args for ui.notify: title")
    assert check_command("diet", "ui.notify", {}, MANIFESTS) == "no app 'diet' is registered"
    assert (
        check_command(SHELL, RECORD_ECG, {}, MANIFESTS)
        == f"app '{SHELL}' does not declare tool '{RECORD_ECG}'"
    )
    assert check_command(HEALTH, "ui.fly", {}, MANIFESTS) == "'ui.fly' is not a standard command"
    # An event type in a reserved namespace is not a command either.
    assert check_command(HEALTH, "user.request", {}, MANIFESTS) is not None


def test_load_manifests_reads_the_system_space_and_skips_junk() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=clock)
        await seed_system(state, (health_manifest(), shell_manifest()))
        from ppma.core import records
        from ppma.core.decisions import Delta
        from tests.core.commander.helpers import seed

        await seed(
            state,
            records.SYSTEM_SPACE,
            [Delta(key=records.manifest_key("broken"), value={"app": "broken"})],
        )
        manifests = await load_manifests(state)
        assert set(manifests) == {HEALTH, SHELL}
        assert manifests[HEALTH].tool(RECORD_ECG) is not None

    asyncio.run(scenario())


def test_a_command_name_as_target_says_target_is_an_app() -> None:
    # #428: the model put the command in `target`; the unmet reason tells the next wake why.
    assert check_command("ui.ask", "ui.ask", {"question": "?"}, MANIFESTS) == (
        "no app 'ui.ask' is registered: `target` is an app id from TOOLS, "
        "and 'ui.ask' is a command (`type`)"
    )


def test_an_event_type_as_target_is_not_called_a_command() -> None:
    assert check_command("user.request", "ui.ask", {"question": "?"}, MANIFESTS) == (
        "no app 'user.request' is registered: `target` is an app id from TOOLS, "
        "and 'user.request' is a reserved message type"
    )


def test_an_app_no_user_sees_takes_no_command_at_all() -> None:
    """#508: the importer reads no ``/stream``; any command to it would only expire."""
    files = AppManifest(app="files", version="1", display_name="Files you import")
    manifests = {**MANIFESTS, "files": files}
    for type_, args in (
        ("ui.ask", {"question": "Which Saturday?"}),
        ("resources.read", {"uri": "files://sha256/ab"}),
    ):
        reason = check_command("files", type_, args, manifests)
        assert reason is not None
        assert "no user in front of it" in reason


def test_an_app_that_lists_its_ui_commands_takes_no_other() -> None:
    """#738: ``code`` handles only ``ui.notify``; a ``ui.ask`` to it was rejected and lost. TOOLS
    lists an app's declared ``ui_commands``, and a ``ui.*`` it does not list is unmet with a
    reason that sends it to ``inbox``. An app that lists none (older apps) takes all of them."""
    code = AppManifest(app="code", version="1", display_name="Code", ui_commands=("ui.notify",))
    manifests = {**MANIFESTS, "code": code}
    apps = {app["app"]: app for app in json.loads(render_tools(manifests, {}))["apps"]}
    assert apps["code"]["ui_commands"] == ["ui.notify"]
    assert "ui_commands" not in apps[SHELL]
    assert "`ui_commands`" in json.loads(render_tools(manifests, {}))["note"]

    assert check_command("code", "ui.notify", {"title": "Hi", "body": ""}, manifests) is None
    reason = check_command("code", "ui.ask", {"question": "Merge it?"}, manifests)
    assert reason is not None
    assert "does not take 'ui.ask'" in reason
    assert "`inbox`" not in reason  # no inbox here: never point at an app that is not there
    assert "an app whose TOOLS entry takes it" in reason
    assert check_command(SHELL, "ui.ask", {"question": "Merge it?"}, manifests) is None

    inbox = AppManifest(app="inbox", version="1", display_name="PPMA")
    with_inbox = {**manifests, "inbox": inbox}
    reason = check_command("code", "ui.ask", {"question": "Merge it?"}, with_inbox)
    assert reason is not None
    assert "send 'ui.ask' to `inbox`" in reason
    # an inbox that does not take it is never offered as the way out
    narrow = {**manifests, "inbox": inbox.model_copy(update={"ui_commands": ("ui.notify",)})}
    reason = check_command("inbox", "ui.ask", {"question": "Merge it?"}, narrow)
    assert reason is not None
    assert "`inbox`" not in reason


def test_a_command_for_the_user_in_the_owner_space_goes_where_it_can_be_shown() -> None:
    """#738: in space ``me`` a question goes to the inbox (the feed takes its one answer), and
    so does a ``ui.*`` its target does not take; elsewhere, and for effects, nothing moves."""
    code = AppManifest(app="code", version="1", display_name="Code", ui_commands=("ui.notify",))
    inbox = AppManifest(app="inbox", version="1", display_name="PPMA")
    manifests = {**MANIFESTS, "code": code, "inbox": inbox}
    assert user_target("code", "ui.ask", manifests, "me") == "inbox"
    assert user_target(SHELL, "ui.ask", manifests, "me") == "inbox"
    assert user_target("code", "ui.deliver_brief", manifests, "me") == "inbox"
    assert user_target("code", "ui.notify", manifests, "me") == "code"
    assert user_target(HEALTH, RECORD_ECG, manifests, "me") == HEALTH
    assert user_target("code", "ui.ask", manifests, "s1") == "code"
    # not an app (#428: a command name in `target`): left for check_command to report
    assert user_target("ui.ask", "ui.ask", manifests, "me") == "ui.ask"
    assert user_target("diet", "ui.ask", manifests, "me") == "diet"
    assert user_target("code", "ui.ask", MANIFESTS | {"code": code}, "me") == "code"  # no inbox
    narrow = {**manifests, "inbox": inbox.model_copy(update={"ui_commands": ("ui.notify",)})}
    assert user_target("code", "ui.ask", narrow, "me") == "code"


def test_the_inbox_answers_only_in_the_space_it_reads() -> None:
    """#646: the inbox follows one stream, the owner's; in any other space it is no tool and a
    command to it is unmet with a reason naming the space, never a command nobody follows that
    waits unseen for its expiry. A ``ui.*`` an app does not take is not pointed at it there
    either."""
    inbox = AppManifest(app="inbox", version="1", display_name="PPMA")
    manifests = {**MANIFESTS, "inbox": inbox}

    def listed(**kwargs: Any) -> set[str]:
        return {app["app"] for app in json.loads(render_tools(manifests, {}, **kwargs))["apps"]}

    assert "inbox" not in listed(space="s1")
    assert HEALTH in listed(space="s1")
    assert "inbox" in listed(space="me")
    assert "inbox" in listed()  # no space given: the app stays listed

    args = {"title": "Hi", "body": ""}
    assert check_command("inbox", "ui.notify", args, manifests) is None
    assert check_command("inbox", "ui.notify", args, manifests, space="me") is None
    assert check_command("inbox", "ui.notify", args, manifests, space="s1") == (
        "the PPMA inbox reads only space `me`, not `s1`; "
        "tell or ask the user through an app the user uses here"
    )

    code = AppManifest(app="code", version="1", display_name="Code", ui_commands=("ui.notify",))
    with_code = {**manifests, "code": code}
    reason = check_command("code", "ui.ask", {"question": "Merge it?"}, with_code, space="s1")
    assert reason is not None
    assert "`inbox`" not in reason
    assert "an app whose TOOLS entry takes it" in reason
    pointed = check_command("code", "ui.ask", {"question": "Merge it?"}, with_code, space="me")
    assert pointed is not None
    assert "send 'ui.ask' to `inbox`" in pointed
