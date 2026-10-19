# Install the PPMA desktop app on native Windows, mirroring install.sh (#336).
# From a checkout: .\scripts\install.ps1 -Source .
# Without -Source, fetch PPMA_REPO / PPMA_REF (private repositories need gh auth or SSH).
[CmdletBinding()]
param(
    [string] $Source = $env:PPMA_SOURCE,
    [string] $Repo = $(if ($env:PPMA_REPO) { $env:PPMA_REPO } else { "Jianyu010/PPMA" }),
    [string] $Ref = $(if ($env:PPMA_REF) { $env:PPMA_REF } else { "main" }),
    [int] $Port = $(if ($env:PPMA_PORT) { [int] $env:PPMA_PORT } else { 8765 }),
    [switch] $NoOpen,
    [switch] $Uninstall
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    throw "This installer runs on native Windows only."
}
if ($Port -lt 1 -or $Port -gt 65535) { throw "Port must be between 1 and 65535." }

$electronVersion = "44.4.5"
$userDir = [Environment]::GetFolderPath("UserProfile")
$programsDir = Join-Path $env:LOCALAPPDATA "Programs"
$installDir = Join-Path $programsDir "PPMA"
$configDir = Join-Path $userDir ".config\ppma"
$configFile = Join-Path $configDir "desktop.json"
$cacheDir = Join-Path $env:LOCALAPPDATA "ppma\cache"
$startMenuDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"
$startShortcut = Join-Path $startMenuDir "PPMA.lnk"
$desktopShortcut = Join-Path ([Environment]::GetFolderPath("Desktop")) "PPMA.lnk"

function Assert-Within([string] $candidate, [string] $parent) {
    $full = [IO.Path]::GetFullPath($candidate).TrimEnd('\')
    $root = [IO.Path]::GetFullPath($parent).TrimEnd('\')
    if (-not $full.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to operate outside $root : $full"
    }
}

function Remove-SafeTree([string] $candidate, [string] $parent) {
    Assert-Within $candidate $parent
    if (Test-Path -LiteralPath $candidate) {
        Remove-Item -LiteralPath $candidate -Recurse -Force
    }
}

function Assert-AppClosed {
    $wanted = [IO.Path]::GetFullPath((Join-Path $installDir "PPMA.exe"))
    foreach ($process in (Get-CimInstance Win32_Process -Filter "Name = 'PPMA.exe'" -ErrorAction SilentlyContinue)) {
        if ($process.ExecutablePath -and
            [IO.Path]::GetFullPath($process.ExecutablePath).Equals(
                $wanted, [StringComparison]::OrdinalIgnoreCase)) {
            throw "PPMA is running. Choose Quit PPMA from its tray menu, then retry."
        }
    }
}

function New-Shortcut([string] $shortcutPath, [string] $targetPath, [string] $iconPath) {
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($shortcutPath)
    $shortcut.TargetPath = $targetPath
    $shortcut.WorkingDirectory = Split-Path -Parent $targetPath
    $shortcut.IconLocation = "$iconPath,0"
    $shortcut.Description = "Persistent Proactive Management Agent"
    $shortcut.Save()
}

function Write-Icon([string] $pngPath, [string] $icoPath) {
    Add-Type -AssemblyName System.Drawing
    $source = [System.Drawing.Image]::FromFile($pngPath)
    try {
        $bitmap = New-Object System.Drawing.Bitmap($source, 256, 256)
        try {
            $memory = New-Object System.IO.MemoryStream
            try {
                $bitmap.Save($memory, [System.Drawing.Imaging.ImageFormat]::Png)
                $bytes = $memory.ToArray()
                $stream = [IO.File]::Create($icoPath)
                try {
                    $writer = New-Object IO.BinaryWriter($stream)
                    $writer.Write([uint16] 0)  # reserved
                    $writer.Write([uint16] 1)  # icon
                    $writer.Write([uint16] 1)  # one 256 px image
                    $writer.Write([byte] 0)   # 0 means 256
                    $writer.Write([byte] 0)
                    $writer.Write([byte] 0)
                    $writer.Write([byte] 0)
                    $writer.Write([uint16] 1)
                    $writer.Write([uint16] 32)
                    $writer.Write([uint32] $bytes.Length)
                    $writer.Write([uint32] 22)
                    $writer.Write($bytes)
                    $writer.Flush()
                } finally { $stream.Dispose() }
            } finally { $memory.Dispose() }
        } finally { $bitmap.Dispose() }
    } finally { $source.Dispose() }
}

function Find-Wheel([string] $directory, [string] $pattern) {
    $matches = @(Get-ChildItem -LiteralPath $directory -Filter $pattern -File)
    if ($matches.Count -ne 1) { throw "Expected exactly one $pattern in $directory" }
    return $matches[0].FullName
}

if ($Uninstall) {
    Assert-AppClosed
    Remove-Item -LiteralPath $startShortcut, $desktopShortcut -Force -ErrorAction SilentlyContinue
    Remove-SafeTree $installDir $programsDir
    $uvFound = Get-Command uv -ErrorAction SilentlyContinue
    if ($uvFound) { & $uvFound.Source tool uninstall ppma | Out-Null }
    if (Test-Path -LiteralPath $configFile) { Remove-Item -LiteralPath $configFile -Force }
    Write-Host "PPMA app removed. Personal data and setup token were kept."
    return
}

Assert-AppClosed
$uvFound = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uvFound) {
    Write-Host "Installing uv..."
    $installer = Invoke-RestMethod "https://astral.sh/uv/install.ps1"
    Invoke-Expression $installer
    $uvFound = Get-Command uv -ErrorAction SilentlyContinue
    if (-not $uvFound) {
        $candidate = Join-Path $userDir ".local\bin\uv.exe"
        if (Test-Path -LiteralPath $candidate) { $uvFound = Get-Item -LiteralPath $candidate }
    }
}
if (-not $uvFound) { throw "uv was not installed. Install uv and retry." }
$uv = if ($uvFound -is [IO.FileInfo]) { $uvFound.FullName } else { $uvFound.Source }

$tempParent = [IO.Path]::GetTempPath().TrimEnd('\')
$workDir = Join-Path $tempParent ("ppma-install-" + [guid]::NewGuid().ToString("N"))
Assert-Within $workDir $tempParent
New-Item -ItemType Directory -Path $workDir | Out-Null
$backupDir = $null
try {
    if ($Source) {
        $sourceDir = [IO.Path]::GetFullPath($Source)
    } else {
        $sourceDir = Join-Path $workDir "source"
        $ghFound = Get-Command gh -ErrorAction SilentlyContinue
        if ($ghFound) {
            & $ghFound.Source auth status *> $null
            if ($LASTEXITCODE -eq 0) {
                & $ghFound.Source repo clone $Repo $sourceDir -- --quiet --depth 1 --branch $Ref
            }
        }
        if (-not (Test-Path -LiteralPath $sourceDir -PathType Container)) {
            $gitFound = Get-Command git -ErrorAction SilentlyContinue
            if (-not $gitFound) { throw "Git or authenticated gh is required to fetch PPMA." }
            & $gitFound.Source clone --quiet --depth 1 --branch $Ref "https://github.com/$Repo.git" $sourceDir
            if ($LASTEXITCODE -ne 0) {
                throw "Could not fetch $Repo. Sign in with gh auth login or pass -Source."
            }
        }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $sourceDir "desktop\main.js") -PathType Leaf)) {
        throw "The PPMA source at $sourceDir does not contain the desktop shell."
    }

    Write-Host "Installing PPMA backend..."
    # Install wheels, not the temporary checkout: uv may make path sources editable.
    $wheelsDir = Join-Path $workDir "wheels"
    New-Item -ItemType Directory -Path $wheelsDir | Out-Null
    foreach ($packageDir in @($sourceDir, (Join-Path $sourceDir "contracts"), (Join-Path $sourceDir "bridge"))) {
        & $uv build --quiet --wheel --python 3.12 --out-dir $wheelsDir $packageDir
        if ($LASTEXITCODE -ne 0) { throw "Could not build $packageDir" }
    }
    $ppmaWheel = Find-Wheel $wheelsDir "ppma-*.whl"
    $contractsWheel = Find-Wheel $wheelsDir "ppma_contracts-*.whl"
    $bridgeWheel = Find-Wheel $wheelsDir "ppma_bridge-*.whl"
    & $uv tool install --force --python 3.12 --with "keyring>=25.0" --with $contractsWheel --with $bridgeWheel $ppmaWheel
    if ($LASTEXITCODE -ne 0) { throw "uv could not install PPMA." }
    $binDir = ((& $uv tool dir --bin) | Select-Object -Last 1).Trim()
    $ppmaBin = Join-Path $binDir "ppma.exe"
    if (-not (Test-Path -LiteralPath $ppmaBin -PathType Leaf)) {
        throw "PPMA command was not installed at $ppmaBin"
    }

    $arch = switch ([Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()) {
        "Arm64" { "arm64" }
        "X64" { "x64" }
        default { throw "Unsupported Windows architecture." }
    }
    $zipName = "electron-v$electronVersion-win32-$arch.zip"
    $baseUrl = "https://github.com/electron/electron/releases/download/v$electronVersion"
    New-Item -ItemType Directory -Path $cacheDir -Force | Out-Null
    $zipPath = Join-Path $cacheDir $zipName
    $sumsPath = Join-Path $workDir "SHASUMS256.txt"
    Invoke-WebRequest -Uri "$baseUrl/SHASUMS256.txt" -OutFile $sumsPath
    $escaped = [regex]::Escape($zipName)
    $line = Get-Content -LiteralPath $sumsPath | Where-Object { $_ -match "^([0-9a-fA-F]{64})\s+\*?$escaped$" } | Select-Object -First 1
    if (-not $line) { throw "Electron release has no checksum for $zipName" }
    $expected = [regex]::Match($line, "^([0-9a-fA-F]{64})\s+\*?$escaped$").Groups[1].Value
    if (-not (Test-Path -LiteralPath $zipPath -PathType Leaf) -or
        (Get-FileHash -LiteralPath $zipPath -Algorithm SHA256).Hash -ne $expected) {
        $partial = Join-Path $workDir $zipName
        Write-Host "Downloading Electron $electronVersion..."
        Invoke-WebRequest -Uri "$baseUrl/$zipName" -OutFile $partial
        if ((Get-FileHash -LiteralPath $partial -Algorithm SHA256).Hash -ne $expected) {
            throw "Electron checksum mismatch; no app was installed."
        }
        Move-Item -LiteralPath $partial -Destination $zipPath -Force
    }

    $staged = Join-Path $workDir "electron"
    Expand-Archive -LiteralPath $zipPath -DestinationPath $staged
    $resources = Join-Path $staged "resources"
    $defaultApp = Join-Path $resources "default_app.asar"
    if (Test-Path -LiteralPath $defaultApp) { Remove-Item -LiteralPath $defaultApp -Force }
    $appDir = Join-Path $resources "app"
    New-Item -ItemType Directory -Path $appDir | Out-Null
    foreach ($name in @("package.json", "icon.png", "trayTemplate.png", "trayTemplate@2x.png")) {
        Copy-Item -LiteralPath (Join-Path $sourceDir "desktop\$name") -Destination $appDir
    }
    Copy-Item -Path (Join-Path $sourceDir "desktop\*.js") -Destination $appDir
    Write-Icon (Join-Path $sourceDir "desktop\icon.png") (Join-Path $appDir "icon.ico")
    Move-Item -LiteralPath (Join-Path $staged "electron.exe") -Destination (Join-Path $staged "PPMA.exe")

    New-Item -ItemType Directory -Path $programsDir -Force | Out-Null
    Assert-Within $installDir $programsDir
    if (Test-Path -LiteralPath $installDir) {
        $backupDir = Join-Path $programsDir ("PPMA.backup-" + [guid]::NewGuid().ToString("N"))
        Assert-Within $backupDir $programsDir
        Move-Item -LiteralPath $installDir -Destination $backupDir
    }
    try {
        Move-Item -LiteralPath $staged -Destination $installDir
    } catch {
        if ($backupDir -and (Test-Path -LiteralPath $backupDir)) {
            Move-Item -LiteralPath $backupDir -Destination $installDir
            $backupDir = $null
        }
        throw
    }

    New-Item -ItemType Directory -Path $startMenuDir -Force | Out-Null
    $exe = Join-Path $installDir "PPMA.exe"
    $icon = Join-Path $installDir "resources\app\icon.ico"
    New-Shortcut $startShortcut $exe $icon
    New-Shortcut $desktopShortcut $exe $icon

    New-Item -ItemType Directory -Path $configDir -Force | Out-Null
    $config = [ordered]@{ ppma = $ppmaBin; port = $Port; auth = "strict"; agent = "configured" }
    if (Test-Path -LiteralPath $configFile -PathType Leaf) {
        $old = $null
        try { $old = Get-Content -LiteralPath $configFile -Raw | ConvertFrom-Json } catch {
            Write-Warning "Existing desktop.json is invalid; installing with safe defaults."
        }
        if ($old -is [pscustomobject]) {
            foreach ($property in $old.PSObject.Properties) {
                if ($property.Name -notin @("ppma", "agent", "path")) {
                    $config[$property.Name] = $property.Value
                }
            }
        }
        if ($env:PPMA_PORT -or $PSBoundParameters.ContainsKey("Port")) {
            $config["port"] = $Port
        }
    }
    $claude = Get-Command claude.exe, claude.cmd -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($claude) { $config["path"] = Split-Path -Parent $claude.Source }
    $json = ConvertTo-Json -InputObject $config -Depth 8
    $configTemp = Join-Path $configDir ("desktop.json.tmp-" + [guid]::NewGuid().ToString("N"))
    $configBackup = Join-Path $configDir ("desktop.json.backup-" + [guid]::NewGuid().ToString("N"))
    try {
        [IO.File]::WriteAllText($configTemp, $json + "`n", (New-Object Text.UTF8Encoding($false)))
        if (Test-Path -LiteralPath $configFile -PathType Leaf) {
            [IO.File]::Replace($configTemp, $configFile, $configBackup)
        } else {
            Move-Item -LiteralPath $configTemp -Destination $configFile
        }
    } finally {
        if (Test-Path -LiteralPath $configTemp) { Remove-Item -LiteralPath $configTemp -Force }
        if (Test-Path -LiteralPath $configBackup) { Remove-Item -LiteralPath $configBackup -Force }
    }

    if ($backupDir) {
        Remove-SafeTree $backupDir $programsDir
        $backupDir = $null
    }
    Write-Host "PPMA installed: $exe"
    Write-Host "Open it from the desktop or Start menu. Data was preserved."
    if (-not $NoOpen -and $env:PPMA_NO_OPEN -ne "1") {
        Start-Process -FilePath $exe
    }
} finally {
    if (Test-Path -LiteralPath $workDir) { Remove-SafeTree $workDir $tempParent }
}
