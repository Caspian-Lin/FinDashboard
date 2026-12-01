#requires -Version 5.1
[CmdletBinding()]
param(
    [ValidatePattern('^\d+\.\d+\.\d+$')]
    [string]$Version,
    [string]$Products = 'msi,starter,bundle',
    [string]$PythonExe,
    [string]$OutputDirectory,
    [string]$CacheDirectory,
    [string]$CargoTargetDirectory,
    [string]$WebDist,
    [string]$StarterZip,
    [string]$SandboxLauncher,
    [switch]$Preview,
    [switch]$Offline,
    [switch]$SkipSandbox,
    [switch]$KeepResources
)

$ErrorActionPreference = 'Stop'
$arch = [Runtime.InteropServices.RuntimeInformation]::OSArchitecture
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT -or $arch -ne [Runtime.InteropServices.Architecture]::X64) {
    throw 'The native research desktop MSI must be built on Windows x64.'
}
if ($SkipSandbox -and $SandboxLauncher) { throw 'Choose a launcher or skip the sandbox.' }
if (!$Preview -and !$Version) { throw 'A release build requires an explicit -Version.' }
$selected = @($Products -split ',' | ForEach-Object { $_.Trim().ToLowerInvariant() } | Select-Object -Unique)
if (!$selected.Count -or ($selected | Where-Object { $_ -cnotin @('msi', 'starter', 'bundle') })) {
    throw 'PRODUCTS must contain one or more of msi,starter,bundle.'
}
$needsMsi = 'msi' -in $selected -or 'bundle' -in $selected

function Invoke-Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program exited with code $LASTEXITCODE." }
}

function Invoke-LocalPreviewBuild([string]$Npm, [string[]]$Arguments, [string]$Target, [string]$FallbackMsi) {
    # Windows PowerShell 5.1 reports redirected native stderr as non-terminating errors.
    $ErrorActionPreference = 'Continue'
    $PSNativeCommandUseErrorActionPreference = $false
    $installerUnavailable = $false
    & $Npm @Arguments 2>&1 | ForEach-Object {
        $line = $_.ToString()
        Write-Host $line
        if ($line -match 'LGHT0217.*The Windows Installer Service could not be accessed') {
            $installerUnavailable = $true
        }
    }
    if ($LASTEXITCODE -eq 0) { return $false }
    if (!$installerUnavailable) { throw "$Npm exited with code $LASTEXITCODE." }

    # Tauri CLI 2.12.6 leaves the WiX objects and locale ready to link after an ICE failure.
    $wixTools = Join-Path $Target '.tauri/WixTools314'
    $wixObjects = Join-Path $Target 'x86_64-pc-windows-msvc/release/wix/x64'
    Write-Warning 'Windows Installer ICE validation is unavailable in this session. Linking this local preview without ICE validation.'
    Push-Location -LiteralPath $wixObjects -ErrorAction Stop
    try {
        Invoke-Checked (Join-Path $wixTools 'light.exe') @(
            '-sval', '-o', $FallbackMsi, '-cultures:en-us', '-loc', 'locale.wxl',
            '-ext', (Join-Path $wixTools 'WixUIExtension.dll'),
            '-ext', (Join-Path $wixTools 'WixUtilExtension.dll'), '*.wixobj'
        ) | Out-Host
    } finally { Pop-Location }
    return $true
}

function Resolve-BuildPath([string]$Path) {
    $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Path)
}

function Initialize-MsiToolchain {
    $localTools = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'FinDashboard/DesktopBuild/tools'
    $managedCargo = Join-Path $localTools 'cargo'
    $cargo = Get-Command cargo.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (!$cargo) {
        $cargoHomes = @(
            $env:CARGO_HOME
            (Join-Path ([Environment]::GetFolderPath('UserProfile')) '.cargo')
            $managedCargo
        )
        foreach ($cargoHome in $cargoHomes) {
            if (!$cargoHome) { continue }
            $cargoBin = Join-Path $cargoHome 'bin'
            if (Test-Path -LiteralPath (Join-Path $cargoBin 'cargo.exe') -PathType Leaf) {
                $env:Path = "$cargoBin;$env:Path"
                $cargo = Get-Command cargo.exe -CommandType Application | Select-Object -First 1
                break
            }
        }
    }
    if (!$cargo) { throw 'Rust Cargo was not found. Install an x64 Rust MSVC toolchain or set CARGO_HOME to the existing installation.' }

    if ((Split-Path -Parent $cargo.Source) -ieq (Join-Path $managedCargo 'bin')) {
        if (!$env:CARGO_HOME) { $env:CARGO_HOME = $managedCargo }
        $managedRustup = Join-Path $localTools 'rustup'
        if (!$env:RUSTUP_HOME -and (Test-Path -LiteralPath $managedRustup -PathType Container)) {
            $env:RUSTUP_HOME = $managedRustup
        }
    }
    Invoke-Checked $cargo.Source @('--version')

    if ((Get-Command cl.exe -CommandType Application -ErrorAction SilentlyContinue) -and
        $env:VSCMD_ARG_TGT_ARCH -in @('', $null, 'x64', 'amd64')) { return }

    $vswhere = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Microsoft Visual Studio/Installer/vswhere.exe'
    if (Test-Path -LiteralPath $vswhere -PathType Leaf) {
        $install = Invoke-Checked $vswhere @('-latest', '-products', '*', '-requires',
            'Microsoft.VisualStudio.Component.VC.Tools.x86.x64', '-property', 'installationPath')
        if ($install) {
            $devShell = Join-Path $install 'Common7/Tools/Launch-VsDevShell.ps1'
            if (Test-Path -LiteralPath $devShell -PathType Leaf) {
                & $devShell -Arch amd64 -HostArch amd64 -SkipAutomaticLocation
            }
        }
    }
    if (!(Get-Command cl.exe -CommandType Application -ErrorAction SilentlyContinue) -or
        $env:VSCMD_ARG_TGT_ARCH -notin @('x64', 'amd64')) {
        throw 'The x64 C++ compiler was not found. Install the Visual Studio C++ Build Tools and a Windows SDK, or use an existing x64 Developer PowerShell.'
    }
}

$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path

if ($needsMsi) { Initialize-MsiToolchain }
if (!$OutputDirectory) { $OutputDirectory = Join-Path $repo '.tmp/desktop-native-msi' }
if (!$CacheDirectory) { $CacheDirectory = Join-Path $repo '.tmp/desktop-native-cache' }
$cache = Resolve-BuildPath $CacheDirectory
$output = Resolve-BuildPath $OutputDirectory
$null = New-Item -ItemType Directory -Path $output -Force

function Get-BuildVersion {
    $lock = [IO.File]::Open((Join-Path $output '.preview-version.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    try {
        $counter = Join-Path $output '.last-preview-version'
        $versions = @([version]'250.0.0')
        if (Test-Path -LiteralPath $counter -PathType Leaf) {
            $versions += [version]([IO.File]::ReadAllText($counter).Trim())
        }
        $versions += @(Get-ChildItem -LiteralPath $output -Directory |
            Where-Object Name -Match '^250\.\d{1,3}\.\d{1,5}$' | ForEach-Object { [version]$_.Name })
        $last = $versions | Sort-Object -Descending | Select-Object -First 1
        $next = if ($last.Build -eq 65535) { [version]::new(250, $last.Minor + 1, 0) }
            else { [version]::new(250, $last.Minor, $last.Build + 1) }
        if ($next.Minor -gt 255) { throw 'The preview version range is exhausted.' }
        $stageCounter = "$counter.$PID.tmp"
        [IO.File]::WriteAllText($stageCounter, "$next")
        try {
            if ([IO.File]::Exists($counter)) {
                [IO.File]::Replace($stageCounter, $counter, [NullString]::Value)
            } else {
                [IO.File]::Move($stageCounter, $counter)
            }
        } finally { [IO.File]::Delete($stageCounter) }
        return "$next"
    } finally { $lock.Dispose() }
}

if (!$Version) { $Version = Get-BuildVersion }
$parts = [version]$Version
if ($parts.Major -gt 255 -or $parts.Minor -gt 255 -or $parts.Build -gt 65535) {
    throw 'The MSI version must fit [0-255].[0-255].[0-65535].'
}
$artifactDir = Join-Path $output $Version
if (Test-Path -LiteralPath $artifactDir) { throw "Choose an unused output version: $artifactDir" }

# Reserve an output version across builds even when they use different Cargo directories.
$null = New-Item -ItemType Directory -Path $artifactDir
if (!$needsMsi) {
    $starter = Join-Path $artifactDir 'synthetic-starter-v1.zip'
    if ($StarterZip) {
        Copy-Item -LiteralPath (Resolve-Path -LiteralPath $StarterZip).Path -Destination $starter
    } else {
        Push-Location -LiteralPath $repo
        try {
            if ($PythonExe) {
                Invoke-Checked $PythonExe @('-m', 'scripts.build_research_starter', $starter)
            } else {
                $uvArgs = @('run', '--locked', '--all-packages', 'python', '-m', 'scripts.build_research_starter', $starter)
                if ($Offline) { $uvArgs = @('run', '--offline') + $uvArgs[1..($uvArgs.Count - 1)] }
                Invoke-Checked 'uv' $uvArgs
            }
        } finally { Pop-Location }
    }
    Get-Item -LiteralPath $starter
    return
}
if (!$PythonExe) { $PythonExe = Invoke-Checked 'uv' @('python', 'find', '3.12') }
if (!$CargoTargetDirectory) { $CargoTargetDirectory = $env:CARGO_TARGET_DIR }
if (!$CargoTargetDirectory) { $CargoTargetDirectory = Join-Path $cache 'target' }
$cargoTarget = Resolve-BuildPath $CargoTargetDirectory
$inputs = Join-Path $cache 'downloads'
$scratchRoot = Join-Path $cache 'work'
$scratch = Join-Path $scratchRoot ([guid]::NewGuid().ToString('N'))
$stage = Join-Path $scratch 'desktop'
$tauri = Join-Path $stage 'src-tauri'
$edition = Join-Path $tauri 'resources/edition'
$config = Join-Path $tauri 'tauri.offline.conf.json'
$buildTemp = Join-Path $scratch 'temp'
$null = New-Item -ItemType Directory -Path $cargoTarget, $tauri, $buildTemp -Force
$oldTarget = $env:CARGO_TARGET_DIR
$oldTemp = $env:TEMP
$oldTmp = $env:TMP
$lock = $null

try {
    $lock = [IO.File]::Open((Join-Path $cargoTarget '.finboard-native-msi.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    $env:CARGO_TARGET_DIR = $cargoTarget
    # MSVC and WiX create temporary files in child processes. Keep them with the build scratch files.
    $env:TEMP = $buildTemp
    $env:TMP = $buildTemp
    if (!$SkipSandbox -and !$SandboxLauncher) {
        $sandboxManifest = Join-Path $repo 'desktop/native-sandbox/Cargo.toml'
        $args = @('build', '--manifest-path', $sandboxManifest, '--target', 'x86_64-pc-windows-msvc', '--release', '--locked')
        if ($Offline) { $args += '--offline' }
        Invoke-Checked 'cargo' $args
        $SandboxLauncher = Join-Path $cargoTarget 'x86_64-pc-windows-msvc/release/finboard-research-sandbox.exe'
    }
    Copy-Item -LiteralPath (Join-Path $repo 'desktop/ui') -Destination $stage -Recurse
    Copy-Item -LiteralPath (Join-Path $repo 'desktop/package.json'), (Join-Path $repo 'desktop/package-lock.json') -Destination $stage
    Get-ChildItem -LiteralPath (Join-Path $repo 'desktop/src-tauri') -Force |
        Where-Object Name -NotIn @('target', 'resources', 'tauri.offline.conf.json', 'gen') |
        ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $tauri -Recurse }
    $null = New-Item -ItemType Directory -Path (Join-Path $tauri 'permissions/autogenerated'), (Join-Path $tauri 'gen/schemas') -Force
    $args = @((Join-Path $repo 'scripts/package_research_native_runtime.py'), $edition,
        '--config', $config, '--version', $Version, '--cache', $inputs)
    if ($SandboxLauncher) { $args += @('--sandbox-launcher', (Resolve-Path -LiteralPath $SandboxLauncher).Path) }
    if ($WebDist) { $args += @('--web-dist', (Resolve-Path -LiteralPath $WebDist).Path) }
    if ($StarterZip) { $args += @('--starter', (Resolve-Path -LiteralPath $StarterZip).Path) }
    if ($Offline) { $args += '--offline' }
    if ($Preview) { $args += '--preview' }
    Invoke-Checked $PythonExe $args
    $manifestPath = Join-Path $edition 'native-runtime.json'
    $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
    $sha256 = [Security.Cryptography.SHA256]::Create()
    try {
        $manifestHash = [BitConverter]::ToString($sha256.ComputeHash([IO.File]::ReadAllBytes($manifestPath))).Replace('-', '').ToLowerInvariant()
    } finally { $sha256.Dispose() }

    $npm = (Get-Command npm.cmd -CommandType Application | Select-Object -First 1).Source
    $fallbackMsi = Join-Path $scratch 'local-preview.msi'
    $iceSkipped = $false
    Push-Location -LiteralPath $stage
    try {
        $npmArgs = @('ci', '--no-audit', '--no-fund')
        $buildArgs = @('run', 'build', '--', '--ci', '--', '--locked')
        if ($Offline) {
            $npmArgs += '--offline'
            $buildArgs += '--offline'
        }
        Invoke-Checked $npm $npmArgs
        $builtAfter = [DateTime]::UtcNow
        if ($Preview -and !$env:CI) {
            $iceSkipped = Invoke-LocalPreviewBuild $npm $buildArgs $cargoTarget $fallbackMsi
        } else {
            Invoke-Checked $npm $buildArgs
        }
    } finally { Pop-Location }
    $built = @(
        if ($iceSkipped) {
            Get-Item -LiteralPath $fallbackMsi
        } else {
            $bundleDir = Join-Path $cargoTarget 'x86_64-pc-windows-msvc/release/bundle/msi'
            Get-ChildItem -LiteralPath $bundleDir -File -Filter "*_$($Version)_*.msi" |
                Where-Object LastWriteTimeUtc -GE $builtAfter
        }
    )
    if ($built.Count -ne 1) { throw "Expected one newly built x64 MSI for $Version." }
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $database = $installer.OpenDatabase($built[0].FullName, 0)
    $view = $database.OpenView("SELECT Value FROM Property WHERE Property = 'ProductVersion'")
    try {
        $view.Execute()
        if ($view.Fetch().StringData(1) -cne $Version) { throw "MSI ProductVersion differs from $Version." }
    } finally {
        $view.Close()
        foreach ($item in @($view, $database, $installer)) {
            [Runtime.InteropServices.Marshal]::FinalReleaseComObject($item) | Out-Null
        }
    }

    $stem = if ($Preview) { "FinDashboard-Research-Native-Preview-$Version" } else { "FinDashboard-Research-Native-$Version" }
    $msi = Join-Path $scratch "$stem-windows-amd64.msi"
    Move-Item -LiteralPath $built[0].FullName -Destination $msi
    $starter = Join-Path $scratch 'synthetic-starter-v1.zip'
    Copy-Item -LiteralPath (Join-Path $edition 'starter.zip') -Destination $starter
    $receipt = Join-Path $scratch 'desktop-native-candidate.json'
    @{
        schema_version = 1; channel = $manifest.channel; backend = $manifest.backend
        checkout_commit = $manifest.source_revision; msi_version = $Version
        runtime_manifest_sha256 = $manifestHash
        sources = $manifest.sources; lock_sha256 = $manifest.lock_sha256
        sandbox_launcher_included = [bool]$SandboxLauncher
        wix_ice_validation = if ($iceSkipped) { 'unavailable' } else { 'passed' }
    } | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $receipt -Encoding utf8
    if ('bundle' -in $selected) {
        $bundle = Join-Path $scratch "$stem-artifacts.zip"
        Invoke-Checked $PythonExe @((Join-Path $repo 'scripts/package_research_desktop_candidate.py'),
            $bundle, $msi, $starter, $receipt)
        Copy-Item -LiteralPath $bundle -Destination $artifactDir
    }
    if ('msi' -in $selected) {
        Copy-Item -LiteralPath $msi, $receipt -Destination $artifactDir
    }
    if ('starter' -in $selected) { Copy-Item -LiteralPath $starter -Destination $artifactDir }
    Get-ChildItem -LiteralPath $artifactDir -File
    if ($KeepResources) { Write-Host "Native edition resources: $edition" }
} finally {
    if ($lock) { $lock.Dispose() }
    $env:CARGO_TARGET_DIR = $oldTarget
    $env:TEMP = $oldTemp
    $env:TMP = $oldTmp
    if (!$KeepResources) {
        $resolved = (Resolve-Path -LiteralPath $scratch).Path
        $work = (Resolve-Path -LiteralPath $scratchRoot).Path
        if ([IO.Path]::GetDirectoryName($resolved) -ceq $work -and
            !((Get-Item -LiteralPath $resolved).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            Remove-Item -LiteralPath $resolved -Recurse -Force
        }
    }
}
