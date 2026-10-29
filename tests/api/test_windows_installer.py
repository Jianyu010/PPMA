"""Guard the native Windows desktop installer contract (#336)."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
INSTALLER = REPO / "scripts" / "install.ps1"
CONNECTOR_INSTALLER = REPO / "scripts" / "install-connectors.ps1"
MAIN = REPO / "desktop" / "main.js"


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
    assert "install-connectors.ps1" in script


def test_windows_installer_can_install_or_upgrade_the_standalone_code_connector() -> None:
    script = CONNECTOR_INSTALLER.read_text(encoding="utf-8")
    assert "$env:PPMA_CONNECTORS" in script
    assert "ppma-connector-code" in (
        CONNECTOR_INSTALLER.parent.parent / "connectors" / "code" / "pyproject.toml"
    ).read_text(encoding="utf-8")
    assert "ppma-code.exe" in script
    assert "@('--login','refresh')" in script


def test_windows_connector_installer_only_fails_for_a_requested_connector() -> None:
    """An unrequested connector's failed upgrade warns instead of aborting the PPMA install;
    a requested one is still reported (#1000 review F30)."""
    script = CONNECTOR_INSTALLER.read_text(encoding="utf-8")
    assert "$failed += 'obsidian'" in script
    assert "$failed += 'code'" in script
    assert "$unmet = @($failed | Where-Object { $_ -in $requested })" in script
    assert "The requested connector(s) could not be installed" in script
    assert script.count("Write-Warning") >= 2
    # The caller must rely on that throw, not on a $LASTEXITCODE that a swallowed native
    # failure leaves behind (#1000 review F30).
    stale = "$LASTEXITCODE -ne 0) { throw 'The standalone connector installer failed."
    assert stale not in INSTALLER.read_text(encoding="utf-8")


def test_windows_uninstall_keeps_owner_settings_and_data() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    uninstall = script.split("if ($Uninstall) {", maxsplit=1)[1].split(
        "$sourceDir = $null", maxsplit=1
    )[0]
    assert "Remove-Item -LiteralPath $ProgramDir" in uninstall
    assert "Remove-Item -LiteralPath $CacheDir" in uninstall
    assert "Remove-Item -LiteralPath $StartMenu,$DesktopShortcut" in uninstall
    assert "$ConfigDir" in uninstall
    assert "kept" in uninstall
    assert "$ConfigDir" not in " ".join(
        line for line in uninstall.splitlines() if "Remove-Item" in line
    )


def test_windows_installer_waits_for_app_and_backend_before_replacing_them() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    assert "function Stop-InstalledPpma" in script
    assert "-ArgumentList '--quit'" in script
    assert "Wait-ExecutableExit $appExe 12" in script
    assert "System32\\taskkill.exe" in script
    assert "/T /F" in script
    assert "Wait-ExecutableExit $backend 10" in script
    assert "Stop-InstalledPpma" in script.split("$sourceDir = $null", maxsplit=1)[1]


def test_uv_bootstrap_is_pinned_and_checksum_verified() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    assert "$UvVersion = '0.13.1'" in script
    assert "Get-FileHash -Algorithm SHA256 -LiteralPath $uvZip" in script
    assert "3b2661a463a5baea7f5076ea2b25ab71d77f36a6c0d809e5350651792f80a672" in script
    assert "ec7846a5939b4654afee24f2d82bf6fde71bd7a6952d7748f1135ab301dd0a49" in script


def test_installer_matches_wheels_with_powershell_wildcards() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    assert "-Filter 'ppma-*.whl'" in script
    assert "Where-Object { $_.Name -match '^ppma-[0-9]' }" in script
    assert "ppma-[0-9]*.whl" not in script


def test_installer_uses_native_architecture_for_uv_and_electron() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    assert "$arch = if ($env:PROCESSOR_ARCHITEW6432)" in script
    assert "switch -Regex ($arch)" in script
    assert "$env:PROCESSOR_ARCHITECTURE)" not in script


def test_installer_fallback_checks_process_before_reporting_kill_failure() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    assert "function Stop-ProcessTree" in script
    assert "if ($LASTEXITCODE -ne 0 -and (Get-Process -Id $process.ProcessId" in script
    assert "Stop-ProcessTree (Get-RunningProcessesAtPath $appExe) 'PPMA'" in script
    assert "Stop-ProcessTree (Get-RunningProcessesAtPath $backend) 'PPMA backend'" in script


def test_uninstall_skips_uv_tool_when_ppma_is_already_removed() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    uninstall = script.split("if ($Uninstall) {", maxsplit=1)[1].split(
        "$sourceDir = $null", maxsplit=1
    )[0]
    assert "Test-Path (Join-Path $toolDir 'ppma')" in uninstall


def test_installer_decodes_uv_paths_as_utf8_for_unicode_windows_profiles() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    assert "function Invoke-UvCapture" in script
    assert "-RedirectStandardOutput $outputPath" in script
    assert "[IO.File]::ReadAllText($outputPath, [Text.Encoding]::UTF8).Trim()" in script
    assert "Invoke-UvCapture -UvExecutable $uv -Arguments @('tool','dir')" in script
    assert "Invoke-UvCapture -UvExecutable $uv -Arguments @('tool','dir','--bin')" in script
    assert "$toolBin = & $uv tool dir --bin" not in script


def test_installer_quotes_captured_arguments_for_uv() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    # Start-Process joins -ArgumentList with spaces and quotes nothing, so a path with a space
    # would reach uv split in two. The helper quotes the line itself.
    assert "function ConvertTo-UvArgumentLine" in script
    assert "$argumentLine = ConvertTo-UvArgumentLine $Arguments" in script
    assert "-ArgumentList $argumentLine" in script
    assert "-ArgumentList $Arguments" not in script
    # An empty element must become "" rather than a bare token the target's parser drops.
    assert "if ($_ -eq '') { return '\"\"' }" in script


def test_windows_tray_update_uses_the_bundled_powershell_installer() -> None:
    main = MAIN.read_text(encoding="utf-8")
    assert 'process.platform !== "win32" && {' not in main
    assert 'process.platform === "win32" ? "powershell.exe" : "/bin/sh"' in main
    assert 'fs.mkdtempSync(path.join(os.tmpdir(), "ppma-update-"))' in main
    assert "fs.copyFileSync(INSTALLER, updateInstaller)" in main
    assert "cwd: updateDir || undefined" in main
    assert "cleanUpdateDir();" in main
    assert "windowsHide: true" in main
    assert 'if (process.argv.includes("--quit")) {' in main


def test_windows_installers_parse_with_powershell() -> None:
    powershell = shutil.which("pwsh") or shutil.which("powershell")
    if powershell is None:
        return
    for installer in (INSTALLER, CONNECTOR_INSTALLER):
        parse_command = "; ".join(
            (
                "$tokens=$null; $errors=$null",
                "[System.Management.Automation.Language.Parser]::ParseFile('"
                + str(installer).replace("'", "''")
                + "',[ref]$tokens,[ref]$errors) | Out-Null",
                "if ($errors.Count) { exit 1 }",
            )
        )
        result = subprocess.run(
            [powershell, "-NoProfile", "-Command", parse_command],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr


def test_windows_installer_always_removes_temporary_work_directory() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    assert "} finally {\n    Remove-Item -LiteralPath $workDir" in script
    assert "if (-not $env:PPMA_SOURCE) { Remove-Item -LiteralPath $workDir" not in script


def test_windows_stable_means_x_y_0_and_nightly_takes_any_version_tag() -> None:
    """ADR-0021 Amendment 14: a ``ppma-vX.Y.Z`` tag with ``Z > 0`` is a nightly, never stable."""
    script = INSTALLER.read_text(encoding="utf-8")
    found = re.search(
        r"\$pattern = if \(\$channel -eq 'nightly'\) \{ '([^']+)' \} else \{ '([^']+)' \}", script
    )
    assert found is not None
    nightly, stable = (re.compile(p) for p in found.groups())
    tags = ["ppma-v0.1.0", "ppma-v0.1.3", "ppma-v0.2.0", "ppma-v0.2.0-rc1", "contracts-v0.4.0"]
    assert [t for t in tags if stable.match(t)] == ["ppma-v0.1.0", "ppma-v0.2.0"]
    assert [t for t in tags if nightly.match(t)] == ["ppma-v0.1.0", "ppma-v0.1.3", "ppma-v0.2.0"]
    assert "(stable, nightly or main)" in script
    # Amendment 19: the nightly channel is the default, as in install.sh.
    assert "if ($env:PPMA_CHANNEL) { $env:PPMA_CHANNEL } else { 'nightly' }" in script


def test_windows_installer_records_the_build_version_not_the_floor() -> None:
    """#1315: the recorded version is the build version (ADR-0021 Amendments 14 and 15), asked of
    the same module ``install.sh`` asks, so a nightly install never reads as the last stable."""
    script = INSTALLER.read_text(encoding="utf-8")
    assert "'python','-I',$versionScript,'--source',$SourceDir" in script
    assert "'--repo',$Repo" in script
    assert "'--commit',$Commit" in script
    assert "'--ref',$Ref" in script
    # History out of reach reads ``<floor>+unknown``, as in install.sh, never the bare floor.
    assert '"$floor+unknown"' in script
    assert "'0.0.0+unknown'" in script
    assert "couldn't read $Repo's history" in script
    # A tag is its own version: through version.py's ``resolve`` first, and as the fallback when
    # that module cannot run — a tag older than it (the current stable) has none (#1559 F1).
    body = script.split("function Get-BuildVersion", 1)[1].split("\n}\n", 1)[0]
    assert "TAG_PREFIX" not in body  # the module holds the format, not a second list here
    assert (
        "if ($Ref -match '^ppma-v([0-9]+\\.[0-9]+\\.[0-9]+)$') { $version = $Matches[1] }" in body
    )
    assert body.index("'--ref',$Ref") < body.index("$Ref -match") < body.index("$floor+unknown")
    # The floor the fallback names is [project]'s alone (#1269 F4).
    assert "versionLine = Select-String" not in script


def test_windows_installer_writes_the_record_build_version_reads() -> None:
    """#1315: ``build_version()``, the tray, ``/_local/status``, provenance, the manifests and the
    bridge (#543) all read ``<tool env>/share/ppma/install.json``; Windows wrote only
    ``desktop.json``, so every one of them fell through to ``<floor>+unknown``."""
    script = INSTALLER.read_text(encoding="utf-8")
    assert "$shareDir = Join-Path $toolDir 'ppma\\share\\ppma'" in script
    assert "(Join-Path $shareDir 'install.json')" in script
    assert (
        "channel=$install.Channel; ref=$recordedRef; version=$version; commit=$recordedCommit"
        in script
    )
    # desktop.json names the same commit and version, so the tray and build_version() agree.
    assert "commit=$recordedCommit; version=$version; source=$sourceRecord" in script


def test_windows_installer_reads_the_floor_only_from_the_project_table(tmp_path: Path) -> None:
    """#1269 F4, for the Windows fallback: another table's ``version`` is not the project's."""
    powershell = shutil.which("pwsh") or shutil.which("powershell")
    if powershell is None:
        return
    script = INSTALLER.read_text(encoding="utf-8")
    function = re.search(r"function Get-ProjectFloor[\s\S]*?\n}\n", script)
    assert function is not None
    pyproject = tmp_path / "pyproject.toml"
    tool_table = '[tool.x]\nversion = "9.9.9"\n'
    project_table = '[project]\nname = "ppma"\nversion = "0.1.0"\n'

    def floor(body: str) -> str:
        pyproject.write_text(body, encoding="utf-8")
        result = subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-Command",
                function.group(0) + f"Get-ProjectFloor '{pyproject!s}'",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    assert floor(tool_table + "\n" + project_table) == "0.1.0"
    assert floor(project_table + "\n" + tool_table) == "0.1.0"
    assert floor(tool_table + '\n[project]\nname = "ppma"\n') == ""
    assert floor('[project]\nname = "ppma"\ndynamic = ["version"]\n') == ""


def test_windows_installer_reads_a_tag_version_when_the_module_cannot_run(
    tmp_path: Path,
) -> None:
    """#1559 F1: a ``ppma-vX.Y.Z`` tag is that version without asking anyone (ADR-0021 Amendment
    13 point 5), and a tag older than ``version.py`` — the current stable — has no module to run.
    Without the fallback the default Windows stable install records ``<floor>+unknown``."""
    powershell = shutil.which("pwsh") or shutil.which("powershell")
    if powershell is None:
        return
    script = INSTALLER.read_text(encoding="utf-8")
    floor = re.search(r"function Get-ProjectFloor[\s\S]*?\n}\n", script)
    build = re.search(r"function Get-BuildVersion[\s\S]*?\n}\n", script)
    assert floor is not None
    assert build is not None
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "ppma"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    # No version.py in the source, and uv unusable: exactly a tag from before the module.
    stub = "function Invoke-UvCapture { throw 'no uv' }\nfunction Write-WarningLine { }"

    def recorded(ref: str) -> str:
        command = "\n".join(
            (
                stub,
                floor.group(0),
                build.group(0),
                f"Get-BuildVersion -UvExecutable 'uv' -Python '3.12' "
                f"-SourceDir '{tmp_path!s}' -Repo 'o/r' -Commit '' -Ref '{ref}'",
            )
        )
        result = subprocess.run(
            [powershell, "-NoProfile", "-Command", command],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    assert recorded("ppma-v0.1.0") == "0.1.0"
    assert recorded("ppma-v0.2.10") == "0.2.10"
    assert recorded("main") == "0.1.0+unknown"
    assert recorded("ppma-v0.2.0-rc1") == "0.1.0+unknown"
    (tmp_path / "pyproject.toml").unlink()
    assert recorded("main") == "0.0.0+unknown"
