#requires -Version 5.1
[CmdletBinding()]
param(
    [ValidatePattern('^\d+\.\d+\.\d+(-alpha\.[1-9]\d*)?$')]
    [string]$Version,
    [string]$Products = 'msix,starter,bundle',
    [string]$PythonExe,
    [string]$UvExe = 'uv.exe',
    [ValidatePattern('^[0-9a-fA-F]{40}$')]
    [string]$SigningThumbprint = $env:FINBOARD_MSIX_SIGNING_THUMBPRINT,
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
    throw 'The native research desktop MSIX must be built on Windows x64.'
}
if ($SkipSandbox -and $SandboxLauncher) { throw 'Choose a launcher or skip the sandbox.' }
if (!$Preview -and !$Version) { throw 'A release build requires an explicit -Version.' }
if ($Version -match '-alpha\.' -and ($Preview -or !$SigningThumbprint)) {
    throw 'An alpha upgrade must use the signed release package identity.'
}
$selected = @($Products -split ',' | ForEach-Object { $_.Trim().ToLowerInvariant() } | Select-Object -Unique)
if (!$selected.Count -or ($selected | Where-Object { $_ -cnotin @('msix', 'starter', 'bundle') })) {
    throw 'PRODUCTS must contain one or more of msix,starter,bundle.'
}
$needsMsix = 'msix' -in $selected -or 'bundle' -in $selected

function Invoke-Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program exited with code $LASTEXITCODE." }
}

function Write-MsixManifest([string]$Directory, [string]$Tauri, [string]$Publisher) {
    [xml]$package = Get-Content -LiteralPath (Join-Path $Tauri 'windows/AppxManifest.xml') -Raw
    $identity = $package.Package.Identity
    $identity.Publisher = $Publisher
    $identity.Version = $msixVersion
    if ($Preview) {
        $identity.Name = 'FinDashboard.Research.Preview'
        $name = 'FinDashboard Research Preview'
        $package.Package.Properties.DisplayName = $name
        $package.Package.Applications.Application.VisualElements.DisplayName = $name
        $package.Package.Applications.Application.VisualElements.Description = $name
    }
    $package.Save((Join-Path $Directory 'AppxManifest.xml'))
    $assets = (New-Item -ItemType Directory -Path (Join-Path $Directory 'Assets')).FullName
    Add-Type -AssemblyName System.Drawing
    # The app icon embeds its 256x256 image as PNG. Windows PowerShell 5.1
    # cannot convert these ICO frames with Icon.ToBitmap().
    $icon = [IO.File]::ReadAllBytes((Join-Path $Tauri 'icons/icon.ico'))
    $count = [BitConverter]::ToUInt16($icon, 4)
    $frame = 0..($count - 1) | ForEach-Object { 6 + 16 * $_ } |
        Where-Object { $icon[$_] -eq 0 -and $icon[$_ + 1] -eq 0 } | Select-Object -First 1
    if (!$frame) { throw 'The application icon must have a 256x256 PNG frame.' }
    $length = [BitConverter]::ToInt32($icon, $frame + 8)
    $offset = [BitConverter]::ToInt32($icon, $frame + 12)
    $source = [IO.MemoryStream]::new($icon, $offset, $length, $false)
    try {
        $image = [Drawing.Image]::FromStream($source)
        try {
            foreach ($asset in @(@('StoreLogo', 50), @('Square44x44Logo', 44), @('Square150x150Logo', 150))) {
                $bitmap = [Drawing.Bitmap]::new($image, [int]$asset[1], [int]$asset[1])
                try { $bitmap.Save((Join-Path $assets ($asset[0] + '.png')), [Drawing.Imaging.ImageFormat]::Png) }
                finally { $bitmap.Dispose() }
            }
        } finally { $image.Dispose() }
    } finally { $source.Dispose() }
    return $identity.Name
}

function Resolve-BuildPath([string]$Path) {
    $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Path)
}

function Initialize-NativeToolchain {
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

if ($needsMsix -or (!$PythonExe -and !$StarterZip)) {
    $UvExe = (Get-Command $UvExe -CommandType Application | Select-Object -First 1).Source
    Invoke-Checked $UvExe @('--version') | Out-Host
}
if ($needsMsix) {
    if (!$Preview -and !$SigningThumbprint) { throw 'A release MSIX requires FINBOARD_MSIX_SIGNING_THUMBPRINT.' }
    $sdk = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Windows Kits/10/bin'
    $sdkTools = Get-ChildItem -LiteralPath $sdk -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '^\d+(\.\d+){3}$' -and (Test-Path -LiteralPath (Join-Path $_.FullName 'x64/makeappx.exe')) } |
        Sort-Object { [version]$_.Name } -Descending | Select-Object -First 1
    if (!$sdkTools) { throw 'MakeAppx.exe was not found. Install the Windows SDK for x64.' }
    $makeAppx = Join-Path $sdkTools.FullName 'x64/makeappx.exe'
    $publisher = 'CN=FinDashboard Preview, OID.2.25.311729368913984317654407730594956997722=1'
    if ($SigningThumbprint) {
        $signTool = Join-Path $sdkTools.FullName 'x64/signtool.exe'
        $certificate = Get-Item -LiteralPath "Cert:\CurrentUser\My\$SigningThumbprint"
        if (!$certificate.HasPrivateKey) { throw 'The MSIX signing certificate must have a private key.' }
        $publisher = $certificate.Subject
    }
    $lockArgs = @('--directory', $repo, 'lock', '--check')
    if ($Offline) { $lockArgs += '--offline' }
    Invoke-Checked $UvExe $lockArgs | Out-Host
    Initialize-NativeToolchain
}
if (!$OutputDirectory) { $OutputDirectory = Join-Path $repo '.tmp/desktop-native-msix' }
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
$msixVersion = if ($Version -match '^(\d+\.\d+\.\d+)-alpha\.(\d+)$') {
    "$($Matches[1]).$($Matches[2])"
} else {
    "$Version.0"
}
$parts = [version]$msixVersion
if ($parts.Major -gt 65535 -or $parts.Minor -gt 65535 -or $parts.Build -gt 65535 -or $parts.Revision -gt 65535) {
    throw 'Each product version component must fit the MSIX range 0-65535.'
}
$artifactDir = Join-Path $output $Version
if (Test-Path -LiteralPath $artifactDir) { throw "Choose an unused output version: $artifactDir" }

# Reserve an output version across builds even when they use different Cargo directories.
$null = New-Item -ItemType Directory -Path $artifactDir
if (!$needsMsix) {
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
                Invoke-Checked $UvExe $uvArgs
            }
        } finally { Pop-Location }
    }
    Get-Item -LiteralPath $starter
    return
}
if (!$PythonExe) { $PythonExe = Invoke-Checked $UvExe @('--directory', $repo, 'python', 'find', '3.12') }
if (!$CargoTargetDirectory) { $CargoTargetDirectory = $env:CARGO_TARGET_DIR }
if (!$CargoTargetDirectory) { $CargoTargetDirectory = Join-Path $cache 'target' }
$cargoTarget = Resolve-BuildPath $CargoTargetDirectory
$inputs = Join-Path $cache 'downloads'
$scratchRoot = Join-Path $cache 'work'
$scratch = Join-Path $scratchRoot ([guid]::NewGuid().ToString('N'))
$stage = Join-Path $scratch 'desktop'
$tauri = Join-Path $stage 'src-tauri'
$packageDir = Join-Path $scratch 'package'
$edition = Join-Path $packageDir 'edition'
$config = Join-Path $tauri 'tauri.offline.conf.json'
$buildTemp = Join-Path $scratch 'temp'
$null = New-Item -ItemType Directory -Path $cargoTarget, $tauri, $buildTemp -Force
$oldTarget = $env:CARGO_TARGET_DIR
$oldTemp = $env:TEMP
$oldTmp = $env:TMP
$lock = $null

try {
    $lock = [IO.File]::Open((Join-Path $cargoTarget '.finboard-native-msix.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    $env:CARGO_TARGET_DIR = $cargoTarget
    # Build tools create temporary files in child processes. Keep them with the build scratch files.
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
        '--config', $config, '--version', $Version, '--cache', $inputs, '--uv', $UvExe)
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
    Push-Location -LiteralPath $stage
    try {
        $npmArgs = @('ci', '--no-audit', '--no-fund')
        $buildArgs = @('run', 'build', '--', '--ci', '--', '--locked')
        if ($Offline) {
            $npmArgs += '--offline'
            $buildArgs += '--offline'
        }
        Invoke-Checked $npm $npmArgs
        Invoke-Checked $npm $buildArgs
    } finally { Pop-Location }
    $stem = if ($Preview) { "FinDashboard-Research-Native-Preview-$Version" } else { "FinDashboard-Research-Native-$Version" }
    $msix = Join-Path $scratch "$stem-windows-amd64.msix"
    $binary = Join-Path $cargoTarget 'x86_64-pc-windows-msvc/release/finboard-research-desktop.exe'
    Copy-Item -LiteralPath $binary -Destination $packageDir
    $packageIdentity = Write-MsixManifest $packageDir $tauri $publisher
    Invoke-Checked $makeAppx @('pack', '/d', $packageDir, '/p', $msix, '/h', 'SHA256') |
        Where-Object { $_ -match '\S' -and $_ -notmatch '^\s*Processing ' } | Out-Host
    if ($SigningThumbprint) {
        Invoke-Checked $signTool @('sign', '/sha1', $SigningThumbprint, '/fd', 'SHA256', $msix) | Out-Host
        Invoke-Checked $signTool @('verify', '/pa', $msix) | Out-Host
    }
    $starter = Join-Path $scratch 'synthetic-starter-v1.zip'
    Copy-Item -LiteralPath (Join-Path $edition 'starter.zip') -Destination $starter
    $receipt = Join-Path $scratch 'desktop-native-candidate.json'
    @{
        schema_version = 2; channel = $manifest.channel; backend = $manifest.backend
        checkout_commit = $manifest.source_revision; msix_version = $msixVersion
        product_version = $Version
        runtime_manifest_sha256 = $manifestHash
        sources = $manifest.sources; lock_sha256 = $manifest.lock_sha256
        sandbox_launcher_included = [bool]$SandboxLauncher
        msix_identity = $packageIdentity; msix_signed = [bool]$SigningThumbprint
    } | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $receipt -Encoding utf8
    if ('bundle' -in $selected) {
        $bundle = Join-Path $scratch "$stem-artifacts.zip"
        Invoke-Checked $PythonExe @((Join-Path $repo 'scripts/package_research_desktop_candidate.py'),
            $bundle, $msix, $starter, $receipt)
        Copy-Item -LiteralPath $bundle -Destination $artifactDir
    }
    if ('msix' -in $selected) {
        Copy-Item -LiteralPath $msix, $receipt -Destination $artifactDir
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
    if (!(Get-ChildItem -LiteralPath $artifactDir -Force | Select-Object -First 1)) {
        [IO.Directory]::Delete($artifactDir)
    }
}
