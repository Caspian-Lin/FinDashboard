#requires -Version 5.1
[CmdletBinding()]
param(
    [ValidatePattern('^250\.(0|[1-9]\d{0,2})\.(0|[1-9]\d{0,4})$')]
    [string]$Version,
    [string]$AppImage,
    [string]$Products = 'msi,starter,bundle,zip',
    [string]$WebDist,
    [string]$StarterZip,
    [string]$OutputDirectory,
    [string]$CacheDirectory,
    [string]$CargoTargetDirectory,
    [string]$PythonExe
)

$ErrorActionPreference = 'Stop'
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) { throw 'Local desktop packaging requires Windows x64.' }
$selected = @($Products -split ',' | ForEach-Object { $_.Trim().ToLowerInvariant() } | Select-Object -Unique)
if (!$selected.Count -or ($selected | Where-Object { $_ -cnotin @('msi', 'starter', 'bundle', 'zip') })) {
    throw 'PRODUCTS must contain one or more of msi,starter,bundle,zip.'
}
$needsMsi = 'msi' -in $selected -or 'bundle' -in $selected
$needsStarter = $needsMsi -or 'starter' -in $selected
$needsImage = $needsMsi -or 'zip' -in $selected

function Invoke-Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program exited with code $LASTEXITCODE." }
}

function Resolve-BuildPath([string]$Path) {
    $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Path)
}

$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$gitDirectory = Invoke-Checked 'git' @('-C', $repo, 'rev-parse', '--path-format=absolute', '--git-common-dir')
$primary = Split-Path -Parent $gitDirectory
if (!$OutputDirectory) { $OutputDirectory = Join-Path $primary '.tmp/desktop-msi-local' }
if (!$CacheDirectory) { $CacheDirectory = Join-Path $env:LOCALAPPDATA 'FinDashboard/DesktopBuild' }
$output = Resolve-BuildPath $OutputDirectory
$cache = Resolve-BuildPath $CacheDirectory
if (!$CargoTargetDirectory) { $CargoTargetDirectory = $env:CARGO_TARGET_DIR }
if (!$CargoTargetDirectory) { $CargoTargetDirectory = Join-Path $cache 'target' }
$cargoTarget = Resolve-BuildPath $CargoTargetDirectory

function Reserve-BuildVersion {
    $counter = Join-Path $cache 'last-version.txt'
    $lock = [IO.File]::Open((Join-Path $cache 'version.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    try {
        $versions = @([version]'250.0.0')
        if (Test-Path -LiteralPath $counter -PathType Leaf) {
            $versions += [version]([IO.File]::ReadAllText($counter).Trim())
        }
        $versions += @(Get-ChildItem -LiteralPath $output -Directory |
            Where-Object Name -Match '^250\.\d{1,3}\.\d{1,5}$' | ForEach-Object { [version]$_.Name })
        $uninstall = @(
            'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
            'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
            'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
        )
        $versions += @(Get-ItemProperty -Path $uninstall -ErrorAction SilentlyContinue |
            Where-Object DisplayName -CEQ 'FinDashboard Research Preview' |
            ForEach-Object { [version]$_.DisplayVersion })
        $last = $versions | Sort-Object -Descending | Select-Object -First 1
        if ($Version) { $next = [version]$Version }
        elseif ($last.Build -eq 65535) { $next = [version]::new(250, $last.Minor + 1, 0) }
        else { $next = [version]::new(250, $last.Minor, $last.Build + 1) }
        if ($next.Minor -gt 255 -or $next.Build -gt 65535) {
            throw 'An MSI version must fit 250.[0-255].[0-65535].'
        }
        if ($next -le $last) { throw "Use a version greater than $last. Each build reserves its own version." }
        $stagedCounter = "$counter.$PID.tmp"
        [IO.File]::WriteAllText($stagedCounter, "$next")
        if ([IO.File]::Exists($counter)) {
            [IO.File]::Replace($stagedCounter, $counter, [NullString]::Value)
        } else {
            [IO.File]::Move($stagedCounter, $counter)
        }
        $null = New-Item -ItemType Directory -Path (Join-Path $output "$next")
        return "$next"
    } finally { $lock.Dispose() }
}

function Find-LocalImageId([string]$Image) {
    # Windows PowerShell can report redirected native stderr as PowerShell errors.
    $ErrorActionPreference = 'Continue'
    $imageId = & docker image inspect --format '{{.Id}}' -- $Image 2>$null
    if ($LASTEXITCODE -eq 0) { $imageId }
}

function Get-LocalResearchImage {
    $previews = foreach ($line in (Invoke-Checked 'docker' @('image', 'ls', '--format', '{{.Repository}}:{{.Tag}}'))) {
        if ($line -cmatch '^(?:finboard-research-desktop/app|finboard-research-local):preview-(250\.\d{1,3}\.\d{1,5})$') {
            [pscustomobject]@{ reference = $line; version = [version]$Matches[1] }
        }
    }
    $latest = $previews | Sort-Object version -Descending | Select-Object -First 1
    if ($latest) { return $latest.reference }
    if (Find-LocalImageId 'finboard-research:local') { return 'finboard-research:local' }
    throw 'No local research image found. Supply APP_IMAGE=<locally available image>.'
}

function Initialize-MsiTools {
    $tools = Join-Path $cache 'tools'
    if (!$env:CARGO_HOME -and (Test-Path -LiteralPath (Join-Path $tools 'cargo'))) {
        $env:CARGO_HOME = Join-Path $tools 'cargo'
    }
    if (!$env:RUSTUP_HOME -and (Test-Path -LiteralPath (Join-Path $tools 'rustup'))) {
        $env:RUSTUP_HOME = Join-Path $tools 'rustup'
    }
    if (!$env:NPM_CONFIG_CACHE -and (Test-Path -LiteralPath (Join-Path $tools 'npm-cache'))) {
        $env:NPM_CONFIG_CACHE = Join-Path $tools 'npm-cache'
    }
    if ($env:CARGO_HOME) { $env:PATH = "$(Join-Path $env:CARGO_HOME 'bin');$env:PATH" }
    if (!$env:VCToolsInstallDir -or $env:VSCMD_ARG_TGT_ARCH -cne 'x64') {
        $vswhere = Join-Path (Get-Item 'Env:ProgramFiles(x86)').Value 'Microsoft Visual Studio/Installer/vswhere.exe'
        if (!(Test-Path -LiteralPath $vswhere -PathType Leaf)) { throw 'Install Visual Studio C++ Build Tools.' }
        $vs = Invoke-Checked $vswhere @('-latest', '-products', '*', '-requires',
            'Microsoft.VisualStudio.Component.VC.Tools.x86.x64', '-property', 'installationPath')
        if (!$vs) { throw 'Install Visual Studio C++ Build Tools for x64.' }
        & (Join-Path $vs 'Common7/Tools/Launch-VsDevShell.ps1') -Arch amd64 -HostArch amd64 -SkipAutomaticLocation | Out-Null
    }
    $null = Get-Command cargo.exe -CommandType Application
    $null = Get-Command rustc.exe -CommandType Application
    $wix = Join-Path $cargoTarget '.tauri/WixTools314'
    $files = @('candle.exe', 'candle.exe.config', 'darice.cub', 'light.exe', 'light.exe.config',
        'wconsole.dll', 'winterop.dll', 'wix.dll', 'WixUIExtension.dll', 'WixUtilExtension.dll')
    foreach ($file in $files) {
        if (!(Test-Path -LiteralPath (Join-Path $wix $file) -PathType Leaf)) {
            throw "WiX cache lacks $file under '$wix'. Supply a prepared CARGO_TARGET_DIR."
        }
    }
}

function Publish-Artifact([string]$Path) {
    $name = Split-Path -Leaf $Path
    $temporary = Join-Path $artifactDir ".$name.part"
    try {
        [IO.File]::Copy($Path, $temporary)
        [IO.File]::Move($temporary, (Join-Path $artifactDir $name))
    } finally {
        if ([IO.File]::Exists($temporary)) { [IO.File]::Delete($temporary) }
    }
}

$null = New-Item -ItemType Directory -Path $cache, $output -Force
$Version = Reserve-BuildVersion
$artifactDir = Join-Path $output $Version
$runRoot = Join-Path $cache 'runs'
$id = [guid]::NewGuid().ToString('N')
$work = Join-Path $runRoot "$Version-$id"
$null = New-Item -ItemType Directory -Path $work -Force
Write-Host "Desktop build $Version -> $artifactDir"

$stem = "FinDashboard-Research-Local-Preview-$Version"
$starter = Join-Path $work 'synthetic-starter-v1.zip'
$zipTag = "finboard-research-local:preview-$Version"
$webBaseTag = "finboard-research-desktop/local-web-base:$id"
$webBuildTag = "finboard-research-desktop/local-web-build:$id"
$temporaryImages = @()
$buildLock = $null
$oldTarget = $env:CARGO_TARGET_DIR

try {
    if (!$PythonExe) {
        $PythonExe = Join-Path $primary '.venv/Scripts/python.exe'
        if (!(Test-Path -LiteralPath $PythonExe -PathType Leaf)) { $PythonExe = 'python' }
    }
    $python = (Get-Command $PythonExe -CommandType Application | Select-Object -First 1).Source
    Invoke-Checked $python @('-c', "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 'Python 3.11 or later is required.')")
    if ($needsStarter) {
        if ($StarterZip) { Copy-Item -LiteralPath (Resolve-Path -LiteralPath $StarterZip).Path -Destination $starter }
        else {
            Push-Location -LiteralPath $repo
            try { Invoke-Checked $python @('-m', 'scripts.build_research_starter', $starter) }
            finally { Pop-Location }
        }
        if ('starter' -in $selected) { Publish-Artifact $starter }
    }
    if ($needsImage) {
        if ((Invoke-Checked 'docker' @('info', '--format', '{{.OSType}}')) -cne 'linux') {
            throw 'Select Docker Desktop Linux containers before packaging.'
        }
        if (!$AppImage) { $AppImage = Get-LocalResearchImage }
        $imageInfo = Invoke-Checked 'docker' @('image', 'inspect', '--format', '{{.Id}} {{.Os}}/{{.Architecture}}', '--', $AppImage)
        if ($imageInfo -cnotmatch '^(sha256:[0-9a-f]{64}) linux/amd64$') {
            throw "APP_IMAGE must be a locally available Linux amd64 image."
        }
        $appId = $Matches[1]
        $packageImage = $appId
        if ($WebDist) {
            $webSource = (Resolve-Path -LiteralPath $WebDist).Path
            if (!(Test-Path -LiteralPath (Join-Path $webSource 'index.html') -PathType Leaf)) {
                throw 'WEB_DIST must contain a built research edition with index.html.'
            }
            if (((Invoke-Checked 'docker' @('buildx', 'inspect')) -join [Environment]::NewLine) -cnotmatch '(?m)^Driver:\s+docker\s*$') {
                throw 'WEB_DIST requires the Docker builder that shares the local image store.'
            }
            $runtimeUser = Invoke-Checked 'docker' @('image', 'inspect', '--format', '{{.Config.User}}', '--', $appId)
            if ($runtimeUser -cnotmatch '^[A-Za-z0-9_.-]+(:[A-Za-z0-9_.-]+)?$') {
                throw 'WEB_DIST requires a runtime image with an explicit Linux user.'
            }
            $context = (New-Item -ItemType Directory -Path (Join-Path $work 'web-context')).FullName
            Copy-Item -LiteralPath $webSource -Destination (Join-Path $context 'web') -Recurse
            @"
FROM $webBaseTag
USER root
RUN rm -rf /opt/finboard/web
COPY web/ /opt/finboard/web/
USER $runtimeUser
"@ | Set-Content -LiteralPath (Join-Path $context 'Dockerfile') -Encoding ascii
            Invoke-Checked 'docker' @('image', 'tag', '--', $appId, $webBaseTag)
            $temporaryImages += $webBaseTag
            Invoke-Checked 'docker' @('buildx', 'build', '--platform', 'linux/amd64', '--network', 'none',
                '--pull=false', '--load', '--tag', $webBuildTag, $context)
            $temporaryImages += $webBuildTag
            $packageImage = Invoke-Checked 'docker' @('image', 'inspect', '--format', '{{.Id}}', '--', $webBuildTag)
        }
    }
    if ('zip' -in $selected) {
        $zip = Join-Path $work "$stem-windows-amd64.zip"
        Invoke-Checked $python @((Join-Path $repo 'scripts/package_research_edition.py'), $zip, $zipTag, '--local-image')
        $existing = Find-LocalImageId $zipTag
        if (!$existing) {
            Invoke-Checked 'docker' @('image', 'tag', '--', $packageImage, $zipTag)
            $temporaryImages += $zipTag
        } elseif ($existing -cne $packageImage) {
            throw "The local ZIP image tag '$zipTag' points to a different image."
        }
        Publish-Artifact $zip
        $temporaryImages = @($temporaryImages | Where-Object { $_ -cne $zipTag })
    }
    if ($needsMsi) {
        $checkoutCommit = Invoke-Checked 'git' @('-C', $repo, 'rev-parse', 'HEAD')
        $checkoutDirty = [bool](Invoke-Checked 'git' @('-C', $repo, 'status', '--porcelain'))
        Initialize-MsiTools
        $env:CARGO_TARGET_DIR = $cargoTarget
        $buildLock = [IO.File]::Open((Join-Path $cargoTarget '.finboard-local-msi.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
        $stage = Join-Path $work 'desktop'
        $tauri = Join-Path $stage 'src-tauri'
        $resources = Join-Path $tauri 'resources/edition'
        $config = Join-Path $tauri 'tauri.offline.conf.json'
        $null = New-Item -ItemType Directory -Path $tauri
        Copy-Item -LiteralPath (Join-Path $repo 'desktop/ui') -Destination $stage -Recurse
        Copy-Item -LiteralPath (Join-Path $repo 'desktop/package.json'), (Join-Path $repo 'desktop/package-lock.json') -Destination $stage
        Get-ChildItem -LiteralPath (Join-Path $repo 'desktop/src-tauri') -Force |
            Where-Object Name -NotIn @('target', 'resources', 'tauri.offline.conf.json', 'gen') |
            ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $tauri -Recurse }
        $null = New-Item -ItemType Directory -Path (Join-Path $tauri 'permissions/autogenerated'), (Join-Path $tauri 'gen/schemas') -Force
        Invoke-Checked $python @((Join-Path $repo 'scripts/package_research_desktop.py'), $resources, '--config', $config,
            '--starter', $starter, '--app-image', $packageImage, '--version', $Version, '--preview')

        $npm = (Get-Command npm.cmd -CommandType Application | Select-Object -First 1).Source
        Push-Location -LiteralPath $stage
        try {
            Invoke-Checked $npm @('ci', '--offline', '--no-audit', '--no-fund')
            $builtAfter = [DateTime]::UtcNow
            Invoke-Checked $npm @('run', 'build', '--', '--ci', '--', '--locked', '--offline')
        } finally { Pop-Location }

        $bundleDir = Join-Path $cargoTarget 'x86_64-pc-windows-msvc/release/bundle/msi'
        $bundled = @(Get-ChildItem -LiteralPath $bundleDir -File -Filter "*_$($Version)_*.msi" |
            Where-Object LastWriteTimeUtc -GE $builtAfter)
        if ($bundled.Count -ne 1) { throw "Expected one newly built x64 MSI for $Version in '$bundleDir'." }
        $installer = New-Object -ComObject WindowsInstaller.Installer
        $database = $installer.OpenDatabase($bundled[0].FullName, 0)
        $view = $database.OpenView("SELECT Value FROM Property WHERE Property = 'ProductVersion'")
        try {
            $view.Execute()
            $actualVersion = $view.Fetch().StringData(1)
        } finally {
            $view.Close()
            [Runtime.InteropServices.Marshal]::FinalReleaseComObject($view) | Out-Null
            [Runtime.InteropServices.Marshal]::FinalReleaseComObject($database) | Out-Null
            [Runtime.InteropServices.Marshal]::FinalReleaseComObject($installer) | Out-Null
        }
        if ($actualVersion -cne $Version) { throw "MSI ProductVersion $actualVersion does not match $Version." }
        $msi = Join-Path $work "$stem-windows-amd64.msi"
        Move-Item -LiteralPath $bundled[0].FullName -Destination $msi
        if ('msi' -in $selected) { Publish-Artifact $msi }
        if ('bundle' -in $selected) {
            $manifest = Get-Content -LiteralPath (Join-Path $resources 'offline-manifest.json') -Raw | ConvertFrom-Json
            $candidate = Join-Path $work 'desktop-local-candidate.json'
            $candidateJson = @{
                schema_version = 1; channel = $manifest.channel
                checkout_commit = $checkoutCommit; checkout_dirty = $checkoutDirty
                input_app_image = $AppImage; input_app_image_id = $appId; web_rebuilt = [bool]$WebDist
                images = $manifest.images; archive_sha256 = $manifest.archive_sha256
                msi_version = $Version
            } | ConvertTo-Json -Depth 8
            [IO.File]::WriteAllText($candidate, $candidateJson)
            $archive = Join-Path $work "$stem-artifacts.zip"
            Invoke-Checked $python @((Join-Path $repo 'scripts/package_research_desktop_candidate.py'),
                $archive, $msi, $starter, $candidate)
            Publish-Artifact $archive
        }
    }
    Get-ChildItem -LiteralPath $artifactDir -File
} finally {
    if ($buildLock) { $buildLock.Dispose() }
    $env:CARGO_TARGET_DIR = $oldTarget
    foreach ($tag in $temporaryImages) { & docker image rm -- $tag | Out-Null }
    $resolvedWork = (Resolve-Path -LiteralPath $work).Path
    $resolvedRuns = (Resolve-Path -LiteralPath $runRoot).Path
    if ([IO.Path]::GetDirectoryName($resolvedWork) -ceq $resolvedRuns -and
        !((Get-Item -LiteralPath $resolvedWork).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        Remove-Item -LiteralPath $resolvedWork -Recurse -Force
    }
}
