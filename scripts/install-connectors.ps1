# Install requested or already-installed standalone PPMA connectors on Windows (#851).
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$SourceDir,
    [Parameter(Mandatory)][string]$WheelDir,
    [Parameter(Mandatory)][string]$UvExecutable,
    [Parameter(Mandatory)][string]$ToolBin
)

$ErrorActionPreference = 'Stop'

function Invoke-Native([string]$File, [string[]]$Arguments) {
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$File failed with exit code $LASTEXITCODE" }
}

$codeExe = Join-Path $ToolBin 'ppma-code.exe'
$codeDir = Join-Path $SourceDir 'connectors\code'
$taskName = "PPMA Git and GitHub - $env:USERNAME"

$requested = @($env:PPMA_CONNECTORS -split '[,;\s]+' | Where-Object { $_ })
$installed = Test-Path $codeExe
# A connector that fails only warns, like scripts/install-connectors.sh: an incidental upgrade
# of a connector nobody asked for must not abort the PPMA install (#1000 review F30). The
# requested ones are reported together at the end.
$failed = @()

# Obsidian is a manual-start, read-only sensor: install the tool when requested or already
# present, but never create a login task because the vault paths must be explicitly supplied.
$obsidianExe = Join-Path $ToolBin 'ppma-obsidian.exe'
$obsidianDir = Join-Path $SourceDir 'connectors\obsidian'
$obsidianInstalled = Test-Path $obsidianExe
if ($obsidianInstalled -or 'obsidian' -in $requested) {
    $obsidianTemp = Join-Path ([IO.Path]::GetTempPath()) ("ppma-obsidian-wheel-" + [guid]::NewGuid().ToString('N'))
    try {
        if (-not (Test-Path (Join-Path $obsidianDir 'pyproject.toml'))) {
            throw "The Obsidian connector source was not found: $obsidianDir"
        }
        New-Item -ItemType Directory -Path $obsidianTemp | Out-Null
        Invoke-Native $UvExecutable @('build','--quiet','--wheel','--python','3.12','--out-dir',$obsidianTemp,$obsidianDir)
        $contractFile = Get-ChildItem $WheelDir -Filter 'ppma_contracts-*.whl' | Select-Object -First 1
        $bridgeFile = Get-ChildItem $WheelDir -Filter 'ppma_bridge-*.whl' | Select-Object -First 1
        $connectorFile = Get-ChildItem $obsidianTemp -Filter 'ppma_connector_obsidian-*.whl' | Select-Object -First 1
        $contractWheel = if ($contractFile) { $contractFile.FullName } else { $null }
        $bridgeWheel = if ($bridgeFile) { $bridgeFile.FullName } else { $null }
        $connectorWheel = if ($connectorFile) { $connectorFile.FullName } else { $null }
        if (-not $contractWheel -or -not $bridgeWheel -or -not $connectorWheel) {
            throw 'Could not build the Obsidian connector or locate its PPMA dependencies.'
        }
        Invoke-Native $UvExecutable @('tool','install','--force','--python','3.12','--with',$contractWheel,'--with',$bridgeWheel,$connectorWheel)
        Write-Host 'Obsidian connector installed. Start it with ppma-obsidian --vault PATH; excerpts stay off unless --include-excerpts is passed.'
    } catch {
        Write-Warning "The Obsidian connector could not be installed: $_"
        $failed += 'obsidian'
    } finally {
        Remove-Item -LiteralPath $obsidianTemp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

if ($installed -or 'code' -in $requested) {
    $tempWheelDir = Join-Path ([IO.Path]::GetTempPath()) ("ppma-code-wheel-" + [guid]::NewGuid().ToString('N'))
    try {
        $schtasks = Join-Path $env:WINDIR 'System32\schtasks.exe'
        $taskWasInstalled = $false
        # A missing/disabled scheduler must not prevent installation. ppma_code.windows_login
        # already falls back to HKCU's Run key when Scheduled Tasks cannot be registered.
        if (Test-Path -LiteralPath $schtasks) {
            # A missing task is the normal first-install case. Invoke schtasks through cmd so
            # localized stderr is ordinary process output (not a PowerShell terminating error).
            $null = & $env:ComSpec /d /c "`"$schtasks`" /Query /TN `"$taskName`" 2>nul"
            $taskWasInstalled = $LASTEXITCODE -eq 0
            if ($taskWasInstalled) { & $schtasks /End /TN $taskName 2>$null | Out-Null }
        }

        New-Item -ItemType Directory -Path $tempWheelDir | Out-Null
        Invoke-Native $UvExecutable @('build','--quiet','--wheel','--python','3.12','--out-dir',$tempWheelDir,$codeDir)
        $contractFile = Get-ChildItem $WheelDir -Filter 'ppma_contracts-*.whl' | Select-Object -First 1
        $bridgeFile = Get-ChildItem $WheelDir -Filter 'ppma_bridge-*.whl' | Select-Object -First 1
        $connectorFile = Get-ChildItem $tempWheelDir -Filter 'ppma_connector_code-*.whl' | Select-Object -First 1
        $contractWheel = if ($contractFile) { $contractFile.FullName } else { $null }
        $bridgeWheel = if ($bridgeFile) { $bridgeFile.FullName } else { $null }
        $connectorWheel = if ($connectorFile) { $connectorFile.FullName } else { $null }
        if (-not $contractWheel -or -not $bridgeWheel -or -not $connectorWheel) {
            throw 'Could not build the code connector or locate its PPMA dependencies.'
        }
        Invoke-Native $UvExecutable @('tool','install','--force','--python','3.12','--with',$contractWheel,'--with',$bridgeWheel,$connectorWheel)

        if ($taskWasInstalled) {
            Invoke-Native $codeExe @('--login','refresh')
        } else {
            Write-Host 'Git & GitHub connector installed. Configure it with ppma-code --set-token and --repo PATH.'
            Write-Host 'Set PPMA_CONNECTORS=code before the next PPMA install to upgrade this connector with PPMA.'
        }
    } catch {
        Write-Warning "The code connector could not be installed: $_"
        $failed += 'code'
    } finally {
        Remove-Item -LiteralPath $tempWheelDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

$unmet = @($failed | Where-Object { $_ -in $requested })
if ($unmet) {
    throw "The requested connector(s) could not be installed: $($unmet -join ', ')"
}
