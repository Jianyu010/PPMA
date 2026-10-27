"""Quitting the desktop shell never leaves its sidecar running (``desktop/sidecar.js``; node).

A sidecar that ignores SIGTERM is killed after the grace period; one that started while an orphan
held the data directory's lock is explained, not reported as a bare exit code.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

DESKTOP = Path(__file__).resolve().parents[2] / "desktop"

pytestmark = [
    pytest.mark.skipif(shutil.which("node") is None, reason="needs node"),
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals"),
]


def _node(script: str) -> object:
    module = json.dumps(str(DESKTOP / "sidecar.js"))
    result = subprocess.run(
        ["node", "--input-type=commonjs"],
        input=f'const s = require({module});\nconst {{ spawn }} = require("node:child_process");\n'
        + script,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _stop(child_code: str) -> object:
    return _node(
        f"""
        const code = {json.dumps(child_code)};
        const child = spawn(process.execPath, ["-e", code], {{ stdio: "ignore" }});
        setTimeout(async () => {{
          const started = Date.now();
          await s.stopSidecar(child, {{ graceMs: 500 }});
          console.log(JSON.stringify({{ signal: child.signalCode, ms: Date.now() - started }}));
        }}, 300);
        """
    )


def test_a_sidecar_that_ignores_sigterm_is_killed_after_the_grace_period() -> None:
    stopped = _stop("process.on('SIGTERM', () => {}); setInterval(() => {}, 1000);")
    assert isinstance(stopped, dict)
    assert stopped["signal"] == "SIGKILL"
    assert stopped["ms"] >= 500


def test_a_sidecar_that_stops_on_sigterm_is_not_killed() -> None:
    stopped = _stop("setInterval(() => {}, 1000);")
    assert isinstance(stopped, dict)
    assert stopped["signal"] == "SIGTERM"
    assert stopped["ms"] < 500


def test_stopping_a_sidecar_that_is_gone_resolves_at_once() -> None:
    assert _node(
        """
        Promise.all([s.stopSidecar(null), s.stopSidecar({ pid: undefined, exitCode: null })])
          .then(() => console.log("true"));
        """
    )


def test_an_orphan_holding_the_lock_is_named() -> None:
    output = (
        "Traceback ...\nppma.bootstrap.data_dir.DataDirInUse: another PPMA server (pid 4242) is "
        "using /Users/me/.local/share/ppma; stop it first\n"
    )
    reason = _node(f"console.log(JSON.stringify(s.staleLockReason({json.dumps(output)}, 8765)));")
    assert isinstance(reason, str)
    assert "process 4242" in reason
    assert "/Users/me/.local/share/ppma" in reason
    assert "port 8765" in reason
    assert "kill 4242" in reason
    assert _node('console.log(JSON.stringify(s.staleLockReason("boom", 8765)));') is None


def _holder(platform: str, outputs: dict[str, str]) -> object:
    """``portHolder(8765)`` on ``platform``, with each lookup program answering from ``outputs``."""
    return _node(
        f"""
        const outputs = {json.dumps(outputs)};
        const run = async (p) => outputs[p] || "";
        s.portHolder(8765, {{ platform: {json.dumps(platform)}, run }})
          .then((h) => console.log(JSON.stringify(h)));
        """
    )


def test_the_program_holding_the_port_is_named() -> None:
    """#1600: the error says which process holds the port, not just "another program"."""
    holder = _holder(
        "darwin",
        {"lsof": "92405\n", "ps": "/usr/bin/python3 -m http.server 8765\n"},
    )
    assert holder == {"pid": 92405, "command": "/usr/bin/python3 -m http.server 8765"}
    reason = _node(
        f"console.log(JSON.stringify(s.portBusyReason(8765, {json.dumps(holder)}, 'darwin')));"
    )
    assert isinstance(reason, str)
    assert "python3 -m http.server 8765" in reason
    assert "process 92405" in reason
    assert "kill 92405" in reason


def test_a_windows_port_holder_is_found_through_netstat_and_tasklist() -> None:
    netstat = (
        "  Proto  Local Address          Foreign Address        State           PID\n"
        "  TCP    0.0.0.0:18765          0.0.0.0:0              LISTENING       11\n"
        "  TCP    127.0.0.1:8765         0.0.0.0:0              LISTENING       4242\n"
    )
    tasklist = '"python.exe","4242","Console","1","12,345 K"\r\n'
    holder = _holder("win32", {"netstat": netstat, "tasklist": tasklist})
    assert holder == {"pid": 4242, "command": "python.exe"}
    reason = _node(
        f"console.log(JSON.stringify(s.portBusyReason(8765, {json.dumps(holder)}, 'win32')));"
    )
    assert isinstance(reason, str)
    assert "taskkill /PID 4242" in reason


def test_an_unknown_port_holder_keeps_the_general_reason() -> None:
    assert _holder("darwin", {}) is None
    assert _holder("win32", {"netstat": "garbage"}) is None
    reason = _node("console.log(JSON.stringify(s.portBusyReason(8765, null)));")
    assert isinstance(reason, str)
    assert "Another program" in reason
    assert "port 8765" in reason


def test_a_long_command_line_is_cut() -> None:
    holder = _holder("linux", {"lsof": "7\n", "ps": "x" * 400})
    assert isinstance(holder, dict)
    assert len(holder["command"]) == 160
    assert holder["command"].endswith("...")


def test_a_windows_listener_is_found_whatever_the_language() -> None:
    """F1 on #1610: netstat's state column is localized; the wildcard foreign address is not."""
    netstat = (
        "  Proto  Lokale Adresse         Remoteadresse          Status           PID\n"
        "  TCP    127.0.0.1:8765         127.0.0.1:50123        HERGESTELLT      99\n"
        "  TCP    127.0.0.1:8765         0.0.0.0:0              ABHÖREN          4242\n"
    )
    holder = _holder("win32", {"netstat": netstat, "tasklist": '"node.exe","4242"\r\n'})
    assert holder == {"pid": 4242, "command": "node.exe"}
