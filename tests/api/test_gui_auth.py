"""The GUI and the desktop shell speak as the owner under strict auth (ADR-0030, #332).

The page sends the owner token as a bearer (contract routes) and as ``X-PPMA-Setup-Token`` (local
routes); the shell starts its sidecar with ``--auth`` and hands the page the same token the server
reads (``PPMA_OWNER_TOKEN`` first, then ``~/.config/ppma/setup-token``). Run with node.
"""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from ppma.api.gui import ASSETS

DESKTOP = Path(__file__).resolve().parents[2] / "desktop"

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
    if sys.platform == "win32":
        assert _sidecar('s.sidecarPath("C:\\\\Users\\\\demo", "C:\\\\Windows;C:\\\\Tools")') == (
            "C:\\Users\\demo\\.local\\bin;C:\\Windows;C:\\Tools"
        )
        with_claude = 's.sidecarPath("C:\\\\Users\\\\demo", "C:\\\\Windows", "D:\\\\Claude")'
        assert _sidecar(with_claude) == ("D:\\Claude;C:\\Users\\demo\\.local\\bin;C:\\Windows")
    else:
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
    windows = (DESKTOP.parent / "scripts" / "install.ps1").read_text(encoding="utf-8")
    for source in ("main.js", "preload.js", "sidecar.js"):
        for target in re.findall(
            r'require\("\./([^"]+)"\)', (DESKTOP / source).read_text(encoding="utf-8")
        ):
            name = target if target.endswith(".js") else f"{target}.js"
            assert (DESKTOP / name).is_file(), f"{source} requires {name}, which is not in desktop/"
            assert "*.js" in windows, f"install.ps1 does not copy {name}"
    assert "Get-FileHash" in windows
    assert "uv build --quiet --wheel" in windows
    assert "--with $contractsWheel --with $bridgeWheel $ppmaWheel" in windows
    assert "PPMA.exe" in windows
    assert "New-Shortcut $desktopShortcut" in windows
    assert "Remove-SafeTree $installDir $programsDir" in windows


def test_installed_desktop_uses_hot_swappable_settings_and_keyring() -> None:
    repo = DESKTOP.parent
    install = (repo / "scripts" / "install.sh").read_text(encoding="utf-8")
    project = (repo / "pyproject.toml").read_text(encoding="utf-8")
    assert 'AGENT="configured"' in install
    assert '"$AUTH" "$AGENT"' in install  # always written into desktop.json's "agent"
    assert "old_agent=" not in install
    assert '--with "keyring>=25.0"' in install
    assert '"keyring>=25.0"' not in project  # uv --locked stays reproducible


def test_windows_cli_opt_in_requires_a_session_scoped_warning() -> None:
    shell = (DESKTOP / "main.js").read_text(encoding="utf-8")
    assert 'process.platform === "win32"' in shell
    assert '"Allow unisolated CLI for this session…"' in shell
    assert 'buttons: ["Cancel", "Allow for this session"]' in shell
    assert 'process.env.PPMA_AGENT_SANDBOX = "off"' in shell
    assert "await restartSidecar()" in shell


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process tree")
def test_stopping_windows_sidecar_reaps_its_grandchild() -> None:
    sidecar = json.dumps(str(DESKTOP / "sidecar.js"))
    outcome = _node(
        f"""
        const {{createRequire}} = await import('node:module');
        const require = createRequire(import.meta.url);
        const s = require({sidecar});
        const {{spawn, spawnSync}} = require('node:child_process');
        const source = `
          const {{spawn}} = require('node:child_process');
          const child = spawn(process.execPath,
            ['-e', 'setInterval(() => {{}}, 1000)'], {{stdio:'ignore'}});
          console.log(child.pid);
          setInterval(() => {{}}, 1000);
        `;
        const parent = spawn(process.execPath, ['-e', source],
          {{stdio:['ignore','pipe','ignore']}});
        let descendant;
        try {{
          descendant = Number(await new Promise(resolve =>
            parent.stdout.once('data', data => resolve(String(data).trim()))));
          await s.stopSidecar(parent);
          await new Promise(resolve => setTimeout(resolve, 200));
          let gone = false;
          try {{ process.kill(descendant, 0); }} catch (error) {{ gone = error.code === 'ESRCH'; }}
          console.log(JSON.stringify({{gone}}));
        }} finally {{
          spawnSync('taskkill', ['/PID', String(parent.pid), '/T', '/F'], {{stdio:'ignore'}});
          if (descendant) spawnSync('taskkill',
            ['/PID', String(descendant), '/F'], {{stdio:'ignore'}});
        }}
        """,
        module=True,
    )
    assert outcome == {"gone": True}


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
        const end = main.indexOf('\\nfunction createWindow()', start);
        if (start < 0 || end < 0) throw new Error('Missing desktop startup function');
        const build = new Function(
          'ppmaIsUp', 'ownerToken', 'verifyAttachedOwner',
          'process', 'CONFIG_DIR', 'ORIGIN', 'PORT',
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
            {{env: {{}}}}, '/test-config', 'http://127.0.0.1:8765', 8765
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


def test_desktop_only_releases_the_setup_token_after_authentication() -> None:
    main = (DESKTOP / "main.js").read_text(encoding="utf-8")
    assert 'ipcMain.handle("ppma:setup-token", async (event) =>' in main
    assert "return (await verifyAttachedOwner(ORIGIN, token)) ? token : null;" in main
