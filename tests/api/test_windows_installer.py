"""Guard the native Windows desktop installer contract (#336)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
INSTALLER = REPO / "scripts" / "install.ps1"


def test_windows_installer_builds_a_native_electron_app() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    assert "electron-v$ElectronVersion-win32-$electronArch.zip" in script
    assert "Get-FileHash -Algorithm SHA256" in script
    assert (
        "Rename-Item -LiteralPath (Join-Path $ProgramDir 'electron.exe') -NewName 'PPMA.exe'"
        in script
    )
    assert "New-Shortcut $StartMenu" in script
    assert "New-Shortcut $DesktopShortcut" in script
    assert "desktop\\*.js" in script
    assert "$resources 'app'" in script


def test_windows_uninstall_keeps_owner_settings_and_data() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    uninstall = script.split("if ($Uninstall) {", maxsplit=1)[1].split(
        "$sourceDir = $null", maxsplit=1
    )[0]
    assert "Remove-Item -LiteralPath $ProgramDir" in uninstall
    assert "Remove-Item -LiteralPath $StartMenu,$DesktopShortcut" in uninstall
    assert "$ConfigDir" in uninstall
    assert "kept" in uninstall
    assert "$ConfigDir" not in " ".join(
        line for line in uninstall.splitlines() if "Remove-Item" in line
    )


def test_windows_installer_parses_with_powershell() -> None:
    powershell = shutil.which("pwsh") or shutil.which("powershell")
    if powershell is None:
        return
    parse_command = "; ".join(
        (
            "$tokens=$null; $errors=$null",
            "[System.Management.Automation.Language.Parser]::ParseFile('"
            + str(INSTALLER).replace("'", "''")
            + "',[ref]$tokens,[ref]$errors) | Out-Null",
            "if ($errors.Count) { exit 1 }",
        )
    )
    result = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-Command",
            parse_command,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
