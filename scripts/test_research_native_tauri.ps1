#requires -Version 7.4
<#
.SYNOPSIS
Exercises the installed Tauri manager in a disposable Windows user session.
.EXAMPLE
./scripts/test_research_native_tauri.ps1 -IsolatedRunner -Msi .tmp/current.msi -EvidenceDirectory .tmp/tauri-evidence
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Msi,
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
function Get-ResearchInstalls {
    Get-ItemProperty -Path $uninstallRoots -ErrorAction SilentlyContinue |
        Where-Object DisplayName -In $researchNames
}

if (Get-ResearchInstalls) { throw 'The runner already has a Research edition installed.' }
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
function Read-MsiIdentity([string]$Path) {
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $database = $installer.OpenDatabase($Path, 0)
    $view = $database.OpenView('SELECT Property, Value FROM Property')
    try {
        [void]$view.Execute()
        $identity = @{}
        while ($record = $view.Fetch()) {
            $name = $record.StringData(1)
            if ($name -in @('ProductName', 'ProductCode', 'ProductVersion')) {
                $identity[$name] = $record.StringData(2)
            }
            [Runtime.InteropServices.Marshal]::FinalReleaseComObject($record) | Out-Null
        }
        if ($identity.Count -ne 3 -or $identity.ProductName -notin $researchNames) {
            throw 'Expected a FinDashboard Research MSI with a product identity and version.'
        }
        [void][guid]$identity.ProductCode
        return $identity
    } finally {
        [void]$view.Close()
        foreach ($entry in @($view, $database, $installer)) {
            [Runtime.InteropServices.Marshal]::FinalReleaseComObject($entry) | Out-Null
        }
    }
}

$Msi = (Resolve-Path -LiteralPath $Msi).Path
$current = Read-MsiIdentity $Msi

$evidence = (New-Item -Path $EvidenceDirectory -ItemType Directory -Force).FullName
$target = Join-Path $env:ProgramFiles ('FinDashboard-Tauri-E2E-' + [guid]::NewGuid().ToString('N'))
$exe = Join-Path $target 'finboard-research-desktop.exe'
$engine = Join-Path $env:WINDIR 'System32/msiexec.exe'
$preview = $current.ProductName -eq 'FinDashboard Research Preview'
$channel = if ($preview) { 'preview' } else { 'release' }
$stateName = if ($preview) { 'ResearchDesktopPreview' } else { 'ResearchDesktop' }
$instance = Join-Path $localRoot $stateName

function Invoke-Installer([string[]]$Arguments, [string]$LogName) {
    $log = Join-Path $evidence $LogName
    $quotedLog = '"' + $log + '"'
    $result = Start-Process -FilePath $engine -WindowStyle Hidden -Wait -PassThru -ArgumentList (
        $Arguments + @('/quiet', '/norestart', '/log', $quotedLog))
    if ($result.ExitCode -ne 0) { throw "Windows Installer exited with code $($result.ExitCode). See $log." }
}

function Install-Candidate([string]$Path, [hashtable]$Identity, [string]$Stage) {
    Invoke-Installer @('/i', ('"' + $Path + '"'), ('INSTALLDIR="' + $target + '"')) "$Stage-install.log"
    $installed = @(Get-ResearchInstalls)
    if ($installed.Count -ne 1 -or $installed[0].PSChildName -ne $Identity.ProductCode -or
        $installed[0].DisplayVersion -ne $Identity.ProductVersion) {
        throw "Expected one Research product registered at version $($Identity.ProductVersion)."
    }
    $manifest = Get-Content -LiteralPath (Join-Path $target 'edition/native-runtime.json') -Raw | ConvertFrom-Json
    if ($manifest.backend -cne 'windows-native' -or $manifest.channel -cne $channel -or
        $manifest.version -cne $Identity.ProductVersion) {
        throw 'The installed Windows runtime must match the MSI channel and version.'
    }
}

function Test-Tauri {
    $options = @{
        ProbeExecutable = $exe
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
    $uninstalled = $false
    try {
        Write-Host 'Verifying clean install, research and restart.'
        $cold = Invoke-OfflinePhase {
            Install-Candidate $Msi $current 'current-clean'
            $cold = Test-Tauri
            # The purge command closes the manager before its helper removes the WebView profile.
            $purgeDeadline = [DateTime]::UtcNow.AddSeconds(35)
            while ((Test-Path -LiteralPath $instance) -and [DateTime]::UtcNow -lt $purgeDeadline) {
                Start-Sleep -Milliseconds 250
            }
            if (Test-Path -LiteralPath $instance) { throw 'The clean-install fixture was not purged by the manager.' }
            return $cold
        }
        # The native fault and sandbox probes can run with the runner connected.
        # Keep this long step outside the adapter outage so evidence reaches GitHub Actions.
        Write-Host 'Verifying the installed runtime and sandbox with the runner connected.'
        $runtimeEvidence = Join-Path $evidence 'installed-runtime'
        & (Join-Path $PSScriptRoot 'test_installed_research_native_runtime.ps1') `
            -Executable $exe -EvidenceDirectory $runtimeEvidence | Out-Host
    } finally {
        if (Get-ResearchInstalls | Where-Object PSChildName -EQ $current.ProductCode) {
            Write-Host 'Verifying uninstall.'
            $uninstalled = Invoke-OfflinePhase {
                Invoke-Installer @('/x', $current.ProductCode) 'uninstall.log'
                $true
            }
        }
    }
    if (!$uninstalled -or (Get-ResearchInstalls) -or (Test-Path -LiteralPath $exe)) {
        throw 'Expected Windows Installer to remove the registered product and desktop executable.'
    }
    if (Test-Path -LiteralPath $instance) { throw 'MSI uninstall left a local Research instance.' }
    if ($DisconnectDuringClean) {
        @{ msi_version=$current.ProductVersion; docker_desktop_installed=$false; adapters_up=$false;
            restart_verified=$cold.restart_verified; uninstalled=$true } |
            ConvertTo-Json | Set-Content -LiteralPath (Join-Path $evidence 'offline-install.json') -Encoding UTF8
    }
    return $cold
}

$servicePort = if ($preview) { 8376 } else { 8276 }
$cold = Test-CleanInstall
@{
    msi_version = $current.ProductVersion
    cold_start_seconds = $cold.start_seconds
    restart_seconds = $cold.restart_seconds
    restart_verified = $cold.restart_verified
    offline_clean_verified = [bool]$DisconnectDuringClean
    research = $cold.research
    stopped = $cold.stopped
    uninstalled = $true
} | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $evidence 'tauri-verification.json') -Encoding utf8
