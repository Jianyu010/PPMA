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

$binary = if ($Provider -eq "codex") { "codex" } else { "claude" }
$statusArgs = if ($Provider -eq "codex") { @("login", "status") } else { @("auth", "status") }

if (-not (Get-Command -Name "uv" -ErrorAction SilentlyContinue)) {
    throw "uv was not found on PATH. Install uv and open a new PowerShell window."
}
if (-not (Get-Command -Name $binary -ErrorAction SilentlyContinue)) {
    throw "$binary CLI was not found on PATH. Install and authenticate the native Windows CLI first."
}

# Login remains with the CLI's native credential store. The script never asks
# for, prints, or forwards a provider key.
& $binary @statusArgs *> $null
if ($LASTEXITCODE -ne 0) {
    throw "$binary is not logged in. Run '$binary login' (Codex) or '$binary auth login' (Claude), then retry."
}

Write-Warning "You explicitly allowed an UNSANDBOXED $binary subprocess. Do not use with untrusted CLI tools."
Write-Host "PPMA will use saved GUI settings; open http://127.0.0.1:$Port/app/ and choose $Provider as Main."
Write-Host "Save, then Test connection. You may switch CLI models in the GUI without restarting."

$oldSandbox = [Environment]::GetEnvironmentVariable("PPMA_AGENT_SANDBOX", "Process")
try {
    $env:PPMA_AGENT_SANDBOX = "off"
    & uv run --with keyring ppma serve --auth strict --host 127.0.0.1 --port $Port
    if ($LASTEXITCODE -ne 0) {
        throw "PPMA exited with code $LASTEXITCODE. Check the startup traceback and retry."
    }
} finally {
    if ($null -eq $oldSandbox) {
        Remove-Item Env:\PPMA_AGENT_SANDBOX -ErrorAction SilentlyContinue
    } else {
        $env:PPMA_AGENT_SANDBOX = $oldSandbox
    }
}
