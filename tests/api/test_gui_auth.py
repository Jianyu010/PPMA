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
    for source in ("main.js", "preload.js", "sidecar.js"):
        for target in re.findall(r'require\("\./([^"]+)"\)', (DESKTOP / source).read_text()):
            name = target if target.endswith(".js") else f"{target}.js"
            assert f'"$SRC/desktop/{name}"' in install, f"install.sh does not copy {name}"
    assert '"$SRC/desktop/sidecar.js"' in install


def test_installed_desktop_uses_hot_swappable_settings_and_keyring() -> None:
    repo = DESKTOP.parent
    install = (repo / "scripts" / "install.sh").read_text(encoding="utf-8")
    project = (repo / "pyproject.toml").read_text(encoding="utf-8")
    assert 'AGENT="configured"' in install
    assert '"agent": "$AGENT"' in install
    assert "old_agent=" not in install
    assert '--with "keyring>=25.0"' in install
    assert '"keyring>=25.0"' not in project  # uv --locked stays reproducible
