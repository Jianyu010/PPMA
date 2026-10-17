# One-step Windows installation of PPMA (#336, part of #284/#283).
# Windows PowerShell 5.1+; not a signed installer. Keeps user settings and data.
# Usage: .\install.ps1   or   .\install.ps1 -Uninstall
# Environment: PPMA_SOURCE, PPMA_REPO, PPMA_REF, PPMA_PORT, PPMA_NO_OPEN.
param([switch]$Uninstall)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$electronVersion = "44.4.5"
$repo = if ($env:PPMA_REPO) { $env:PPMA_REPO } else { "Jianyu010/PPMA" }
$ref = if ($env:PPMA_REF) { $env:PPMA_REF } else { "main" }
$installDir = Join-Path $env:LOCALAPPDATA "Programs\PPMA"
$exe = Join-Path $installDir "PPMA.exe"
$configDir = Join-Path $env:USERPROFILE ".config\ppma"
$configFile = Join-Path $configDir "desktop.json"
$cacheDir = Join-Path $env:LOCALAPPDATA "PPMA\cache"
$shortcutDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"
$shortcutPath = Join-Path $shortcutDir "PPMA.lnk"

function Say([string]$Message) { Write-Host "==> $Message" -ForegroundColor Green }
function Need-Command([string]$Command) {
    if (-not (Get-Command $Command -ErrorAction SilentlyContinue)) {
        throw "$Command is required. For a private repository, install GitHub CLI and run 'gh auth login', or configure Git SSH."
    }
}
function Invoke-Native([string]$Command, [string[]]$Arguments) {
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Command exited $LASTEXITCODE" }
}
function Stop-InstalledApp {
    if (-not (Test-Path -LiteralPath $exe)) { return }
    # Do not kill unrelated programs named PPMA: match this installation's full path.
    Get-CimInstance Win32_Process -Filter "Name='PPMA.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.ExecutablePath -eq $exe } |
        ForEach-Object {
            $shellPid = $_.ProcessId
            # A forced Electron exit will not run its before-quit hook.
            # Stop only this exact shell’s sidecar children, not other PPMA installations.
            Get-CimInstance Win32_Process -Filter "ParentProcessId=$shellPid" -ErrorAction SilentlyContinue |
                ForEach-Object {
                    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
                }
            Stop-Process -Id $shellPid -Force -ErrorAction SilentlyContinue
        }
}
function Find-Uv {
    $command = Get-Command uv -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    $local = Join-Path $env:USERPROFILE ".local\bin\uv.exe"
    if (Test-Path -LiteralPath $local) { return $local }
    return $null
}

if ($env:OS -ne "Windows_NT") { throw "This installer is only for Windows." }

if ($Uninstall) {
    Say "Removing the installed PPMA desktop app"
    Stop-InstalledApp
    if (Test-Path -LiteralPath $installDir) {
        Remove-Item -LiteralPath $installDir -Recurse -Force
    }
    Remove-Item -LiteralPath $shortcutPath -Force -ErrorAction SilentlyContinue
    $uv = Find-Uv
    if ($uv) {
        & $uv tool uninstall ppma | Out-Null
    }
    Say "Uninstalled. Your settings in $configDir and your PPMA data were preserved."
    exit 0
}

$arch = switch ($env:PROCESSOR_ARCHITECTURE.ToUpperInvariant()) {
    "AMD64" { "x64" }
    "ARM64" { "arm64" }
    default { throw "Unsupported Windows CPU architecture: $env:PROCESSOR_ARCHITECTURE" }
}
$port = if ($env:PPMA_PORT) { [int]$env:PPMA_PORT } else { 8765 }
if ($port -lt 1 -or $port -gt 65535) { throw "PPMA_PORT must be in 1..65535." }

$tmp = Join-Path ([IO.Path]::GetTempPath()) ("ppma-install-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
try {
    $uv = Find-Uv
    if (-not $uv) {
        Say "Installing uv (isolated Python tool manager)"
        $env:UV_NO_MODIFY_PATH = "1"
        Invoke-RestMethod -Uri "https://astral.sh/uv/install.ps1" -UseBasicParsing |
            Invoke-Expression
        $uv = Find-Uv
        if (-not $uv) { throw "uv installation failed." }
    }

    if ($env:PPMA_SOURCE) {
        $source = (Resolve-Path -LiteralPath $env:PPMA_SOURCE).Path
        Say "Installing from local PPMA checkout $source"
    } else {
        $source = Join-Path $tmp "ppma"
        Say "Fetching $repo ($ref)"
        Need-Command git
        $fetched = $false
        $gh = Get-Command gh -ErrorAction SilentlyContinue
        if ($gh) {
            & $gh.Source auth status *> $null
            if ($LASTEXITCODE -eq 0) {
                try {
                    Invoke-Native $gh.Source @("repo", "clone", $repo, $source, "--", "--quiet", "--depth", "1", "--branch", $ref)
                    $fetched = $true
                } catch { Remove-Item -LiteralPath $source -Recurse -Force -ErrorAction SilentlyContinue }
            }
        }
        if (-not $fetched) {
            try {
                Invoke-Native git @("clone", "--quiet", "--depth", "1", "--branch", $ref, "https://github.com/$repo.git", $source)
                $fetched = $true
            } catch { Remove-Item -LiteralPath $source -Recurse -Force -ErrorAction SilentlyContinue }
        }
        if (-not $fetched) {
            Invoke-Native git @("clone", "--quiet", "--depth", "1", "--branch", $ref, "git@github.com:$repo.git", $source)
        }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $source "desktop\sidecar.js"))) {
        throw "This checkout has no PPMA desktop shell. Check PPMA_REF."
    }

    Say "Installing PPMA and its isolated Python 3.12"
    Invoke-Native $uv @("tool", "install", "--force", "--python", "3.12", $source)
    $uvBin = (& $uv tool dir --bin | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { throw "Could not locate uv tool binaries." }
    $ppmaExe = Join-Path $uvBin "ppma.exe"
    if (-not (Test-Path -LiteralPath $ppmaExe)) { throw "ppma.exe was not installed: $ppmaExe" }

    $zipName = "electron-v$electronVersion-win32-$arch.zip"
    $release = "https://github.com/electron/electron/releases/download/v$electronVersion"
    New-Item -ItemType Directory -Force -Path $cacheDir | Out-Null
    $checksumFile = Join-Path $tmp "SHASUMS256.txt"
    Invoke-WebRequest -UseBasicParsing -Uri "$release/SHASUMS256.txt" -OutFile $checksumFile
    $sums = [IO.File]::ReadAllText($checksumFile)
    $pattern = "(?m)^([0-9a-fA-F]{64})\s+\*?" + [regex]::Escape($zipName) + "\s*$"
    $match = [regex]::Match($sums, $pattern)
    if (-not $match.Success) { throw "Electron checksum not found for $zipName" }
    $expected = $match.Groups[1].Value.ToLowerInvariant()
    $archive = Join-Path $cacheDir $zipName
    if (-not (Test-Path -LiteralPath $archive)) {
        Say "Downloading Electron $electronVersion for $arch"
        Invoke-WebRequest -UseBasicParsing -Uri "$release/$zipName" -OutFile $archive
    }
    # Even cached archives must match the upstream checksum.
    $actual = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $expected) {
        Remove-Item -LiteralPath $archive -Force -ErrorAction SilentlyContinue
        throw "Electron checksum mismatch for $zipName; retry the installer."
    }

    Say "Installing PPMA desktop runtime"
    $expanded = Join-Path $tmp "electron"
    Expand-Archive -LiteralPath $archive -DestinationPath $expanded -Force
    $resources = Join-Path $expanded "resources"
    $defaultAsar = Join-Path $resources "default_app.asar"
    Remove-Item -LiteralPath $defaultAsar -Force -ErrorAction SilentlyContinue
    $appDir = Join-Path $resources "app"
    New-Item -ItemType Directory -Force -Path $appDir | Out-Null
    foreach ($file in @(
        "package.json", "main.js", "preload.js", "sidecar.js",
        "trayTemplate.png", "trayTemplate@2x.png"
    )) {
        Copy-Item -LiteralPath (Join-Path $source "desktop\$file") -Destination $appDir
    }
    $electronExe = Join-Path $expanded "electron.exe"
    if (-not (Test-Path -LiteralPath $electronExe)) { throw "Electron executable is absent." }
    Rename-Item -LiteralPath $electronExe -NewName "PPMA.exe"
    Stop-InstalledApp
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $installDir) | Out-Null
    if (Test-Path -LiteralPath $installDir) {
        Remove-Item -LiteralPath $installDir -Recurse -Force
    }
    Move-Item -LiteralPath $expanded -Destination $installDir

    # A Windows .ico can contain one PNG-backed 256x256 entry.
    Add-Type -AssemblyName System.Drawing
    $image = [System.Drawing.Image]::FromFile((Join-Path $source "desktop\icon.png"))
    $bitmap = [System.Drawing.Bitmap]::new(256, 256)
    $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
    $buffer = New-Object System.IO.MemoryStream
    try {
        $graphics.DrawImage($image, 0, 0, 256, 256)
        $bitmap.Save($buffer, [System.Drawing.Imaging.ImageFormat]::Png)
        $writer = [IO.BinaryWriter]::new([IO.File]::Create((Join-Path $installDir "PPMA.ico")))
        try {
            $writer.Write([uint16]0); $writer.Write([uint16]1); $writer.Write([uint16]1)
            $writer.Write([byte]0); $writer.Write([byte]0)
            $writer.Write([byte]0); $writer.Write([byte]0)
            $writer.Write([uint16]1); $writer.Write([uint16]32)
            $writer.Write([uint32]$buffer.Length); $writer.Write([uint32]22)
            $writer.Write($buffer.ToArray())
        } finally { $writer.Dispose() }
    } finally {
        $buffer.Dispose(); $graphics.Dispose(); $bitmap.Dispose(); $image.Dispose()
    }

    New-Item -ItemType Directory -Force -Path $shortcutDir | Out-Null
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($shortcutPath)
    $shortcut.TargetPath = $exe
    $shortcut.WorkingDirectory = $installDir
    $shortcut.IconLocation = Join-Path $installDir "PPMA.ico"
    $shortcut.Description = "Persistent Proactive Management Agent"
    $shortcut.Save()

    New-Item -ItemType Directory -Force -Path $configDir | Out-Null
    $settings = @{}
    if (Test-Path -LiteralPath $configFile) {
        # Do not discard unknown future keys or reset an already chosen auth/agent.
        $old = Get-Content -LiteralPath $configFile -Raw | ConvertFrom-Json
        foreach ($property in $old.PSObject.Properties) {
            $settings[$property.Name] = $property.Value
        }
        if (-not $settings.ContainsKey("auth")) { $settings["auth"] = "dev" }
    }
    if (-not $settings.ContainsKey("auth")) { $settings["auth"] = "strict" }
    if (-not $settings.ContainsKey("agent")) {
        $hasClaude = [bool](Get-Command claude -ErrorAction SilentlyContinue)
        $settings["agent"] = if ($hasClaude) { "claude-code" } else { "fake" }
    }
    if ($env:PPMA_PORT -or -not $settings.ContainsKey("port")) {
        $settings["port"] = $port
    }
    $settings["ppma"] = $ppmaExe
    $null = $settings.Remove("profile")
    $json = $settings | ConvertTo-Json -Depth 8
    # Windows PowerShell's Set-Content UTF8 emits a BOM: avoid it for Node JSON.parse.
    [IO.File]::WriteAllText($configFile, $json + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))

    Say "PPMA is installed. Open 'PPMA' from your Windows Start menu."
    Write-Host "Config: $configFile"
    Write-Host "Uninstall with .\install.ps1 -Uninstall (keeps your settings and data)"
    if ($env:PPMA_NO_OPEN -ne "1") { Start-Process -FilePath $exe }
} finally {
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
}
