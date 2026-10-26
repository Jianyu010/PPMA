# One-step Windows install for PPMA (#336): the `ppma` backend plus a native Electron app.
# Usage: irm <raw install.ps1 URL> | iex, or .\scripts\install.ps1 from this checkout.
# A downloadable signed installer remains #284 step 2; this script creates a runnable PPMA.exe.
[CmdletBinding()]
param([switch]$Uninstall)

$ErrorActionPreference = 'Stop'
$ElectronVersion = '44.4.5'
$UvVersion = '0.13.1'
$Repo = if ($env:PPMA_REPO) { $env:PPMA_REPO } else { 'Jianyu010/PPMA' }
$Port = if ($env:PPMA_PORT) { [int]$env:PPMA_PORT } else { 8765 }
$ConfigDir = Join-Path $env:USERPROFILE '.config\ppma'
$ProgramDir = Join-Path $env:LOCALAPPDATA 'Programs\PPMA'
$CacheDir = Join-Path $env:LOCALAPPDATA 'PPMA\cache'
$StartMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\PPMA.lnk'
$DesktopShortcut = Join-Path ([Environment]::GetFolderPath('Desktop')) 'PPMA.lnk'

function Write-Step([string]$Message) { Write-Host "==> $Message" -ForegroundColor Green }
function Write-WarningLine([string]$Message) { Write-Warning $Message }
function Invoke-Native([string]$File, [string[]]$Arguments) {
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$File failed with exit code $LASTEXITCODE" }
}
function ConvertTo-UvArgumentLine([string[]]$Arguments) {
    # Start-Process joins -ArgumentList with spaces and quotes nothing, so an argument holding a
    # space (a path under a Unicode profile) would reach uv as several arguments, and an empty one
    # would vanish into the separator run. Quote each element, doubling the backslashes that
    # precede an embedded quote or close the argument.
    ($Arguments | ForEach-Object {
        if ($_ -eq '') { return '""' }
        if ($_ -notmatch '[\s"]') { return $_ }
        $quoted = '"'
        $pending = 0
        foreach ($character in $_.ToCharArray()) {
            if ($character -eq '\') { $pending++; continue }
            if ($character -eq '"') { $quoted += ('\' * ($pending * 2 + 1)) + '"'; $pending = 0; continue }
            $quoted += ('\' * $pending) + $character
            $pending = 0
        }
        $quoted + ('\' * ($pending * 2)) + '"'
    }) -join ' '
}
function Invoke-UvCapture([string]$UvExecutable, [string[]]$Arguments) {
    # Windows PowerShell 5.1 decodes redirected native output using a legacy code page. uv emits
    # UTF-8, so capture bytes to files and decode explicitly before using Unicode filesystem paths.
    $argumentLine = ConvertTo-UvArgumentLine $Arguments
    $outputPath = Join-Path ([IO.Path]::GetTempPath()) ("ppma-uv-" + [guid]::NewGuid().ToString('N') + '.out')
    $errorPath = Join-Path ([IO.Path]::GetTempPath()) ("ppma-uv-" + [guid]::NewGuid().ToString('N') + '.err')
    try {
        $process = Start-Process -FilePath $UvExecutable -ArgumentList $argumentLine -Wait -PassThru `
            -NoNewWindow -RedirectStandardOutput $outputPath -RedirectStandardError $errorPath
        if ($process.ExitCode -ne 0) {
            $details = if (Test-Path $errorPath) { [IO.File]::ReadAllText($errorPath, [Text.Encoding]::UTF8).Trim() } else { '' }
            throw "uv $($Arguments -join ' ') failed with exit code $($process.ExitCode). $details"
        }
        return [IO.File]::ReadAllText($outputPath, [Text.Encoding]::UTF8).Trim()
    } finally {
        Remove-Item -LiteralPath $outputPath,$errorPath -Force -ErrorAction SilentlyContinue
    }
}
function Get-CommandPath([string]$Name) {
    $found = Get-Command $Name -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { return $found.Source }
    return $null
}
function Get-UvPath {
    $uv = Get-CommandPath 'uv'
    if ($uv) { return $uv }
    $localUv = Join-Path $env:USERPROFILE '.local\bin\uv.exe'
    if (Test-Path $localUv) { return $localUv }
    return $null
}
function Read-InstalledConfig {
    $path = Join-Path $ConfigDir 'desktop.json'
    if (-not (Test-Path $path)) { return @{} }
    try { return Get-Content $path -Raw | ConvertFrom-Json } catch { return @{} }
}
function Get-ProjectFloor([string]$PyprojectPath) {
    # [project] version only (#1269 F4): another table's version is not the project's, and a
    # dynamic version has no floor to read.
    if (-not (Test-Path $PyprojectPath)) { return $null }
    $text = Get-Content -LiteralPath $PyprojectPath -Raw
    $project = [regex]::Match($text, '(?ms)^\s*\[project\]\s*$(.*?)(?=^\s*\[|\z)')
    if (-not $project.Success) { return $null }
    $found = [regex]::Match($project.Groups[1].Value, '(?m)^\s*version\s*=\s*"([^"]+)"')
    if ($found.Success) { return $found.Groups[1].Value }
    return $null
}
function Get-BuildVersion([string]$UvExecutable, [string]$Python, [string]$SourceDir, [string]$Repo, [string]$Commit, [string]$Ref) {
    # The build version (ADR-0021 Amendments 14 and 15), not pyproject.toml's floor: a
    # ppma-vX.Y.Z tag is its own version, otherwise git for a source with history, otherwise the
    # compare API for the shallow clone's commit (#1315). The rule lives in
    # src/ppma/common/version.py, so Windows asks the module install.sh asks instead of reading
    # the floor and naming a stable number for a nightly build; the tag is also the fallback
    # when that module cannot run, which is every tag older than it (#1559 F1).
    $versionScript = Join-Path $SourceDir 'src\ppma\common\version.py'
    $version = ''
    if (Test-Path $versionScript) {
        $arguments = @('run','--no-project','--quiet','--python',$Python,'python','-I',$versionScript,'--source',$SourceDir)
        if ($Repo) { $arguments += @('--repo',$Repo) }
        if ($Commit) { $arguments += @('--commit',$Commit) }
        if ($Ref) { $arguments += @('--ref',$Ref) }
        try { $version = Invoke-UvCapture -UvExecutable $UvExecutable -Arguments $arguments } catch { $version = '' }
    }
    if (-not $version -or $version -like '*+unknown') {
        # A ppma-vX.Y.Z install is that version without asking anyone (Amendment 13 point 5),
        # which is all a tag from before version.py can say: the current stable is one, so its
        # tree has no module to run and needs the tag itself (#1559 F1).
        if ($Ref -match '^ppma-v([0-9]+\.[0-9]+\.[0-9]+)$') { $version = $Matches[1] }
    }
    if (-not $version -or $version -like '*+unknown') {
        $floor = Get-ProjectFloor (Join-Path $SourceDir 'pyproject.toml')
        $version = if ($floor) { "$floor+unknown" } else { '0.0.0+unknown' }
    }
    if ($version -like '*+unknown') {
        Write-WarningLine "couldn't read $Repo's history for this source: recording $version, the pyproject.toml floor. Run 'gh auth login' or set GH_TOKEN to get the exact build version."
    }
    return $version
}
function Get-RunningProcessesAtPath([string]$Executable) {
    if (-not $Executable) { return @() }
    $target = [IO.Path]::GetFullPath($Executable)
    return @(Get-CimInstance Win32_Process -Filter "Name='PPMA.exe' OR Name='ppma.exe'" |
        Where-Object { $_.ExecutablePath -and [IO.Path]::GetFullPath($_.ExecutablePath) -ieq $target })
}
function Wait-ExecutableExit([string]$Executable, [int]$TimeoutSeconds) {
    $until = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    while ([DateTime]::UtcNow -lt $until) {
        if (-not (Get-RunningProcessesAtPath $Executable).Count) { return $true }
        Start-Sleep -Milliseconds 250
    }
    return -not (Get-RunningProcessesAtPath $Executable).Count
}
function Stop-ProcessTree([object[]]$Processes, [string]$Description) {
    $taskkill = Join-Path $env:WINDIR 'System32\taskkill.exe'
    foreach ($process in $Processes) {
        # Electron has several same-image processes. /T may remove later snapshot entries too.
        if (-not (Get-Process -Id $process.ProcessId -ErrorAction SilentlyContinue)) { continue }
        & $taskkill /PID $process.ProcessId /T /F | Out-Null
        if ($LASTEXITCODE -ne 0 -and (Get-Process -Id $process.ProcessId -ErrorAction SilentlyContinue)) {
            throw "Could not stop the $Description process tree (pid $($process.ProcessId))."
        }
    }
}
function Stop-InstalledPpma {
    $appExe = Join-Path $ProgramDir 'PPMA.exe'
    if ((Test-Path $appExe) -and (Get-RunningProcessesAtPath $appExe).Count) {
        Write-Step 'Closing the running PPMA app cleanly'
        Start-Process -FilePath $appExe -ArgumentList '--quit' -WindowStyle Hidden
        if (-not (Wait-ExecutableExit $appExe 12)) {
            # Older app builds do not recognize --quit. Kill only the exact installed app PID and
            # its children (the sidecar it started), then still verify both executable paths exit.
            Stop-ProcessTree (Get-RunningProcessesAtPath $appExe) 'PPMA'
        }
        if (-not (Wait-ExecutableExit $appExe 8)) {
            throw 'PPMA did not exit. Close it from the tray, then retry; no files were replaced.'
        }
    }
    $config = Read-InstalledConfig
    $backend = if ($config.ppma) { [string]$config.ppma } else { $null }
    if ($backend -and (Get-RunningProcessesAtPath $backend).Count) {
        if (-not (Wait-ExecutableExit $backend 10)) {
            # A backend left by an older, force-closed app has no owner left to stop it cleanly.
            Stop-ProcessTree (Get-RunningProcessesAtPath $backend) 'PPMA backend'
        }
        if (-not (Wait-ExecutableExit $backend 8)) {
            throw "The PPMA backend is still running ($backend); no files were replaced."
        }
    }
}
function Resolve-InstallRef {
    if ($env:PPMA_SOURCE) { return @{ Channel = 'source'; Ref = '' } }
    if ($env:PPMA_REF) { return @{ Channel = 'ref'; Ref = $env:PPMA_REF } }
    $channel = if ($env:PPMA_CHANNEL) { $env:PPMA_CHANNEL } else { 'stable' }
    if ($channel -eq 'main') { return @{ Channel = 'main'; Ref = 'main' } }
    if ($channel -ne 'stable' -and $channel -ne 'nightly') { throw "Unknown PPMA_CHANNEL '$channel' (stable, nightly or main)." }
    $tags = @()
    $git = Get-CommandPath 'git'
    if ($git) {
        $output = & $git ls-remote --tags --refs "https://github.com/$Repo.git" 'ppma-v*' 2>$null
        if ($LASTEXITCODE -eq 0) { $tags = @($output | ForEach-Object { ($_ -split 'refs/tags/')[-1] }) }
    }
    if (-not $tags.Count) {
        $gh = Get-CommandPath 'gh'
        $ghAuthenticated = $false
        if ($gh) { & $gh auth status 2>$null; $ghAuthenticated = $LASTEXITCODE -eq 0 }
        if ($ghAuthenticated) {
            $output = & $gh api "repos/$Repo/git/matching-refs/tags/ppma-v" --jq '.[].ref'
            if ($LASTEXITCODE -eq 0) { $tags = @($output | ForEach-Object { ($_ -split '/')[-1] }) }
        }
    }
    # Stable means X.Y.0 only; X.Y.Z with Z > 0 is a nightly build (ADR-0021 Amendment 14). The
    # nightly channel takes the newest X.Y.Z, stable or nightly.
    $pattern = if ($channel -eq 'nightly') { '^ppma-v\d+\.\d+\.\d+$' } else { '^ppma-v\d+\.\d+\.0$' }
    $versions = @($tags | Where-Object { $_ -match $pattern } | Sort-Object {
        $v = $_ -replace '^ppma-v', ''; [version]$v
    })
    if ($versions.Count) { return @{ Channel = $channel; Ref = $versions[-1] } }
    Write-WarningLine "No $channel ppma-v* tag exists yet; installing main."
    return @{ Channel = $channel; Ref = 'main' }
}
function New-Shortcut([string]$Path, [string]$Target, [string]$Icon) {
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($Path)
    $shortcut.TargetPath = $Target
    $shortcut.WorkingDirectory = $ProgramDir
    $shortcut.IconLocation = "$Icon,0"
    $shortcut.Description = 'Persistent Proactive Management Agent'
    $shortcut.Save()
}
function Convert-PngToIcon([string]$PngPath, [string]$IcoPath) {
    Add-Type -AssemblyName System.Drawing
    $source = [Drawing.Image]::FromFile($PngPath)
    $bitmap = New-Object Drawing.Bitmap 256,256
    $graphics = [Drawing.Graphics]::FromImage($bitmap)
    try {
        $graphics.Clear([Drawing.Color]::Transparent)
        $graphics.DrawImage($source, 0, 0, 256, 256)
        $handle = $bitmap.GetHicon()
        $icon = [Drawing.Icon]::FromHandle($handle)
        $stream = [IO.File]::Open($IcoPath, [IO.FileMode]::Create)
        try { $icon.Save($stream) } finally { $stream.Dispose(); $icon.Dispose() }
    } finally { $graphics.Dispose(); $bitmap.Dispose(); $source.Dispose() }
}

if ($Uninstall) {
    Stop-InstalledPpma
    Write-Step 'Removing PPMA desktop app and shortcuts'
    Remove-Item -LiteralPath $ProgramDir -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $CacheDir -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $StartMenu,$DesktopShortcut -Force -ErrorAction SilentlyContinue
    $uv = Get-UvPath
    if ($uv) {
        $toolBin = Invoke-UvCapture -UvExecutable $uv -Arguments @('tool','dir','--bin')
        $obsidianExe = Join-Path $toolBin 'ppma-obsidian.exe'
        if (Test-Path $obsidianExe) {
            & $uv tool uninstall ppma-connector-obsidian
            if ($LASTEXITCODE -ne 0) { throw "uv could not remove the Obsidian connector (exit $LASTEXITCODE)." }
        }
        $codeExe = Join-Path $toolBin 'ppma-code.exe'
        if (Test-Path $codeExe) {
            & $codeExe --login off
            if ($LASTEXITCODE -ne 0) { throw 'Could not stop the Git and GitHub connector.' }
            & $uv tool uninstall ppma-connector-code
            if ($LASTEXITCODE -ne 0) { throw "uv could not remove the Git and GitHub connector (exit $LASTEXITCODE)." }
        }
        $toolDir = Invoke-UvCapture -UvExecutable $uv -Arguments @('tool','dir')
        if (-not $toolDir) { throw 'Could not locate uv tool installations.' }
        if (Test-Path (Join-Path $toolDir 'ppma')) {
            & $uv tool uninstall ppma
            if ($LASTEXITCODE -ne 0) { throw "uv could not remove the ppma tool (exit $LASTEXITCODE)." }
        }
    }
    Write-Host "Done. Settings in $ConfigDir and PPMA data were kept."
    exit 0
}

$sourceDir = $null
$workDir = Join-Path ([IO.Path]::GetTempPath()) ("ppma-install-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $workDir | Out-Null
try {
    $install = Resolve-InstallRef
    if ($env:PPMA_SOURCE) {
        $sourceDir = (Resolve-Path -LiteralPath $env:PPMA_SOURCE).Path
    } else {
        $git = Get-CommandPath 'git'
        if (-not $git) { throw 'Git is required to fetch PPMA. Install Git for Windows, or set PPMA_SOURCE to a checkout.' }
        $sourceDir = Join-Path $workDir 'source'
        Write-Step "Fetching PPMA ($Repo@$($install.Ref))"
        $gh = Get-CommandPath 'gh'
        $ghAuthenticated = $false
        if ($gh) { & $gh auth status 2>$null; $ghAuthenticated = $LASTEXITCODE -eq 0 }
        if ($ghAuthenticated) {
            Invoke-Native $gh @('repo','clone',$Repo,$sourceDir,'--','--quiet','--depth','1','--branch',$install.Ref)
        } else {
            try {
                Invoke-Native $git @('clone','--quiet','--depth','1','--branch',$install.Ref,"https://github.com/$Repo.git",$sourceDir)
            } catch {
                Remove-Item -LiteralPath $sourceDir -Recurse -Force -ErrorAction SilentlyContinue
                Invoke-Native $git @('clone','--quiet','--depth','1','--branch',$install.Ref,"git@github.com:$Repo.git",$sourceDir)
            }
        }
    }
    if (-not (Test-Path (Join-Path $sourceDir 'desktop\main.js'))) { throw "$sourceDir has no desktop shell." }

    # Ask Electron to run before-quit so it stops the sidecar and releases the data-directory lock.
    # Never replace the tool or app if either process cannot exit cleanly.
    Stop-InstalledPpma

    # Use the native machine architecture even when this script runs under 32-bit PowerShell.
    $arch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }

    $uv = Get-UvPath
    if (-not $uv) {
        Write-Step "Installing verified uv $UvVersion"
        $uvArch = switch -Regex ($arch) {
            'ARM64' { 'aarch64'; break }
            'AMD64' { 'x86_64'; break }
            default { throw "Unsupported Windows architecture for uv: $arch" }
        }
        $uvZipName = "uv-$uvArch-pc-windows-msvc.zip"
        $uvHashes = @{
            'x86_64' = '3b2661a463a5baea7f5076ea2b25ab71d77f36a6c0d809e5350651792f80a672'
            'aarch64' = 'ec7846a5939b4654afee24f2d82bf6fde71bd7a6952d7748f1135ab301dd0a49'
        }
        $uvZip = Join-Path $workDir $uvZipName
        $uvUrl = "https://github.com/astral-sh/uv/releases/download/$UvVersion/$uvZipName"
        Invoke-WebRequest $uvUrl -UseBasicParsing -OutFile $uvZip
        $uvHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $uvZip).Hash.ToLowerInvariant()
        if ($uvHash -ne $uvHashes[$uvArch]) { throw "uv checksum verification failed for $uvZipName." }
        $uvExtract = Join-Path $workDir 'uv'
        Expand-Archive -LiteralPath $uvZip -DestinationPath $uvExtract
        $uvExe = Get-ChildItem $uvExtract -Filter uv.exe -Recurse | Select-Object -First 1
        if (-not $uvExe) { throw 'The verified uv archive did not contain uv.exe.' }
        $uvDir = Join-Path $env:USERPROFILE '.local\bin'
        New-Item -ItemType Directory -Force -Path $uvDir | Out-Null
        $uv = Join-Path $uvDir 'uv.exe'
        Copy-Item -LiteralPath $uvExe.FullName -Destination $uv
    }

    $python = '3.12'
    $wheelDir = Join-Path $workDir 'wheels'
    New-Item -ItemType Directory -Path $wheelDir | Out-Null
    foreach ($package in @($sourceDir,(Join-Path $sourceDir 'contracts'),(Join-Path $sourceDir 'bridge'))) {
        Invoke-Native $uv @('build','--quiet','--wheel','--python',$python,'--out-dir',$wheelDir,$package)
    }
    Write-Step 'Installing the PPMA backend'
    $contractWheel = (Get-ChildItem $wheelDir -Filter 'ppma_contracts-*.whl' | Select-Object -First 1).FullName
    $bridgeWheel = (Get-ChildItem $wheelDir -Filter 'ppma_bridge-*.whl' | Select-Object -First 1).FullName
    $ppmaWheel = (Get-ChildItem $wheelDir -Filter 'ppma-*.whl' |
        Where-Object { $_.Name -match '^ppma-[0-9]' } | Select-Object -First 1).FullName
    if (-not $contractWheel -or -not $bridgeWheel -or -not $ppmaWheel) { throw 'PPMA wheels were not built.' }
    Invoke-Native $uv @('tool','install','--force','--python',$python,'--with','keyring>=25.0','--with',$contractWheel,'--with',$bridgeWheel,$ppmaWheel)
    $toolBin = Invoke-UvCapture -UvExecutable $uv -Arguments @('tool','dir','--bin')
    if (-not $toolBin) { throw 'Could not locate uv tool executables.' }
    $ppmaExe = Join-Path $toolBin 'ppma.exe'
    if (-not (Test-Path $ppmaExe)) { throw "ppma.exe was not installed in $toolBin." }

    $toolDir = Invoke-UvCapture -UvExecutable $uv -Arguments @('tool','dir')
    if (-not $toolDir) { throw 'Could not locate uv tool installations.' }
    $shareDir = Join-Path $toolDir 'ppma\share\ppma'
    $offerDir = Join-Path $shareDir 'connectors'
    New-Item -ItemType Directory -Force -Path $offerDir | Out-Null
    foreach ($connectorFile in (Get-ChildItem (Join-Path $sourceDir 'connectors') -Filter pyproject.toml -Recurse -ErrorAction SilentlyContinue)) {
        if ((Get-Content $connectorFile.FullName -Raw) -match '\[project\.entry-points\."ppma\.connectors"\]') {
            Invoke-Native $uv @('build','--quiet','--wheel','--python',$python,'--out-dir',$offerDir,$connectorFile.Directory.FullName)
        }
    }
    $requestedConnectors = @($env:PPMA_CONNECTORS -split '[,;\s]+' | Where-Object { $_ })
    try {
        # The connector script throws exactly when a connector named in PPMA_CONNECTORS
        # failed, so its own error is the only signal to act on. A native command it
        # swallowed leaves $LASTEXITCODE non-zero, and checking that here would abort an
        # install over a connector nobody asked for (#1000 review F30).
        & (Join-Path $sourceDir 'scripts\install-connectors.ps1') `
            -SourceDir $sourceDir -WheelDir $wheelDir -UvExecutable $uv -ToolBin $toolBin
    } catch {
        if ('code' -in $requestedConnectors -or 'obsidian' -in $requestedConnectors) { throw }
        Write-Warning "Standalone connector setup did not finish: $_"
    }

    # What exactly is installed: its commit (ADR-0021 Amendment 4) and its build version
    # (Amendments 14 and 15). Recorded here, beside the connectors, exactly as install.sh records
    # it (#1315): build_version(), the tray, /_local/status, provenance, the backup and export
    # manifests and the bridge (#543) all read this record.
    $git = Get-CommandPath 'git'
    $commit = if ($git) { (& $git -C $sourceDir rev-parse HEAD 2>$null) } else { $null }
    $recordedCommit = if ($commit) { $commit.Trim() } else { $null }
    $recordedRef = if ($install.Ref) { $install.Ref } else { $null }
    $version = Get-BuildVersion -UvExecutable $uv -Python $python -SourceDir $sourceDir -Repo $Repo -Commit $recordedCommit -Ref $recordedRef
    $record = [ordered]@{ channel=$install.Channel; ref=$recordedRef; version=$version; commit=$recordedCommit }
    [IO.File]::WriteAllText((Join-Path $shareDir 'install.json'), ($record | ConvertTo-Json) + "`n", [Text.UTF8Encoding]::new($false))

    $electronArch = switch -Regex ($arch) { 'ARM64' { 'arm64'; break } 'AMD64' { 'x64'; break } default { throw "Unsupported Windows architecture: $arch" } }
    $zipName = "electron-v$ElectronVersion-win32-$electronArch.zip"
    $baseUrl = "https://github.com/electron/electron/releases/download/v$ElectronVersion"
    New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null
    $zipPath = Join-Path $CacheDir $zipName
    if (-not (Test-Path $zipPath)) {
        Write-Step "Downloading Electron $ElectronVersion ($electronArch)"
        Invoke-WebRequest "$baseUrl/$zipName" -OutFile $zipPath
        $sums = Invoke-RestMethod "$baseUrl/SHASUMS256.txt"
        $expectedLine = $sums -split "`n" | Where-Object { $_ -match "\s\*?$([regex]::Escape($zipName))\s*$" } | Select-Object -First 1
        $expected = if ($expectedLine) { ($expectedLine -split '\s+')[0] } else { '' }
        $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $zipPath).Hash.ToLowerInvariant()
        if (-not $expected -or $actual -ne $expected.ToLowerInvariant()) { Remove-Item $zipPath -Force; throw "Electron checksum verification failed for $zipName." }
    }
    # Cached files are checked every run, not trusted based on their name.
    $sums = Invoke-RestMethod "$baseUrl/SHASUMS256.txt"
    $expectedLine = $sums -split "`n" | Where-Object { $_ -match "\s\*?$([regex]::Escape($zipName))\s*$" } | Select-Object -First 1
    $expected = if ($expectedLine) { ($expectedLine -split '\s+')[0] } else { '' }
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $zipPath).Hash.ToLowerInvariant()
    if (-not $expected -or $actual -ne $expected.ToLowerInvariant()) { throw "Electron checksum verification failed for cached $zipName." }

    Write-Step 'Installing PPMA.exe and desktop shortcuts'
    $electronDir = Join-Path $workDir 'electron'
    Expand-Archive -LiteralPath $zipPath -DestinationPath $electronDir
    $electronExe = Join-Path $electronDir 'electron.exe'
    if (-not (Test-Path $electronExe)) { throw 'The Electron archive did not contain electron.exe.' }
    $resources = Join-Path $electronDir 'resources'
    $appDir = Join-Path $resources 'app'
    Remove-Item -LiteralPath $appDir,(Join-Path $resources 'default_app.asar') -Recurse -Force -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Path $appDir | Out-Null
    Copy-Item (Join-Path $sourceDir 'desktop\*.js') $appDir
    Copy-Item (Join-Path $sourceDir 'desktop\package.json') $appDir
    Copy-Item (Join-Path $sourceDir 'desktop\trayTemplate*.png') $appDir -ErrorAction SilentlyContinue
    Copy-Item (Join-Path $sourceDir 'desktop\icon.png') (Join-Path $electronDir 'ppma.png')
    Copy-Item (Join-Path $sourceDir 'scripts\install.ps1') (Join-Path $appDir 'install.ps1')
    if (Test-Path $ProgramDir) { Remove-Item -LiteralPath $ProgramDir -Recurse -Force }
    New-Item -ItemType Directory -Force -Path (Split-Path $ProgramDir -Parent) | Out-Null
    Move-Item -LiteralPath $electronDir -Destination $ProgramDir
    Rename-Item -LiteralPath (Join-Path $ProgramDir 'electron.exe') -NewName 'PPMA.exe'
    Convert-PngToIcon (Join-Path $ProgramDir 'ppma.png') (Join-Path $ProgramDir 'ppma.ico')

    New-Item -ItemType Directory -Force -Path $ConfigDir | Out-Null
    $configPath = Join-Path $ConfigDir 'desktop.json'
    $config = [ordered]@{}
    $hadConfig = Test-Path $configPath
    if ($hadConfig) {
        try {
            $loaded = Get-Content $configPath -Raw | ConvertFrom-Json
            if ($loaded -and $loaded -isnot [System.Array]) {
                foreach ($property in $loaded.PSObject.Properties) { $config[$property.Name] = $property.Value }
            }
        } catch { $config = [ordered]@{} }
    }
    $oldAuth = if ($config.Contains('auth')) { $config.auth } elseif ($hadConfig) { 'dev' } else { 'strict' }
    $config.ppma = $ppmaExe
    $config.port = $Port
    $config.auth = $oldAuth
    $config.agent = 'configured'
    $sourceRecord = if ($install.Channel -eq 'source') { $sourceDir } else { $null }
    # The same commit and build version install.json carries, so the tray and build_version()
    # cannot name two different builds of one install (#1315).
    $config.install = @{ channel=$install.Channel; ref=$recordedRef; commit=$recordedCommit; version=$version; source=$sourceRecord; installed_at=[DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ') }
    $json = $config | ConvertTo-Json -Depth 20
    [IO.File]::WriteAllText($configPath, $json + "`n", [Text.UTF8Encoding]::new($false))
    New-Shortcut $StartMenu (Join-Path $ProgramDir 'PPMA.exe') (Join-Path $ProgramDir 'ppma.ico')
    New-Shortcut $DesktopShortcut (Join-Path $ProgramDir 'PPMA.exe') (Join-Path $ProgramDir 'ppma.ico')
    Write-Host "PPMA $version installed. Launch PPMA.exe or use the Start menu shortcut."
    if (-not $env:PPMA_NO_OPEN) { Start-Process (Join-Path $ProgramDir 'PPMA.exe') }
} finally {
    Remove-Item -LiteralPath $workDir -Recurse -Force -ErrorAction SilentlyContinue
}
