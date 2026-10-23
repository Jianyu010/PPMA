# One-command setup for PPMA's Windows Git & GitHub connector.
# Run from a PPMA checkout: .\scripts\setup-github.ps1 [-Repository PATH]
[CmdletBinding()]
param([string]$Repository = (Get-Location).Path)

$ErrorActionPreference = 'Stop'
$source = Split-Path -Parent $PSScriptRoot
$repoPath = (Resolve-Path -LiteralPath $Repository).Path
$desktopConfig = Join-Path $env:USERPROFILE '.config\ppma\desktop.json'
$ownerTokenPath = Join-Path $env:USERPROFILE '.config\ppma\setup-token'
$port = 8765

function Invoke-Native([string]$File, [string[]]$Arguments) {
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$File failed with exit code $LASTEXITCODE" }
}
function ConvertTo-UvArgumentLine([string[]]$Arguments) {
    ($Arguments | ForEach-Object {
        if ($_ -eq '') { return '""' }
        if ($_ -notmatch '[\s"]') { return $_ }
        $quoted = '"'; $slashes = 0
        foreach ($character in $_.ToCharArray()) {
            if ($character -eq '\') { $slashes++; continue }
            if ($character -eq '"') { $quoted += ('\' * ($slashes * 2 + 1)) + '"'; $slashes = 0; continue }
            $quoted += ('\' * $slashes) + $character; $slashes = 0
        }
        $quoted + ('\' * ($slashes * 2)) + '"'
    }) -join ' '
}
function Invoke-UvCapture([string]$Uv, [string[]]$Arguments) {
    $outFile = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString('N') + '.out')
    $errFile = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString('N') + '.err')
    try {
        $process = Start-Process -FilePath $Uv -ArgumentList (ConvertTo-UvArgumentLine $Arguments) -Wait -PassThru `
            -NoNewWindow -RedirectStandardOutput $outFile -RedirectStandardError $errFile
        if ($process.ExitCode -ne 0) { throw "uv $($Arguments -join ' ') failed (exit $($process.ExitCode))." }
        return [IO.File]::ReadAllText($outFile, [Text.Encoding]::UTF8).Trim()
    } finally { Remove-Item -LiteralPath $outFile,$errFile -Force -ErrorAction SilentlyContinue }
}

Write-Host 'Installing/updating PPMA and its Git & GitHub connector...'
$env:PPMA_SOURCE = $source
$env:PPMA_CONNECTORS = 'code'
$powershell = (Get-Process -Id $PID).Path
Invoke-Native $powershell @('-NoProfile','-ExecutionPolicy','Bypass','-File',(Join-Path $source 'scripts\install.ps1'))
if (-not (Test-Path -LiteralPath $desktopConfig)) { throw 'PPMA desktop config was not created by the installer.' }
$config = Get-Content -LiteralPath $desktopConfig -Raw | ConvertFrom-Json
$port = if ($null -ne $config.port -and [int]$config.port -gt 0) { [int]$config.port } else { 8765 }

$gh = Get-Command gh -ErrorAction SilentlyContinue
if (-not $gh) { throw 'GitHub CLI (gh) is required. Install it, then rerun this script.' }
& $gh.Source auth status --hostname github.com *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host 'Opening GitHub sign-in. Complete the one-time browser authorization to continue.'
    Invoke-Native $gh.Source @('auth','login','--hostname','github.com','--git-protocol','https','--web')
}

$uv = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uv) { $uv = Get-Item (Join-Path $env:USERPROFILE '.local\bin\uv.exe') -ErrorAction SilentlyContinue }
if (-not $uv) { throw 'uv was installed but could not be found.' }
$uvPath = if ($uv -is [IO.FileInfo]) { $uv.FullName } else { $uv.Source }
$toolDir = Invoke-UvCapture $uvPath @('tool','dir')
$connectorPython = Join-Path $toolDir 'ppma-connector-code\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $connectorPython)) { throw "GitHub connector runtime was not installed: $connectorPython" }

# Pipe the token directly from gh to the connector; never place it in arguments, files, or logs.
& $gh.Source auth token --hostname github.com | & $connectorPython -m ppma_code.main --set-token
if ($LASTEXITCODE -ne 0) { throw 'Could not save the GitHub CLI credential in Windows Credential Manager.' }

Write-Host "Configuring GitHub access for $repoPath..."
# Do not use the full --check here: it scans GitHub's issue/PR history, which may fail
# independently of a valid login (rate limits, repository-specific access, transient errors).
Write-Host 'Verifying GitHub credentials with the connector (GET /user only)...'
try {
    Invoke-Native $connectorPython @('-m','ppma_code.main','--check-auth')
} catch {
    throw "The connector could not authenticate to GitHub. Check gh auth status, HTTPS_PROXY, and Windows Credential Manager. $_"
}
Write-Host 'GitHub authentication succeeded. Starting the connector...'
Invoke-Native $connectorPython @('-m','ppma_code.main','--repo',$repoPath,'--no-dialogs','--login','on')

# Ensure the desktop backend is available; the user may link apps later from the desktop UI.
$ready = $false
for ($i = 0; $i -lt 30; $i++) {
    try { Invoke-WebRequest -Uri "http://127.0.0.1:$port/app/" -TimeoutSec 2 -UseBasicParsing | Out-Null; $ready = $true; break }
    catch { Start-Sleep -Seconds 1 }
}
if (-not $ready) {
    Start-Process -FilePath $config.ppma
    for ($i = 0; $i -lt 60; $i++) {
        try { Invoke-WebRequest -Uri "http://127.0.0.1:$port/app/" -TimeoutSec 2 -UseBasicParsing | Out-Null; $ready = $true; break }
        catch { Start-Sleep -Seconds 1 }
    }
}
if (-not $ready) { throw 'PPMA did not start. Open PPMA.exe once, then rerun this setup.' }
# A desktop launched with PPMA_OWNER_TOKEN uses that credential, not setup-token.
# Reuse exactly the owner's configured credential without printing or saving it.
if ($env:PPMA_OWNER_TOKEN) {
    $owner = $env:PPMA_OWNER_TOKEN.Trim()
} elseif (Test-Path -LiteralPath $ownerTokenPath) {
    $owner = (Get-Content -LiteralPath $ownerTokenPath -Raw).Trim()
} else {
    throw 'PPMA owner token is missing; restart PPMA.exe or supply PPMA_OWNER_TOKEN.'
}
if (-not $owner) { throw 'PPMA owner credential is empty; fix it before connecting apps.' }
$headers = @{ Authorization = "Bearer $owner" }

# Link is idempotent. The UI and this setup script share the same local owner-only route.
$linked = Invoke-RestMethod -Uri "http://127.0.0.1:$port/_local/apps" -Headers $headers -TimeoutSec 10
if (-not (@($linked) | Where-Object app_id -eq 'code')) {
    $candidate = $null
    for ($i = 0; $i -lt 30 -and -not $candidate; $i++) {
        try {
            $available = Invoke-RestMethod -Uri "http://127.0.0.1:$port/_local/apps/available" -Headers $headers -TimeoutSec 5
            $candidate = @($available) | Where-Object candidate_id -eq 'code' | Select-Object -First 1
        } catch { }
        if (-not $candidate) { Start-Sleep -Seconds 1 }
    }
    if (-not $candidate) {
        throw 'GitHub authentication worked, but PPMA did not discover the local connector. Check the per-user Task Scheduler/Run-key startup and port 8791, then rerun.'
    }
    $body = @{ candidate_id = 'code' } | ConvertTo-Json -Compress
    Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$port/_local/apps" -Headers $headers -ContentType 'application/json' -Body $body -TimeoutSec 20 | Out-Null
}

$connected = $false
for ($i = 0; $i -lt 20; $i++) {
    $linked = Invoke-RestMethod -Uri "http://127.0.0.1:$port/_local/apps" -Headers $headers -TimeoutSec 10
    $card = @($linked) | Where-Object app_id -eq 'code' | Select-Object -First 1
    if ($card.status -eq 'connected') { $connected = $true; break }
    Start-Sleep -Seconds 1
}
if (-not $connected) {
    $detail = if ($card -and $card.status_detail) { [string]$card.status_detail } else { 'No connected stream reported.' }
    throw "GitHub authentication succeeded but the PPMA app stream is not connected: $detail Check PPMA.exe, loopback port 8791 and the connector login task."
}
Write-Host 'Git & GitHub is connected to PPMA.' -ForegroundColor Green
