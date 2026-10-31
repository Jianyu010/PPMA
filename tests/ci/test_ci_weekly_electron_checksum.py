"""Offline tests for the official Electron checksum fallback (#1284, #1922)."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/cadence-evidence.yml"
CHECKSUM = "a" * 64
ZIP = "electron-v33.0.0-linux-x64.zip"


def _checksum_shell() -> str:
    """Extract the real workflow commands, not a separately maintained imitation."""
    source = WORKFLOW.read_text(encoding="utf-8")
    start = source.index("          at electron-checksums github-electron-releases\n")
    end = source.index("          cache=", start)
    section = source[start:end]
    assert "gh release download" in section
    assert "--repo electron/electron" in section
    assert "--pattern SHASUMS256.txt" in section
    # The binary mirror must never supply the checksum trust root.
    assert "ELECTRON_MIRROR" not in section
    return "\n".join(line[10:] for line in section.splitlines())


def _run(
    curl_mode: str, gh_mode: str, checksum_line: str
) -> tuple[subprocess.CompletedProcess[str], bool, str]:
    if shutil.which("bash") is None or shutil.which("timeout") is None:
        pytest.skip("Weekly checksum shell requires bash and GNU timeout on Linux")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        binary = root / "bin"
        binary.mkdir()
        curl = binary / "curl"
        curl.write_text(
            "#!/bin/sh\n"
            'if [ "$CURL_MODE" != ok ]; then exit 28; fi\n'
            'printf \'%s\\n\' "$CHECKSUM_LINE" > "$RUNNER_TEMP/SHASUMS256.txt"\n',
            encoding="utf-8",
        )
        gh = binary / "gh"
        gh.write_text(
            "#!/bin/sh\n"
            'echo called > "$RUNNER_TEMP/gh-called"\n'
            '[ "$1" = release ] && [ "$2" = download ] '
            '&& [ "$3" = v33.0.0 ] || exit 44\n'
            'if [ "$GH_MODE" != ok ]; then exit 22; fi\n'
            'printf \'%s\\n\' "$CHECKSUM_LINE" > "$RUNNER_TEMP/SHASUMS256.txt"\n',
            encoding="utf-8",
        )
        curl.chmod(0o755)
        gh.chmod(0o755)
        env = {
            **os.environ,
            "PATH": f"{binary}:{os.environ['PATH']}",
            "RUNNER_TEMP": str(root),
            "CURL_MODE": curl_mode,
            "GH_MODE": gh_mode,
            "CHECKSUM_LINE": checksum_line,
        }
        script = (
            "set -euo pipefail\n"
            "at() { :; }\n"
            "version=33.0.0\n"
            f"zip={ZIP}\n"
            "RETRY_ALL=''\n" + _checksum_shell() + "\nprintf 'want=%s\\n' \"$want\"\n"
        )
        result = subprocess.run(
            ["bash", "-c", script],
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        called = (root / "gh-called").exists()
        written = (
            (root / "SHASUMS256.txt").read_text() if (root / "SHASUMS256.txt").exists() else ""
        )
        return result, called, written


def test_official_primary_success_never_uses_fallback() -> None:
    result, called, _ = _run("ok", "fail", f"{CHECKSUM} *{ZIP}")
    assert result.returncode == 0, result.stderr
    assert f"want={CHECKSUM}" in result.stdout
    assert not called


def test_primary_timeout_uses_official_api_asset_and_checks_digest() -> None:
    result, called, written = _run("timeout", "ok", f"{CHECKSUM} *{ZIP}")
    assert result.returncode == 0, result.stderr
    assert called
    assert f"want={CHECKSUM}" in result.stdout
    assert ZIP in written


def test_both_official_paths_fail_closed() -> None:
    result, called, _ = _run("timeout", "fail", f"{CHECKSUM} *{ZIP}")
    assert result.returncode != 0
    assert called


def test_malformed_api_checksum_cannot_qualify() -> None:
    result, called, _ = _run("timeout", "ok", f"invalid *{ZIP}")
    assert result.returncode != 0
    assert called
