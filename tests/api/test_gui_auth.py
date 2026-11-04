"""The GUI and the desktop shell speak as the owner under strict auth (ADR-0030, #332).

The page sends the owner token as a bearer (contract routes) and as ``X-PPMA-Setup-Token`` (local
routes); the shell starts its sidecar with ``--auth`` and hands the page the same token the server
reads (``PPMA_OWNER_TOKEN`` first, then ``~/.config/ppma/setup-token``). Run with node.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from ppma.api.gui import ASSETS

DESKTOP = Path(__file__).resolve().parents[2] / "desktop"
# The shell's t(), for slices of main.js run in a vm (#1042).
I18N = json.dumps(str(DESKTOP / "i18n.js"))

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def _node(script: str, *, module: bool) -> object:
    command = ["node", "--input-type=module" if module else "--input-type=commonjs"]
    result = subprocess.run(
        command, input=script, capture_output=True, text=True, check=False, timeout=30
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_page_sends_the_owner_token_as_bearer_and_setup_header() -> None:
    client = (ASSETS / "js" / "client.js").as_uri()
    seen = _node(
        f"""
        globalThis.window = {{ location: {{ search: "" }} }};
        const calls = [];
        globalThis.fetch = async (path, init) => {{
          calls.push({{ path, headers: init.headers }});
          return new Response("[]", {{ status: 200 }});
        }};
        const client = await import({json.dumps(client)});
        await client.engines.list();
        client.setSetupToken("owner-token");
        await client.engines.list();
        console.log(JSON.stringify(calls.map((c) => c.headers)));
        """,
        module=True,
    )
    assert isinstance(seen, list)
    without, with_token = seen
    assert "Authorization" not in without
    assert "X-PPMA-Setup-Token" not in without
    assert with_token["Authorization"] == "Bearer owner-token"
    assert with_token["X-PPMA-Setup-Token"] == "owner-token"


def _sidecar(call: str) -> object:
    module = json.dumps(str(DESKTOP / "sidecar.js"))
    return _node(f"const s = require({module}); console.log(JSON.stringify({call}));", module=False)


def test_the_sidecar_starts_with_strict_auth_unless_told_otherwise() -> None:
    assert _sidecar("s.authMode({}, {})") == "strict"
    # A desktop.json written before "auth" existed keeps the dev auth it ran with.
    assert _sidecar('s.authMode({ port: 8765, profile: "fake" }, {})') == "dev"
    assert _sidecar('s.authMode({ port: 8765 }, { PPMA_AUTH: "strict" })') == "strict"
    assert _sidecar('s.authMode({ auth: "dev" }, {})') == "dev"
    assert _sidecar('s.authMode({ auth: "dev" }, { PPMA_AUTH: "strict" })') == "strict"
    assert _sidecar('s.authMode({ auth: "open" }, {})') == "strict"
    assert _sidecar('s.serveArgs({ port: 8765, auth: "strict" })') == [
        "serve",
        "--host",
        "127.0.0.1",
        "--port",
        "8765",
        "--auth",
        "strict",
    ]


def test_a_desktop_json_that_is_not_an_object_reads_as_no_settings() -> None:
    # `null` used to make `config.port` throw while Electron loaded the main process.
    assert _sidecar('s.parseConfig("null")') == {}
    assert _sidecar('s.parseConfig("[1, 2]")') == {}
    assert _sidecar("s.parseConfig('\"strict\"')") == {}
    assert _sidecar('s.parseConfig("{not json")') == {}
    assert _sidecar("s.parseConfig('{\"port\": 9000}')") == {"port": 9000}
    # No settings is a new install, so its sidecar starts with strict auth.
    assert _sidecar('s.authMode(s.parseConfig("null"), {})') == "strict"


def test_the_sidecar_runs_the_default_path_with_the_configured_agent() -> None:
    args = _sidecar(
        's.serveArgs({ port: 8765, auth: "strict", agent: "claude-code", agentModel: "m" })'
    )
    assert isinstance(args, list)
    assert "--profile" not in args, "the sidecar runs the default path (ADR-0031)"
    assert args[-4:] == ["--agent", "claude-code", "--agent-model", "m"]
    assert _sidecar('s.desktopAgent({agent: "claude-code"}, {})') is None
    assert _sidecar('s.desktopAgent({agent: "fake"}, {})') is None
    assert _sidecar('s.desktopAgent({agent: "configured"}, {})') is None
    assert _sidecar('s.desktopAgent({agent: "claude-code"}, {PPMA_AGENT: "claude-code"})') == (
        "claude-code"
    )
    explicit = _sidecar(
        's.serveArgs({ port: 8765, auth: "strict", agent: "openai", agentModel: "m" })'
    )
    assert isinstance(explicit, list)
    assert explicit[-4:] == ["--agent", "openai", "--agent-model", "m"]
    assert _sidecar('s.sidecarPath("/h", "/usr/bin:/h/.local/bin")') == (
        "/h/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin"
    )
    assert _sidecar('s.sidecarPath("/h", "/usr/bin", "/h/.nvm/bin")') == (
        "/h/.nvm/bin:/h/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin"
    )


def test_the_shell_reads_the_token_the_server_reads(tmp_path: Path) -> None:
    (tmp_path / "setup-token").write_text("from-file\n")
    directory = json.dumps(str(tmp_path))
    assert _sidecar(f"s.ownerToken({directory}, {{}})") == "from-file"
    assert (
        _sidecar(f's.ownerToken({directory}, {{ PPMA_OWNER_TOKEN: " from-env " }})') == "from-env"
    )
    missing = json.dumps(str(tmp_path / "nowhere"))
    assert _sidecar(f"s.ownerToken({missing}, {{}})") is None


def test_the_installer_copies_every_module_the_shell_requires() -> None:
    install = (DESKTOP.parent / "scripts" / "install.sh").read_text(encoding="utf-8")
    # By glob, so an older installer (the tray's update runs the one being replaced) still copies
    # a module a newer main.js requires.
    assert '"$SRC/desktop"/*.js' in install
    for source in ("main.js", "preload.js", "sidecar.js"):
        for target in re.findall(r'require\("\./([^"]+)"\)', (DESKTOP / source).read_text()):
            name = target if target.endswith(".js") else f"{target}.js"
            assert (DESKTOP / name).is_file(), f"{source} requires {name}, which is not in desktop/"


def test_windows_cli_requires_session_warning_and_scoped_sidecar_restart() -> None:
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    assert 'process.platform === "win32"' in shell
    assert "Allow unisolated CLI for this session" in shell
    assert "defaultId: 0" in shell
    assert "sidecar === launched" in shell
    assert "await stopSidecar(old)" in shell
    assert "if (await portAnswers())" in shell
    assert "restore();" in shell


def test_windows_cli_isolation_explains_an_attached_backend_instead_of_offering_it() -> None:
    """An attached backend is not this shell's to restart: the item says why (#2292)."""
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    # The label must use the explicit `backendAttached` flag, not `sidecar === null`, because
    # sidecar is also null during startup, after crash, and during restart — none of which are
    # "attached".
    attached = shell.index(": backendAttached")
    isolated = shell.index('process.env.PPMA_AGENT_SANDBOX === "off"')
    assert attached < isolated
    assert 't("CLI isolation (quit the attached PPMA first)")' in shell
    # During startup/restart, a neutral label avoids wrong advice.
    assert "!ppmaReady || restartingSidecar" in shell
    # A backend this shell started but no longer runs is neither attached nor actionable: the
    # crash state must say so rather than name an action that cannot take effect.
    assert 't("CLI isolation (PPMA is not running)")' in shell


def test_the_attached_state_is_the_flag_everywhere_not_sidecar_null() -> None:
    """#2293 F3: the status line and the Update item use the explicit flag too.

    Both inferred "attached" from ``sidecar`` truthiness, so startup, a restart and a crash read
    as an attached backend and gave the owner advice about a PPMA that was not there.
    """
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    tray = shell.split("function createTray()", 1)[1].split("let updating = false;", 1)[0]
    assert "label: sidecar\n" not in tray, "no label infers the attached backend from sidecar"
    assert tray.count("backendAttached") >= 3, "status line, Update item and CLI item"
    assert 't("Not running on 127.0.0.1:{port}"' in tray
    assert 't("Update (PPMA is not running)")' in tray


def test_the_tray_refreshes_when_the_backend_becomes_ready() -> None:
    """#2293 F2: a hidden start opens no window, so the shell must rebuild the menu itself.

    The last build happens while ``ppmaReady`` is still false; without a rebuild the new neutral
    "starting…" label would stick for the whole session on an "Open at login" start.
    """
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    ready = shell.index("ppmaReady = true;")
    assert shell.index("refreshTray();", ready) < shell.index("startNotices(", ready)


def test_a_restart_shows_the_starting_state_until_it_finishes() -> None:
    """#2293 F5: the menu says "starting…" while the backend is down, the real state after.

    ``restartSidecar`` cleared the sidecar and set ``restartingSidecar`` without rebuilding the
    menu, so the disabled CLI item kept its pre-restart action label for the whole downtime and
    only an unrelated refresh after the restart replaced it.
    """
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    block = shell.split("let restartingSidecar = false;", 1)[1].split(
        "/**\n * Is the backup at", 1
    )[0]
    scenario = _node(
        f"""
        const vm = require("node:vm");
        const refreshes = [];
        const started = [];
        const sandbox = {{
          t: require({I18N}).t, // main.js's words (#1042)
          sidecar: {{ pid: 1 }},
          stopSidecar: async () => {{}},
          portAnswers: async () => false,
          ensurePpma: async () => {{
            started.push(vm.runInContext("restartingSidecar", sandbox));
            return {{ ok: true }};
          }},
          refreshTray: () => {{ refreshes.push(vm.runInContext("restartingSidecar", sandbox)); }},
        }};
        vm.createContext(sandbox);
        vm.runInContext({json.dumps("let restartingSidecar = false;" + block)}, sandbox);
        (async () => {{
          const result = await vm.runInContext("restartSidecar()", sandbox);
          console.log(JSON.stringify({{ result, refreshes, started }}));
        }})().catch((e) => {{ console.error(e); process.exitCode = 1; }});
        """,
        module=False,
    )
    assert isinstance(scenario, dict)
    assert scenario["result"] == {"ok": True}
    # One rebuild while the restart is in progress, one once it is over.
    assert scenario["refreshes"] == [True, False]
    assert scenario["started"] == [True]


def test_the_shell_forgets_an_attached_backend_that_went_away() -> None:
    """#2293 F4: an attached PPMA is not this shell's child, so nothing observes it exiting.

    The labels kept saying `(attached)` and told the owner to quit a PPMA that was already gone.
    Two consecutive polls that find the port dead are evidence enough to clear the flag, while a
    single miss (that server restarting) is not.
    """
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    block = (
        "let attachedMisses = 0;"
        + shell.split("let attachedMisses = 0;", 1)[1].split("let feedTrusted = false;", 1)[0]
    )
    scenario = _node(
        f"""
        const vm = require("node:vm");
        const answers = [false, false, true];
        const refreshes = [];
        const sandbox = {{
          sidecar: null,
          backendAttached: true,
          ppmaIsUp: async () => answers.shift(),
          readFeed: async () => null,
          refreshTray: () => {{ refreshes.push(vm.runInContext("backendAttached", sandbox)); }},
        }};
        vm.createContext(sandbox);
        vm.runInContext({json.dumps(block)}, sandbox);
        (async () => {{
          const reads = [];
          for (let i = 0; i < 3; i += 1) {{
            reads.push(await vm.runInContext("readFeedWatchingBackend('me')", sandbox));
          }}
          console.log(JSON.stringify({{ reads, refreshes,
            attached: vm.runInContext("backendAttached", sandbox) }}));
        }})().catch((e) => {{ console.error(e); process.exitCode = 1; }});
        """,
        module=False,
    )
    assert isinstance(scenario, dict)
    assert scenario["reads"] == [None, None, None]
    assert scenario["attached"] is False
    assert scenario["refreshes"] == [False]
    # The watcher reads through the wrapper, or nothing would ever notice.
    assert "read: readFeedWatchingBackend" in shell


def test_one_dead_poll_does_not_forget_an_attached_backend() -> None:
    """#2293 F4: a single miss is that server restarting, not evidence it is gone."""
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    block = (
        "let attachedMisses = 0;"
        + shell.split("let attachedMisses = 0;", 1)[1].split("let feedTrusted = false;", 1)[0]
    )
    scenario = _node(
        f"""
        const vm = require("node:vm");
        const answers = [false, true];
        const refreshes = [];
        const sandbox = {{
          sidecar: null,
          backendAttached: true,
          ppmaIsUp: async () => answers.shift(),
          readFeed: async () => null,
          refreshTray: () => {{ refreshes.push(1); }},
        }};
        vm.createContext(sandbox);
        vm.runInContext({json.dumps(block)}, sandbox);
        (async () => {{
          await vm.runInContext("readFeedWatchingBackend('me')", sandbox);
          await vm.runInContext("readFeedWatchingBackend('me')", sandbox);
          console.log(JSON.stringify({{ refreshes,
            attached: vm.runInContext("backendAttached", sandbox) }}));
        }})().catch((e) => {{ console.error(e); process.exitCode = 1; }});
        """,
        module=False,
    )
    assert isinstance(scenario, dict)
    assert scenario["attached"] is True
    assert scenario["refreshes"] == []


def test_the_shell_never_forgets_the_sidecar_it_started() -> None:
    """#2293 F4: only an attached backend can vanish unseen; our own child has an exit handler."""
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    block = (
        "let attachedMisses = 0;"
        + shell.split("let attachedMisses = 0;", 1)[1].split("let feedTrusted = false;", 1)[0]
    )
    scenario = _node(
        f"""
        const vm = require("node:vm");
        let probed = 0;
        const sandbox = {{
          sidecar: {{ pid: 7 }},
          backendAttached: false,
          ppmaIsUp: async () => {{ probed += 1; return false; }},
          readFeed: async () => null,
          refreshTray: () => {{}},
        }};
        vm.createContext(sandbox);
        vm.runInContext({json.dumps(block)}, sandbox);
        (async () => {{
          await vm.runInContext("readFeedWatchingBackend('me')", sandbox);
          console.log(JSON.stringify({{ probed,
            attached: vm.runInContext("backendAttached", sandbox) }}));
        }})().catch((e) => {{ console.error(e); process.exitCode = 1; }});
        """,
        module=False,
    )
    assert isinstance(scenario, dict)
    assert scenario["probed"] == 0
    assert scenario["attached"] is False


def test_a_returning_attached_backend_is_attached_again() -> None:
    """#2293 F6: forgetting an attached backend must be reversible when it answers again.

    ``ensurePpma`` is the only other writer of the flag and runs at startup or through a restart
    no caller can start while no sidecar is owned, so without this the tray stayed on "not
    running" for the rest of the session once a hand-started backend was stopped and started.
    """
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    block = (
        "let attachedMisses = 0;"
        + shell.split("let attachedMisses = 0;", 1)[1].split("let feedTrusted = false;", 1)[0]
    )
    scenario = _node(
        f"""
        const vm = require("node:vm");
        const feeds = [null, null, []]; // two dead polls, then the backend answers again
        const refreshes = [];
        const sandbox = {{
          sidecar: null,
          backendAttached: true,
          ppmaIsUp: async () => false,
          readFeed: async () => feeds.shift(),
          refreshTray: () => {{ refreshes.push(vm.runInContext("backendAttached", sandbox)); }},
        }};
        vm.createContext(sandbox);
        vm.runInContext({json.dumps(block)}, sandbox);
        (async () => {{
          for (let i = 0; i < 3; i += 1) {{
            await vm.runInContext("readFeedWatchingBackend('me')", sandbox);
          }}
          console.log(JSON.stringify({{ refreshes,
            attached: vm.runInContext("backendAttached", sandbox) }}));
        }})().catch((e) => {{ console.error(e); process.exitCode = 1; }});
        """,
        module=False,
    )
    assert isinstance(scenario, dict)
    assert scenario["attached"] is True
    assert scenario["refreshes"] == [False, True]


def test_a_read_from_the_sidecar_it_started_never_marks_it_attached() -> None:
    """#2293 F6: a successful read is the attached state only while this shell owns no sidecar."""
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    block = (
        "let attachedMisses = 0;"
        + shell.split("let attachedMisses = 0;", 1)[1].split("let feedTrusted = false;", 1)[0]
    )
    scenario = _node(
        f"""
        const vm = require("node:vm");
        const refreshes = [];
        const sandbox = {{
          sidecar: {{ pid: 7 }},
          backendAttached: false,
          ppmaIsUp: async () => true,
          readFeed: async () => [],
          refreshTray: () => {{ refreshes.push(1); }},
        }};
        vm.createContext(sandbox);
        vm.runInContext({json.dumps(block)}, sandbox);
        (async () => {{
          await vm.runInContext("readFeedWatchingBackend('me')", sandbox);
          console.log(JSON.stringify({{ refreshes,
            attached: vm.runInContext("backendAttached", sandbox) }}));
        }})().catch((e) => {{ console.error(e); process.exitCode = 1; }});
        """,
        module=False,
    )
    assert isinstance(scenario, dict)
    assert scenario["attached"] is False
    assert scenario["refreshes"] == []


def test_a_failed_restart_refresh_still_releases_the_restart_lock() -> None:
    """#2293 F7: a rebuild that throws must not leave ``restartingSidecar`` stuck true.

    The lock is released in a ``finally``; a refresh outside the protected block would skip it
    and every later restart would answer "PPMA is already restarting." for the whole session.
    """
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    block = shell.split("let restartingSidecar = false;", 1)[1].split(
        "/**\n * Is the backup at", 1
    )[0]
    scenario = _node(
        f"""
        const vm = require("node:vm");
        let rebuilds = 0;
        const sandbox = {{
          t: require({I18N}).t, // main.js's words (#1042)
          sidecar: {{ pid: 1 }},
          stopSidecar: async () => {{}},
          portAnswers: async () => false,
          ensurePpma: async () => ({{ ok: true }}),
          refreshTray: () => {{
            rebuilds += 1;
            if (rebuilds === 1) throw new Error("the tray is gone");
          }},
        }};
        vm.createContext(sandbox);
        vm.runInContext({json.dumps("let restartingSidecar = false;" + block)}, sandbox);
        (async () => {{
          let threw = null;
          try {{
            await vm.runInContext("restartSidecar()", sandbox);
          }} catch (e) {{
            threw = e.message;
          }}
          const again = await vm.runInContext("restartSidecar()", sandbox);
          console.log(JSON.stringify({{ threw, again,
            locked: vm.runInContext("restartingSidecar", sandbox) }}));
        }})().catch((e) => {{ console.error(e); process.exitCode = 1; }});
        """,
        module=False,
    )
    assert isinstance(scenario, dict)
    assert scenario["threw"] == "the tray is gone"
    assert scenario["locked"] is False
    assert scenario["again"] == {"ok": True}


def test_a_successful_read_resets_the_miss_count() -> None:
    """#2293 F8: only *consecutive* misses are evidence, so a good read must clear the count.

    A success that left the count alone let two failures either side of a healthy poll add up to
    forget a live backend, and the menu flapped between attached and not-running.
    """
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    block = (
        "let attachedMisses = 0;"
        + shell.split("let attachedMisses = 0;", 1)[1].split("let feedTrusted = false;", 1)[0]
    )
    scenario = _node(
        f"""
        const vm = require("node:vm");
        const feeds = [null, [], null]; // miss, healthy read, miss: never two in a row
        const refreshes = [];
        const sandbox = {{
          sidecar: null,
          backendAttached: true,
          ppmaIsUp: async () => false,
          readFeed: async () => feeds.shift(),
          refreshTray: () => {{ refreshes.push(1); }},
        }};
        vm.createContext(sandbox);
        vm.runInContext({json.dumps(block)}, sandbox);
        (async () => {{
          for (let i = 0; i < 3; i += 1) {{
            await vm.runInContext("readFeedWatchingBackend('me')", sandbox);
          }}
          console.log(JSON.stringify({{ refreshes,
            attached: vm.runInContext("backendAttached", sandbox) }}));
        }})().catch((e) => {{ console.error(e); process.exitCode = 1; }});
        """,
        module=False,
    )
    assert isinstance(scenario, dict)
    assert scenario["attached"] is True
    assert scenario["refreshes"] == []


def test_a_failed_final_tray_rebuild_does_not_fail_the_restart() -> None:
    """#2293 F9: a rebuild that throws after a finished restart must not report it as failed.

    The exception from the ``finally`` replaced the returned value, so the CLI toggle restored the
    old environment and ran its recovery restart after a restart that had already succeeded.
    """
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    block = shell.split("let restartingSidecar = false;", 1)[1].split(
        "/**\n * Is the backup at", 1
    )[0]
    scenario = _node(
        f"""
        const vm = require("node:vm");
        let rebuilds = 0;
        const logged = [];
        const sandbox = {{
          t: require({I18N}).t, // main.js's words (#1042)
          sidecar: {{ pid: 1 }},
          stopSidecar: async () => {{}},
          portAnswers: async () => false,
          ensurePpma: async () => ({{ ok: true }}),
          refreshTray: () => {{
            rebuilds += 1;
            if (rebuilds === 2) throw new Error("the tray is gone"); // the post-restart rebuild
          }},
          console: {{ error: (line) => {{ logged.push(String(line)); }} }},
        }};
        vm.createContext(sandbox);
        vm.runInContext({json.dumps("let restartingSidecar = false;" + block)}, sandbox);
        (async () => {{
          let threw = null;
          let result = null;
          try {{
            result = await vm.runInContext("restartSidecar()", sandbox);
          }} catch (e) {{
            threw = e.message;
          }}
          console.log(JSON.stringify({{ threw, result, logged,
            locked: vm.runInContext("restartingSidecar", sandbox) }}));
        }})().catch((e) => {{ console.error(e); process.exitCode = 1; }});
        """,
        module=False,
    )
    assert isinstance(scenario, dict)
    assert scenario["threw"] is None
    assert scenario["result"] == {"ok": True}
    assert scenario["locked"] is False
    assert len(scenario["logged"]) == 1
    assert "the tray is gone" in scenario["logged"][0]


def test_windows_cli_isolation_and_update_are_mutually_exclusive() -> None:
    """The update cannot slip in while the confirmation dialog or restart is pending."""
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    assert "enabled: !updating && !moving && !changingCliIsolation && sidecar !== null" in shell
    assert "if (updating || moving || changingCliIsolation || sidecar === null) return;" in shell

    toggle = shell.split("async function toggleWindowsCliIsolation()", 1)[1].split(
        "async function updatePpma()", 1
    )[0]
    # Reserve the lock *before* the asynchronous confirmation, not only after it.
    assert toggle.index("changingCliIsolation = true;") < toggle.index(
        "await dialog.showMessageBox(currentWindow, question)"
    )
    assert toggle.index("changingCliIsolation = true;") < toggle.index(
        "await dialog.showMessageBox(question)"
    )
    assert "if (response !== 1) {" in toggle
    assert toggle.count("changingCliIsolation = false;") >= 3
    assert "finally {" in toggle


@pytest.mark.parametrize("recovery_throws", [False, True])
def test_windows_cli_isolation_recovers_after_thrown_restart(recovery_throws: bool) -> None:
    """F12: a throw after stopping the backend restores the env and retries recovery."""
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    after_lock = shell.split("let updating = false;", 1)[1]
    block = "let updating = false;" + after_lock.split("/**\n * Update within the channel:", 1)[0]
    scenario = _node(
        f"""
        const vm = require("node:vm");
        const calls = [];
        const dialogs = [];
        const sandbox = {{
          t: require({I18N}).t, // main.js's words (#1042)
          process: {{ platform: "win32", env: {{}} }},
          moving: false,
          sidecar: {{ pid: 1 }},
          win: null,
          refreshTray: () => {{}},
          dialog: {{
            showMessageBox: async (options) => {{
              dialogs.push(options);
              return {{ response: 1 }};
            }},
          }},
          restartSidecar: async () => {{
            calls.push(sandbox.process.env.PPMA_AGENT_SANDBOX ?? null);
            if (calls.length === 1) {{
              sandbox.sidecar = null;
              throw new Error("failure after stopping backend");
            }}
            if ({json.dumps(recovery_throws)}) throw new Error("recovery failed");
            sandbox.sidecar = {{ pid: 2 }};
            return {{ ok: true }};
          }},
        }};
        vm.createContext(sandbox);
        vm.runInContext({json.dumps(block)}, sandbox);
        (async () => {{
          await vm.runInContext("toggleWindowsCliIsolation()", sandbox);
          console.log(JSON.stringify({{
            calls,
            restored: sandbox.process.env.PPMA_AGENT_SANDBOX ?? null,
            locked: vm.runInContext("changingCliIsolation", sandbox),
            dialogs: dialogs.map((x) => x.detail || ""),
            sidecarPid: sandbox.sidecar?.pid ?? null,
          }}));
        }})().catch((e) => {{ console.error(e); process.exitCode = 1; }});
        """,
        module=False,
    )
    assert isinstance(scenario, dict)
    assert scenario["calls"] == ["off", None]
    assert scenario["restored"] is None
    assert scenario["locked"] is False
    assert "failure after stopping backend" in scenario["dialogs"][-1]
    if recovery_throws:
        assert scenario["sidecarPid"] is None
        assert "Previous settings could not be restarted" in scenario["dialogs"][-1]
    else:
        assert scenario["sidecarPid"] == 2


def test_sidecar_restart_serializes_competing_backup_and_cli_operations() -> None:
    """F13: the common restart gate permits one stop/spawn and releases on failure."""
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    block = shell.split("let restartingSidecar = false;", 1)[1].split(
        "/**\n * Is the backup at", 1
    )[0]
    scenario = _node(
        f"""
        const vm = require("node:vm");
        let resumeStop;
        const waiting = new Promise((resolve) => {{ resumeStop = resolve; }});
        let stopped = 0;
        let started = 0;
        const sandbox = {{
          t: require({I18N}).t, // main.js's words (#1042)
          sidecar: {{ pid: 1 }},
          stopSidecar: async () => {{ stopped += 1; await waiting; }},
          portAnswers: async () => false,
          ensurePpma: async () => {{ started += 1; return {{ ok: true }}; }},
          refreshTray: () => {{}},
        }};
        vm.createContext(sandbox);
        vm.runInContext({json.dumps("let restartingSidecar = false;" + block)}, sandbox);
        (async () => {{
          const first = vm.runInContext("restartSidecar()", sandbox);
          const second = await vm.runInContext("restartSidecar()", sandbox);
          resumeStop();
          const completed = await first;
          console.log(JSON.stringify({{ second, completed, stopped, started,
            locked: vm.runInContext("restartingSidecar", sandbox) }}));
        }})().catch((e) => {{ console.error(e); process.exitCode = 1; }});
        """,
        module=False,
    )
    assert isinstance(scenario, dict)
    assert scenario["second"] == {"ok": False, "reason": "PPMA is already restarting."}
    assert scenario["completed"] == {"ok": True}
    assert scenario["stopped"] == 1
    assert scenario["started"] == 1
    assert scenario["locked"] is False

    toggle = shell.split("async function toggleWindowsCliIsolation()", 1)[1].split(
        "/**\n * Update within the channel:", 1
    )[0]
    assert "|| moving || changingCliIsolation" in toggle
    assert "if (updating || moving || changingCliIsolation || sidecar === null)" in shell
    assert "if (updating || changingCliIsolation || restartingSidecar)" in shell


@pytest.mark.parametrize("outcome", ["success", "cancelled", "failed"])
def test_backup_move_refreshes_tray_on_every_exit(outcome: str) -> None:
    """F1: the menu recovers after a successful, cancelled or failed move."""
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    block = (
        "let moving = false;"
        + shell.split("let moving = false;", 1)[1].split(
            "// ------------------------------------------------------------------ "
            "connectors' notices",
            1,
        )[0]
    )
    scenario = _node(
        f"""
        const vm = require("node:vm");
        const states = [];
        const handlers = {{}};
        const sandbox = {{
          t: require({I18N}).t, // main.js's words (#1042)
          ipcMain: {{ handle: (name, callback) => {{ handlers[name] = callback; }} }},
          fromPage: () => true,
          updating: false,
          changingCliIsolation: false,
          restartingSidecar: false,
          sidecar: {{ pid: 1 }},
          process: {{ env: {{}} }},
          win: {{}},
          dialog: {{ showOpenDialog: async () => ({{
            canceled: {json.dumps(outcome == "cancelled")},
            filePaths: ["/new"],
          }}) }},
          backupFolder: (dir) => dir + "/ppma-backup",
          checkMove: () => ({{ ok: true }}),
          DATA_DIR: "/old",
          config: {{ backup_dir: null }},
          backupDir: null,
          writeBackupDir: () => {{}},
          CONFIG_DIR: "/config",
          AUTH: "strict",
          restartSidecar: async () => ({{ ok: true }}),
          applyMove: async () => {{
            sandbox.refreshTray(); // sidecar restarted while moving was true
            return {{ ok: {json.dumps(outcome == "success")}, reason: "move failed" }};
          }},
          sameDisk: () => false,
          refreshTray: () => states.push(vm.runInContext("moving", sandbox)),
        }};
        vm.createContext(sandbox);
        vm.runInContext({json.dumps(block)}, sandbox);
        (async () => {{
          const result = await handlers["ppma:move-backup"]({{}});
          console.log(JSON.stringify({{
            result, states, moving: vm.runInContext("moving", sandbox),
          }}));
        }})().catch((error) => {{ console.error(error); process.exitCode = 1; }});
        """,
        module=False,
    )
    assert isinstance(scenario, dict)
    assert scenario["moving"] is False
    assert scenario["states"][0] is True  # locked at the start
    assert scenario["states"][-1] is False  # menu re-enabled on every exit
    if outcome == "success":
        assert scenario["states"] == [True, True, False]
        assert scenario["result"]["ok"] is True
    elif outcome == "failed":
        assert scenario["states"] == [True, True, False]
        assert scenario["result"]["ok"] is False
    else:
        assert scenario["states"] == [True, False]
        assert scenario["result"]["cancelled"] is True


@pytest.mark.parametrize("failure", ["reload", "dialog"])
def test_windows_cli_isolation_does_not_leak_ui_rejections(failure: str) -> None:
    """F2: post-restart UI errors must not corrupt the backend setting or escape."""
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    after_lock = shell.split("let updating = false;", 1)[1]
    block = "let updating = false;" + after_lock.split("/**\n * Update within the channel:", 1)[0]
    scenario = _node(
        f"""
        const vm = require("node:vm");
        const calls = [];
        const dialogs = [];
        const errors = [];
        const failure = {json.dumps(failure)};
        const sandbox = {{
          t: require({I18N}).t, // main.js's words (#1042)
          process: {{ platform: "win32", env: {{}} }},
          moving: false,
          sidecar: {{ pid: 1 }},
          win: {{
            isDestroyed: () => false,
            webContents: {{ reload: () => {{ throw new Error("reload failed"); }} }},
          }},
          console: {{ error: (...args) => errors.push(args.join(" ")) }},
          refreshTray: () => {{}},
          dialog: {{
            showMessageBox: async (...args) => {{
              const options = args.at(-1);
              dialogs.push(options.message);
              if (failure === "dialog" && options.type === "error")
                throw new Error("error dialog failed");
              return {{ response: 1 }};
            }},
          }},
          restartSidecar: async () => {{
            calls.push(sandbox.process.env.PPMA_AGENT_SANDBOX ?? null);
            return {{ ok: failure !== "dialog" || calls.length !== 1,
              reason: "first restart failed" }};
          }},
        }};
        vm.createContext(sandbox);
        vm.runInContext({json.dumps(block)}, sandbox);
        (async () => {{
          await vm.runInContext("toggleWindowsCliIsolation()", sandbox);
          console.log(JSON.stringify({{
            calls, dialogs, errors,
            setting: sandbox.process.env.PPMA_AGENT_SANDBOX ?? null,
            locked: vm.runInContext("changingCliIsolation", sandbox),
          }}));
        }})().catch((error) => {{ console.error(error); process.exitCode = 1; }});
        """,
        module=False,
    )
    assert isinstance(scenario, dict)
    assert scenario["locked"] is False
    assert scenario["errors"]  # a non-sensitive diagnostic was logged
    if failure == "reload":
        assert scenario["calls"] == ["off"]
        assert scenario["setting"] == "off"  # keep the successfully restarted backend in sync
        assert any("couldn't refresh its window" in s for s in scenario["dialogs"])
    else:
        assert scenario["calls"] == ["off", None]
        assert scenario["setting"] is None
        assert any("couldn't show the CLI isolation result" in s for s in scenario["dialogs"])


def test_windows_sidecar_stops_only_its_child_tree() -> None:
    """Exercise Windows branch on any Node host without invoking real taskkill."""
    sidecar = json.dumps(str(DESKTOP / "sidecar.js"))
    result = _node(
        f"""
        const {{ createRequire }} = await import('node:module');
        const require = createRequire(import.meta.url);
        const {{ EventEmitter }} = require('node:events');
        const subprocess = require('node:child_process');
        const child = new EventEmitter();
        child.pid = 4242;
        child.exitCode = null;
        child.signalCode = null;
        let call = null;
        subprocess.spawn = (program, args, options) => {{
          call = {{ program, args, windowsHide: options.windowsHide }};
          const killer = new EventEmitter();
          setImmediate(() => {{
            child.exitCode = 0;
            child.emit('exit', 0, null);
            killer.emit('exit', 0);
          }});
          return killer;
        }};
        Object.defineProperty(process, 'platform', {{ value: 'win32' }});
        const sidecar = require({sidecar});
        await sidecar.stopSidecar(child, {{ graceMs: 500 }});
        console.log(JSON.stringify(call));
        """,
        module=True,
    )
    assert result == {
        "program": "taskkill",
        "args": ["/PID", "4242", "/T", "/F"],
        "windowsHide": True,
    }


def test_installed_desktop_uses_hot_swappable_settings_and_keyring() -> None:
    repo = DESKTOP.parent
    install = (repo / "scripts" / "install.sh").read_text(encoding="utf-8")
    project = (repo / "pyproject.toml").read_text(encoding="utf-8")
    assert 'AGENT="configured"' in install
    assert '"$AUTH" "$AGENT"' in install  # always written into desktop.json's "agent"
    assert "old_agent=" not in install
    assert '--with "keyring>=25.0"' in install
    assert '"keyring>=25.0"' not in project  # uv --locked stays reproducible


def test_attached_server_proof_is_bounded_and_never_sends_owner_token() -> None:
    """Prove ownership with HMAC, reject an imposter and an old server."""
    sidecar = json.dumps(str(DESKTOP / "sidecar.js"))
    outcome = _node(
        f"""
        const {{ createRequire }} = await import('node:module');
        const require = createRequire(import.meta.url);
        const http = await import('node:http');
        const crypto = await import('node:crypto');
        const {{ verifyAttachedOwner }} = require({sidecar});
        const token = 'test-only-local-owner-secret-at-least-32-characters';
        let mode = 'valid';
        const observed = [];
        const server = http.createServer((req, res) => {{
          observed.push(req.url);
          if (mode === 'missing') {{ res.writeHead(404); res.end(); return; }}
          const url = new URL(req.url, 'http://127.0.0.1');
          const challenge = url.searchParams.get('challenge');
          const key = mode === 'valid' ? token : 'an-imposter';
          const proof = crypto.createHmac('sha256', key)
            .update(Buffer.from(challenge, 'hex')).digest('hex');
          res.setHeader('Content-Type', 'application/json');
          res.end(JSON.stringify({{proof}}));
        }});
        await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
        const origin = 'http://127.0.0.1:' + server.address().port;
        try {{
          const valid = await verifyAttachedOwner(origin, token);
          mode = 'imposter';
          const imposter = await verifyAttachedOwner(origin, token);
          mode = 'missing';
          const missing = await verifyAttachedOwner(origin, token);
          const noToken = await verifyAttachedOwner(origin, null);
          console.log(JSON.stringify({{
            valid, imposter, missing, noToken,
            requestCount: observed.length,
            secretNeverTransmitted: observed.every(url => !url.includes(token))
          }}));
        }} finally {{
          await new Promise(resolve => server.close(resolve));
        }}
        """,
        module=True,
    )
    assert outcome == {
        "valid": True,
        "imposter": False,
        "missing": False,
        "noToken": False,
        "requestCount": 3,
        "secretNeverTransmitted": True,
    }


def test_desktop_authenticates_attached_server_before_loading_gui() -> None:
    source = json.dumps(str(DESKTOP / "main.js"))
    outcome = _node(
        f"""
        const main = require('node:fs').readFileSync({source}, 'utf8');
        const start = main.indexOf('async function ensurePpma()');
        const end = main.indexOf('\\nfunction createWindow(', start);
        if (start < 0 || end < 0) throw new Error('Missing desktop startup function');
        const build = new Function(
          'ppmaIsUp', 'ownerToken', 'verifyAttachedOwner',
          'process', 'CONFIG_DIR', 'ORIGIN', 'PORT', 't',
          main.slice(start, end) + '; return ensurePpma;'
        );
        const checks = [];
        async function attached(valid) {{
          const ensure = build(
            async () => true,
            () => 'test-owner',
            async (origin, token) => {{
              checks.push({{origin, token}});
              return valid;
            }},
            {{env: {{}}}}, '/test-config', 'http://127.0.0.1:8765', 8765, require({I18N}).t
          );
          const result = await ensure();
          return {{ok: result.ok, explainsFailure: Boolean(result.reason)}};
        }}
        (async () => {{
          const trusted = await attached(true);
          const untrusted = await attached(false);
          console.log(JSON.stringify({{trusted, untrusted, checks}}));
        }})().catch(error => {{console.error(error); process.exitCode = 1;}});
        """,
        module=False,
    )
    assert outcome == {
        "trusted": {"ok": True, "explainsFailure": False},
        "untrusted": {"ok": False, "explainsFailure": True},
        "checks": [{"origin": "http://127.0.0.1:8765", "token": "test-owner"}] * 2,
    }


def test_desktop_shows_the_startup_screen_while_ppma_loads_behind_it() -> None:
    main = (DESKTOP / "main.js").read_text(encoding="utf-8")
    startup = main.index("if (!hidden) showStartup();")
    ensure = main.index("const started = await ensurePpma();", startup)
    assert startup < ensure
    assert "function startupPage()" in main
    assert "function closeStartup()" in main
    assert "closeStartup();\n      if (win && !win.isDestroyed()) win.destroy();" in main
    assert 'process.argv.includes("--hidden")' in main
    # #1174: a home window never shows or takes focus once the start failed or a quit began.
    show = main[main.index("function showWindow() {") :]
    assert show.index("if (quitting || startupFailed) return;") < show.index("createWindow();")
    assert "startupFailed = true;" in main
    assert "if (win && !win.isDestroyed()) return win;" in main
    assert 'win.loadURL("data:text/html;charset=utf-8,"' in main
    assert "}).catch((error) => {" in main
    assert "showStartError({ reason: String(error) });" in main
    # #1180: a feed notification clicked with no window (start failed, quit began) opens nothing.
    feed = main[main.index("function openFeedItem(id) {") :]
    assert feed.index("if (!win || win.isDestroyed()) return;") < feed.index(
        "win.webContents.isLoading()"
    )
    # #1146: no Skip; the home window loads hidden behind the animation and shows once settled.
    assert "skip" not in main.lower()
    assert not (DESKTOP / "startuppreload.js").exists()
    assert "else if (splash) createWindow({ behindStartup: true });" in main
    assert "if (behindStartup) revealWhenSettled(win);" in main
    assert 'ipcMain.on("ppma:page-ready", (event) => {' in main
    assert "event.sender === win.webContents && fromPage(event)" in main
    assert "timer = setTimeout(reveal, PAGE_SETTLE_MS);" in main
    assert 'once("did-finish-load"' not in main[main.index("function revealWhenSettled(") :][:900]
    assert "else if (pageSettled) pageSettled();" in main
    gui = (DESKTOP.parent / "src/ppma/api/gui_assets/js/main.js").read_text(encoding="utf-8")
    assert "shell.pageReady();" in gui
    assert "requestAnimationFrame(() => shell.pageReady" not in gui
    reveal = main[main.index("function revealWhenSettled(") :]
    assert reveal.index("closeStartup();") < reveal.index("target.show();")
    # #1161: only a main-frame, non-cancelled failure reveals; a quit or failed start never does.
    assert 'once("did-fail-load"' not in main
    assert "if (isMainFrame && errorCode !== -3) reveal();" in reveal
    assert 'target.webContents.on("did-fail-load", failed);' in reveal
    assert 'removeListener("did-fail-load", failed);' in reveal
    guard = reveal.index("if (quitting || startupFailed) return;")
    assert reveal.index("pageSettled = null;") < guard < reveal.index("closeStartup();")
    assert reveal.index("clearTimeout(timer);") < guard
    preload = (DESKTOP / "preload.js").read_text(encoding="utf-8")
    assert 'pageReady: () => ipcRenderer.send("ppma:page-ready"),' in preload
    zh = (DESKTOP / "i18n-zh.js").read_text(encoding="utf-8")
    assert '"Skip"' not in zh


def test_desktop_only_releases_the_setup_token_after_authentication() -> None:
    main = (DESKTOP / "main.js").read_text(encoding="utf-8")
    assert 'ipcMain.handle("ppma:setup-token", async (event) =>' in main
    assert "return (await verifyAttachedOwner(ORIGIN, token)) ? token : null;" in main


def test_task_artifact_download_authenticates_only_the_local_route() -> None:
    client = (ASSETS / "js" / "client.js").as_uri()
    seen = _node(
        """
        globalThis.window = { location: { search: "" } };
        globalThis.location = { origin: "http://127.0.0.1:8765" };
        const calls = [];
        globalThis.fetch = async (path, init) => {
          calls.push({ path, headers: init.headers });
          return new Response("brief", { status: 200 });
        };
        const client = await import(__CLIENT__);
        client.setSetupToken("owner-token");
        const path = "/_local/artifacts/task/" + "a".repeat(64) + "?space=me";
        const blob = await client.downloadArtifact(path);
        let rejected = false;
        try { await client.downloadArtifact("https://example.com" + path); }
        catch { rejected = true; }
        console.log(JSON.stringify({ calls, content: await blob.text(), rejected }));
        """.replace("__CLIENT__", json.dumps(client)),
        module=True,
    )
    assert isinstance(seen, dict)
    assert seen["content"] == "brief"
    assert seen["rejected"] is True
    assert len(seen["calls"]) == 1
    assert "owner-token" not in seen["calls"][0]["path"]
    assert seen["calls"][0]["headers"]["Authorization"] == "Bearer owner-token"
