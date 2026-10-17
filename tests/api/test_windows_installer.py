"""Safety and packaging checks for the Windows setup slice of #283/#336.

The PowerShell parser runs when installed; actual installation still requires a
clean Windows machine and must never execute in PR CI.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
INSTALLER = ROOT / "scripts" / "install.ps1"
DESKTOP = ROOT / "desktop"


def test_windows_installer_verifies_download_and_keeps_user_data() -> None:
    source = INSTALLER.read_text(encoding="utf-8")
    assert 'electronVersion = "44.4.5"' in source
    assert "SHASUMS256.txt" in source
    assert "Get-FileHash" in source
    assert "checksum mismatch" in source
    assert "win32-$arch.zip" in source
    assert 'Programs\\PPMA' in source
    assert 'PPMA.lnk' in source
    assert 'ppma.exe' in source
    assert "uv tool" in source or '@("tool", "install"' in source
    assert '[Text.UTF8Encoding]::new($false)' in source
    assert 'Remove-Item -LiteralPath $configFile' not in source
    assert 'Remove-Item -LiteralPath $configDir' not in source


def test_windows_installer_copies_all_required_electron_files() -> None:
    installer = INSTALLER.read_text(encoding="utf-8")
    for file in (
        "package.json",
        "main.js",
        "preload.js",
        "sidecar.js",
        "trayTemplate.png",
        "trayTemplate@2x.png",
    ):
        assert (DESKTOP / file).is_file(), file
        assert f'"{file}"' in installer, file
    path_code = (DESKTOP / "sidecar.js").read_text(encoding="utf-8")
    assert ".split(path.delimiter)" in path_code
    assert ".join(path.delimiter)" in path_code


def test_windows_installer_is_valid_powershell() -> None:
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if shell is None:
        pytest.skip("PowerShell parser not installed on this host")
    script = (
        "$tokens=$null; $errs=$null; "
        "[void][System.Management.Automation.Language.Parser]::ParseFile("
        "$args[0], [ref]$tokens, [ref]$errs); "
        "if ($errs.Count) { $errs | ForEach-Object { Write-Error $_ }; exit 1 }"
    )
    result = subprocess.run(
        [shell, "-NoProfile", "-Command", script, str(INSTALLER)],
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
