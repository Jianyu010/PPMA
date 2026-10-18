# Native Windows local development entry for Claude Code / Codex model backends.
# PPMA's process sandbox has no approved Windows backend yet. Nothing is disabled
# automatically: the owner must explicitly choose the unisolated interim mode.
[CmdletBinding()]
param(
    [ValidateSet("claude-code", "codex")]
    [string]$Provider = "claude-code",
    [ValidateRange(1, 65535)]
    [int]$Port = 8765,
    [switch]$AllowUnsandboxedCli
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    throw "This launcher is for native Windows PowerShell. On Linux/macOS use the normal PPMA command."
}
if (-not $AllowUnsandboxedCli) {
    throw @"
PPMA cannot securely sandbox a native Windows CLI agent yet. A same-user CLI
can access PPMA's owner token and data, even though those values are scrubbed
from the child environment. Nothing has been started.

Only for a trusted local CLI you consciously authorize, rerun with
-AllowUnsandboxedCli. See GitHub issue #466 for the isolation follow-up.
"@
}

$oldPath = $env:Path
$oldSandbox = [Environment]::GetEnvironmentVariable("PPMA_AGENT_SANDBOX", "Process")
try {
    $binaryName = if ($Provider -eq "codex") { "codex" } else { "claude" }
    $statusArgs = if ($Provider -eq "codex") { @("login", "status") } else { @("auth", "status") }

    if (-not (Get-Command -Name "uv" -ErrorAction SilentlyContinue)) {
        throw "uv was not found on PATH. Install uv and open a new PowerShell window."
    }

    # A stale Node/npm claude.ps1 may resolve before the official native Claude
    # install and invoke a deleted node_modules/.../bin/claude.exe (issue #466).
    # Prefer the official binary for *this process and its PPMA children*.
    $nativeClaude = Join-Path $HOME ".local\bin\claude.exe"
    if ($Provider -eq "claude-code" -and (Test-Path -LiteralPath $nativeClaude -PathType Leaf)) {
        $env:Path = "$(Split-Path -Parent $nativeClaude);$env:Path"
        $binary = $nativeClaude
    } else {
        $resolved = Get-Command -Name $binaryName -ErrorAction SilentlyContinue
        if ($null -eq $resolved) {
            $help = if ($Provider -eq "codex") {
                "Install the native Codex CLI: powershell -ExecutionPolicy Bypass -c ""irm https://chatgpt.com/codex/install.ps1 | iex"""
            } else {
                "Install native Claude Code: irm https://claude.ai/install.ps1 | iex"
            }
            throw "$binaryName CLI was not found. $help. Reopen PowerShell and retry."
        }
        # Guard against an alias/function or an empty PowerShell command Source.
    # The CLI preflight must execute a resolved file, never arbitrary shell text.
    if ($resolved.CommandType -notin @("Application", "ExternalScript") -or
        [string]::IsNullOrWhiteSpace($resolved.Source)) {
        throw "$binaryName CLI resolved to an unsupported command. Run Get-Command $binaryName -All and install the native executable."
    }
    $binary = $resolved.Source
    }

    # Login remains with the CLI's own credential store. Never print or forward
    # auth output (which could contain sensitive provider metadata).
    try {
        & $binary @statusArgs *> $null
        $cliExitCode = $LASTEXITCODE
    } catch {
        throw "$binaryName CLI installation cannot launch ($binary). Check 'Get-Command $binaryName -All'. For Claude Code, uninstall the broken global npm package with 'npm uninstall -g @anthropic-ai/claude-code', then use its official Windows installer: irm https://claude.ai/install.ps1 | iex"
    }
    if ($cliExitCode -ne 0) {
        throw "$binaryName CLI auth status failed (exit $cliExitCode). Check '$binaryName --version' and log in with '$binaryName login' (Codex) or '$binaryName auth login' (Claude)."
    }

    Write-Warning "You explicitly allowed an UNSANDBOXED $binary subprocess. Do not use with untrusted CLI tools."
    Write-Host "PPMA will use saved GUI settings; open http://127.0.0.1:$Port/app/ and choose $Provider as Main."
    Write-Host "Save, then Test connection. You may switch CLI models in the GUI without restarting."

    $env:PPMA_AGENT_SANDBOX = "off"
    & uv run --with keyring ppma serve --auth strict --host 127.0.0.1 --port $Port
    if ($LASTEXITCODE -ne 0) {
        throw "PPMA exited with code $LASTEXITCODE. Check the startup traceback and retry."
    }
} finally {
    $env:Path = $oldPath
    if ($null -eq $oldSandbox) {
        Remove-Item Env:\PPMA_AGENT_SANDBOX -ErrorAction SilentlyContinue
    } else {
        $env:PPMA_AGENT_SANDBOX = $oldSandbox
    }
}
