#requires -Version 7.4
<#
.SYNOPSIS
Exercises the installed Tauri manager in a disposable Windows user session.
.EXAMPLE
./scripts/test_research_native_tauri.ps1 -IsolatedRunner -Msix .tmp/current.msix -EvidenceDirectory .tmp/tauri-evidence
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Msix,
    [Parameter(Mandatory = $true)][string]$EvidenceDirectory,
    [switch]$DisconnectDuringClean,
    [switch]$IsolatedRunner
)

$ErrorActionPreference = 'Stop'
if (!$IsWindows -or !$IsolatedRunner) {
    throw 'Use -IsolatedRunner on a disposable Windows test machine.'
}
if ($DisconnectDuringClean -and $env:RUNNER_ENVIRONMENT -cne 'github-hosted') {
    throw 'Network disconnection is only supported on a disposable GitHub-hosted runner.'
}
$researchNames = @('FinDashboard Research', 'FinDashboard Research Preview')
$uninstallRoots = @(
    'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
)
function Get-LegacyResearchInstalls {
    Get-ItemProperty -Path $uninstallRoots -ErrorAction SilentlyContinue |
        Where-Object DisplayName -In $researchNames
}

if ((Get-LegacyResearchInstalls) -or (Get-AppxPackage -Name 'FinDashboard.Research*')) { throw 'The runner already has a Research edition installed.' }
if (Get-Process -Name 'finboard-research-desktop' -ErrorAction SilentlyContinue) {
    throw 'The runner already has a Research desktop process.'
}
$localRoot = Join-Path $env:LOCALAPPDATA 'FinDashboard'
$existingInstancePaths = @('Desktop', 'DesktopPreview', 'ResearchDesktop', 'ResearchDesktopPreview') |
    ForEach-Object { Join-Path $localRoot $_ }
$documents = [Environment]::GetFolderPath('MyDocuments', 'DoNotVerify')
if ($documents) { $existingInstancePaths += $researchNames | ForEach-Object { Join-Path $documents $_ } }
if ($existingInstancePaths | Where-Object { Test-Path -LiteralPath $_ }) {
    throw 'The runner contains existing Research instance data or workspaces.'
}
if ($env:FINBOARD_DESKTOP_TEST_ROOT -or $env:FINBOARD_DESKTOP_TEST_PROJECT) {
    throw 'Unset Desktop test-instance overrides before testing the installed application.'
}
function Read-MsixIdentity([string]$Path) {
    $archive = [IO.Compression.ZipFile]::OpenRead($Path)
    try {
        $reader = [IO.StreamReader]::new($archive.GetEntry('AppxManifest.xml').Open())
        try { [xml]$manifest = $reader.ReadToEnd() }
        finally { $reader.Dispose() }
        $identity = $manifest.Package.Identity
        if ($identity.Name -cnotin @('FinDashboard.Research', 'FinDashboard.Research.Preview') -or
            $identity.ProcessorArchitecture -cne 'x64' -or
            $identity.Version -notmatch '^\d+\.\d+\.\d+\.\d+$') {
            throw 'Expected a FinDashboard Research x64 MSIX.'
        }
        return @{
            Name = $identity.Name
            Version = $identity.Version
            Signed = $null -ne $archive.GetEntry('AppxSignature.p7x')
        }
    } finally { $archive.Dispose() }
}

$Msix = (Resolve-Path -LiteralPath $Msix).Path
$current = Read-MsixIdentity $Msix
$evidence = (New-Item -Path $EvidenceDirectory -ItemType Directory -Force).FullName
$preview = $current.Name -eq 'FinDashboard.Research.Preview'
$channel = if ($preview) { 'preview' } else { 'release' }
$stateName = if ($preview) { 'ResearchDesktopPreview' } else { 'ResearchDesktop' }
$instance = Join-Path $localRoot $stateName
$runtimeVersion = if ($current.Version -match '^(\d+\.\d+\.\d+)\.([1-9]\d*)$') {
    "$($Matches[1])-alpha.$($Matches[2])"
} else {
    $current.Version -replace '\.0$', ''
}

function Install-Candidate {
    if ($current.Signed) { Add-AppxPackage -Path $Msix }
    elseif ($preview) { Add-AppxPackage -Path $Msix -AllowUnsigned }
    else { throw 'A release MSIX must be signed.' }
    $installed = Get-AppxPackage -Name $current.Name
    if (!$installed -or "$($installed.Version)" -cne $current.Version) {
        throw "Expected the MSIX package registered at version $($current.Version)."
    }
    $manifest = Get-Content -LiteralPath (Join-Path $installed.InstallLocation 'edition/native-runtime.json') -Raw |
        ConvertFrom-Json
    if ($manifest.backend -cne 'windows-native' -or $manifest.channel -cne $channel -or
        $manifest.version -cne $runtimeVersion) {
        throw 'The installed Windows runtime must match the MSIX channel and version.'
    }
    return $installed
}

function Test-Tauri($Installed) {
    $options = @{
        ProbeExecutable = (Join-Path $Installed.InstallLocation 'finboard-research-desktop.exe')
        MsixPackageFullName = $Installed.PackageFullName
        EvidenceDirectory = (Join-Path $evidence 'current-clean-uia')
        IsolatedRunner = $true
        Mode = 'clean'
        ServicePort = $servicePort
        StateDirectory = (Join-Path $instance 'state')
        PythonExe = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
    }
    $witness = & (Join-Path $PSScriptRoot 'test_research_native_tauri_uia_session.ps1') @options | ConvertFrom-Json
    if (!$witness.ok -or !$witness.candidate_exited -or !$witness.interaction.stopped -or
        !$witness.interaction.restart_verified) {
        throw 'The interactive manager did not complete the UI Automation stage.'
    }
    if (Get-NetTCPConnection -State Listen -LocalPort $servicePort -ErrorAction SilentlyContinue) {
        throw 'The research service still has a listener after stopping and quitting.'
    }
    $witness.interaction
}

function Invoke-OfflinePhase([scriptblock]$Check) {
    if (!$DisconnectDuringClean) { return & $Check }
    $disconnected = @()
    try {
        foreach ($adapter in @(Get-NetAdapter | Where-Object Status -EQ 'Up')) {
            $disconnected += $adapter.InterfaceGuid
            $adapter | Disable-NetAdapter -Confirm:$false
        }
        if (Get-NetAdapter | Where-Object Status -EQ 'Up') {
            throw 'A network adapter remained connected during the offline test.'
        }
        $result = & $Check
        if (Get-NetAdapter | Where-Object Status -EQ 'Up') {
            throw 'A network adapter reconnected during the offline test.'
        }
        return $result
    } finally {
        if ($disconnected) {
            Get-NetAdapter | Where-Object InterfaceGuid -In $disconnected | Enable-NetAdapter -Confirm:$false
            $deadline = [DateTime]::UtcNow.AddSeconds(30)
            do {
                $available = Get-NetAdapter | Where-Object { $_.InterfaceGuid -in $disconnected -and $_.Status -eq 'Up' }
                if ($available) { break }
                Start-Sleep -Milliseconds 250
            } while ([DateTime]::UtcNow -lt $deadline)
            if (!$available) { throw 'The runner network adapter did not recover after the offline test.' }
        }
    }
}

function Test-CleanInstall {
    if ($DisconnectDuringClean) {
        $dockerDesktop = Get-ItemProperty -Path $uninstallRoots -ErrorAction SilentlyContinue |
            Where-Object DisplayName -EQ 'Docker Desktop'
        if ($dockerDesktop -or (Get-Service -Name 'com.docker.service' -ErrorAction SilentlyContinue)) {
            throw 'The offline Windows runner has Docker Desktop installed.'
        }
    }
    try {
        $cold = Invoke-OfflinePhase {
            $installed = Install-Candidate
            $cold = Test-Tauri $installed
            $deadline = [DateTime]::UtcNow.AddSeconds(45)
            while (((Test-Path -LiteralPath $instance) -or (Get-AppxPackage -Name $current.Name)) -and
                [DateTime]::UtcNow -lt $deadline) {
                Start-Sleep -Milliseconds 250
            }
            if ((Test-Path -LiteralPath $instance) -or (Get-AppxPackage -Name $current.Name)) {
                throw 'The manager did not purge the local instance and remove the MSIX registration.'
            }
            return $cold
        }
    } finally {
        Get-AppxPackage -Name $current.Name | Remove-AppxPackage
    }
    if ($DisconnectDuringClean) {
        @{ msix_version=$current.Version; docker_desktop_installed=$false; adapters_up=$false;
            restart_verified=$cold.restart_verified; uninstalled=$true } |
            ConvertTo-Json | Set-Content -LiteralPath (Join-Path $evidence 'offline-install.json') -Encoding UTF8
    }
    return $cold
}

$servicePort = if ($preview) { 8376 } else { 8276 }
$cold = Test-CleanInstall
@{
    msix_version = $current.Version
    cold_start_seconds = $cold.start_seconds
    restart_seconds = $cold.restart_seconds
    restart_verified = $cold.restart_verified
    offline_clean_verified = [bool]$DisconnectDuringClean
    research = $cold.research
    stopped = $cold.stopped
    uninstalled = $true
} | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $evidence 'tauri-verification.json') -Encoding utf8
