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
