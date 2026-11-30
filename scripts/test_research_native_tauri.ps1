#requires -Version 7.4
<#
.SYNOPSIS
Exercises the installed Tauri manager in a disposable Windows user session.
.EXAMPLE
npm ci --prefix web
./scripts/test_research_native_tauri.ps1 -IsolatedRunner -Msi .tmp/current.msi -EvidenceDirectory .tmp/tauri-evidence
.EXAMPLE
./scripts/test_research_native_tauri.ps1 -IsolatedRunner -PreviousMsi .tmp/previous.msi -Msi .tmp/current.msi -EvidenceDirectory .tmp/upgrade-evidence
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Msi,
    [Parameter(Mandatory = $true)][string]$EvidenceDirectory,
    [string]$PreviousMsi,
    [switch]$IsolatedRunner
)

$ErrorActionPreference = 'Stop'
if (!$IsWindows -or !$IsolatedRunner) {
    throw 'Use -IsolatedRunner on a disposable Windows machine with an interactive user session.'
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
$webDirectory = Join-Path $PSScriptRoot '../web'
& node -e "require.resolve('playwright', { paths: [process.argv[1]] })" $webDirectory
if ($LASTEXITCODE -ne 0) { throw 'Install the pinned Web test dependencies with npm ci --prefix web.' }

function Read-MsiIdentity([string]$Path) {
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $database = $installer.OpenDatabase($Path, 0)
    $view = $database.OpenView('SELECT Property, Value FROM Property')
    try {
        [void]$view.Execute()
        $identity = @{}
        while ($record = $view.Fetch()) {
            $name = $record.StringData(1)
            if ($name -in @('ProductName', 'ProductCode', 'ProductVersion', 'UpgradeCode')) {
                $identity[$name] = $record.StringData(2)
            }
            [Runtime.InteropServices.Marshal]::FinalReleaseComObject($record) | Out-Null
        }
        if ($identity.Count -ne 4 -or $identity.ProductName -notin $researchNames) {
            throw 'Expected a FinDashboard Research MSI with complete upgrade metadata.'
        }
        [void][guid]$identity.ProductCode
        [void][guid]$identity.UpgradeCode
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
$previous = $null
if ($PreviousMsi) {
    $PreviousMsi = (Resolve-Path -LiteralPath $PreviousMsi).Path
    $previous = Read-MsiIdentity $PreviousMsi
    if ($previous.UpgradeCode -ne $current.UpgradeCode -or $previous.ProductName -ne $current.ProductName -or
        $previous.ProductCode -eq $current.ProductCode -or
        [version]$previous.ProductVersion -ge [version]$current.ProductVersion) {
        throw 'The upgrade requires older and newer products with the same channel and UpgradeCode.'
    }
}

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
    if ($manifest.backend -cne 'windows-native' -or $manifest.channel -cne $channel) {
        throw 'Expected an installed Windows native runtime for the selected channel.'
    }
}

function Get-AvailablePort {
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
    try {
        $listener.Start()
        $listener.LocalEndpoint.Port
    } finally { $listener.Stop() }
}

function Test-Tauri([string]$Stage, [string]$Mode, [string]$PreviousEvidence) {
    do { $cdpPort = Get-AvailablePort } while ($cdpPort -eq $servicePort)
    $manager = Start-Process -FilePath $exe -WorkingDirectory $target -PassThru -Environment @{
        WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = "--remote-debugging-address=127.0.0.1 --remote-debugging-port=$cdpPort"
    }
    try {
        $deadline = [DateTime]::UtcNow.AddSeconds(35)
        $connected = $false
        while ([DateTime]::UtcNow -lt $deadline -and !$manager.HasExited) {
            $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $cdpPort -ErrorAction SilentlyContinue)
            if ($listeners | Where-Object LocalAddress -NotIn @('127.0.0.1', '::1')) {
                throw 'WebView2 debugging must listen on loopback only.'
            }
            $owner = if ($listeners) { Get-Process -Id $listeners[0].OwningProcess -ErrorAction SilentlyContinue }
            if ($owner.ProcessName -eq 'msedgewebview2') {
                try {
                    $targets = Invoke-RestMethod "http://127.0.0.1:$cdpPort/json/list" -TimeoutSec 2 -NoProxy
                    $connected = [bool]($targets | Where-Object url -In @('https://tauri.localhost/', 'https://tauri.localhost/index.html'))
                    if ($connected) { break }
                } catch { Write-Verbose 'WebView2 DevTools is still initializing.' }
            }
            Start-Sleep -Milliseconds 250
        }
        if (!$connected) { throw 'The installed Tauri process did not expose its management WebView2 target.' }
        $arguments = @(
            (Join-Path $PSScriptRoot 'test_research_native_tauri.cjs'),
            $cdpPort, $servicePort, $Mode, (Join-Path $instance 'state')
        )
        if ($PreviousEvidence) { $arguments += $PreviousEvidence }
        $result = & node @arguments
        if ($LASTEXITCODE -ne 0) { throw "Installed Tauri test failed in the $Stage stage with code $LASTEXITCODE." }
        if (!$manager.WaitForExit(30000) -or $manager.ExitCode -ne 0) { throw 'The manager did not exit successfully.' }
        if (Get-NetTCPConnection -State Listen -LocalPort $servicePort -ErrorAction SilentlyContinue) {
            throw 'The research service still has a listener after stopping and quitting.'
        }
        $result | Set-Content -LiteralPath (Join-Path $evidence "$Stage-tauri.json") -Encoding utf8
        $result | ConvertFrom-Json
    } finally {
        if (!$manager.HasExited) { $manager.Kill(); [void]$manager.WaitForExit(10000) }
        $manager.Dispose()
    }
}

$servicePort = Get-AvailablePort
$ownedCodes = @($current.ProductCode)
if ($previous) { $ownedCodes += $previous.ProductCode }
try {
    if ($previous) {
        Install-Candidate $Msi $current 'current-clean'
        $cold = Test-Tauri 'current-clean' 'clean'
        # The normal purge command closes the manager before its helper removes the WebView profile.
        $purgeDeadline = [DateTime]::UtcNow.AddSeconds(35)
        while ((Test-Path -LiteralPath $instance) -and [DateTime]::UtcNow -lt $purgeDeadline) {
            Start-Sleep -Milliseconds 250
        }
        if (Test-Path -LiteralPath $instance) { throw 'The clean-install fixture was not purged by the manager.' }
        Invoke-Installer @('/x', $current.ProductCode) 'current-clean-uninstall.log'
        if (Get-ResearchInstalls) { throw 'Clean-install uninstall left a registered Research product.' }

        Install-Candidate $PreviousMsi $previous 'previous'
        [void](Test-Tauri 'previous' 'seed')
        if (!(Test-Path -LiteralPath (Join-Path $instance 'state/postgres-data/PG_VERSION') -PathType Leaf)) {
            throw 'The previous MSI did not create the expected native data directory.'
        }
    }
    Install-Candidate $Msi $current 'current'
    if ($previous) {
        $after = Test-Tauri 'current' 'verify' (Join-Path $evidence 'previous-tauri.json')
    } else { $after = Test-Tauri 'current' 'health' }
} finally {
    foreach ($entry in @(Get-ResearchInstalls | Where-Object PSChildName -In $ownedCodes)) {
        Invoke-Installer @('/x', $entry.PSChildName) 'uninstall.log'
    }
}
if ((Get-ResearchInstalls) -or (Test-Path -LiteralPath $exe)) { throw 'MSI uninstall left a registered product or desktop executable.' }
@{
    msi_version = $current.ProductVersion
    previous_msi_version = if ($previous) { $previous.ProductVersion }
    upgrade_verified = [bool]$previous
    cold_start_seconds = if ($previous) { $cold.start_seconds } else { $after.start_seconds }
    upgraded_start_seconds = if ($previous) { $after.start_seconds }
    research = $after.research
    stopped = $after.stopped
    uninstalled = $true
} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $evidence 'tauri-verification.json') -Encoding utf8
