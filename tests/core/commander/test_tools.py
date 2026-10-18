"""``tools``: the ``TOOLS`` block and the per-command check."""

import asyncio
import json

from ppma.core.commander.tools import check_command, load_manifests, render_tools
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
    assert "`inbox`" in reason
    assert check_command(SHELL, "ui.ask", {"question": "Merge it?"}, manifests) is None
