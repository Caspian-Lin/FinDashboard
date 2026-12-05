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
    [switch]$PreserveAndReinstall,
    [ValidateRange(1, 2147483647)][int]$Samples = 1,
    [string]$TimingBudget,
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
    $timer = [Diagnostics.Stopwatch]::StartNew()
    if ($current.Signed) { Add-AppxPackage -Path $Msix }
    elseif ($preview) { Add-AppxPackage -Path $Msix -AllowUnsigned }
    else { throw 'A release MSIX must be signed.' }
    $installed = Get-AppxPackage -Name $current.Name
    if (!$installed -or "$($installed.Version)" -cne $current.Version) {
        throw "Expected the MSIX package registered at version $($current.Version)."
    }
    $registrationSeconds = $timer.Elapsed.TotalSeconds
    $manifest = Get-Content -LiteralPath (Join-Path $installed.InstallLocation 'edition/native-runtime.json') -Raw |
        ConvertFrom-Json
    if ($manifest.backend -cne 'windows-native' -or $manifest.channel -cne $channel -or
        $manifest.version -cne $runtimeVersion) {
        throw 'The installed Windows runtime must match the MSIX channel and version.'
    }
    return @{ package = $installed; registration_seconds = $registrationSeconds }
}

function Test-Tauri($Installed, [string]$EvidencePath, [string]$UninstallMode, [string]$BeforeReinstall) {
    $options = @{
        ProbeExecutable = (Join-Path $Installed.InstallLocation 'finboard-research-desktop.exe')
        MsixPackageFullName = $Installed.PackageFullName
        EvidenceDirectory = $EvidencePath
        UninstallMode = $UninstallMode
        BeforeReinstall = $BeforeReinstall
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

function Save-RemovalEvidence([string]$Path, $Registered, [bool]$KeepData, [bool]$RemovedByRunner, [switch]$TimedOut) {
    $phase = $null
    $stateFile = Join-Path $instance 'state/state.json'
    if (Test-Path -LiteralPath $stateFile -PathType Leaf) {
        $candidate = (Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json).phase
        if ($candidate -in @('ready', 'retained', 'purging')) { $phase = $candidate }
    }
    $record = @{
        keep_data = $KeepData
        package_registered = [bool]$Registered
        package_full_name = $Registered.PackageFullName
        package_status = if ($Registered) { "$($Registered.Status)" }
        instance_present = Test-Path -LiteralPath $instance
        database_present = Test-Path -LiteralPath (Join-Path $instance 'state/postgres-data/PG_VERSION') -PathType Leaf
        state_phase = $phase
        removed_by_runner = $RemovedByRunner
    }
    if ($TimedOut) {
        $record.appx_events = @(Get-WinEvent -FilterHashtable @{
            LogName = 'Microsoft-Windows-AppXDeploymentServer/Operational'
            StartTime = (Get-Date).AddMinutes(-4)
        } -MaxEvents 100 -ErrorAction SilentlyContinue | Where-Object {
            $_.Message -and $_.Message.Contains($current.Name, [StringComparison]::OrdinalIgnoreCase)
        } | Select-Object -First 8 | ForEach-Object {
            @{
                id = $_.Id
                activity = $_.ActivityId
                error_codes = @([regex]::Matches($_.Message, '(?i)\b0x[89a-f][0-9a-f]{7}\b') |
                    ForEach-Object Value | Select-Object -Unique)
            }
        })
    }
    $record | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $Path -Encoding utf8
    $record
}

function Wait-MsixRemoval($Witness, [bool]$KeepData, [string]$EvidencePath) {
    $deadline = [DateTime]::UtcNow.AddSeconds(45)
    $registered = $null
    $statePresent = $false
    do {
        $registered = Get-AppxPackage -Name $current.Name
        $statePresent = Test-Path -LiteralPath $instance
        if (!$registered -and $statePresent -eq $KeepData) {
            $removalTicks = [Diagnostics.Stopwatch]::GetTimestamp() - [long]$Witness.removal_started_ticks
            $verification = Save-RemovalEvidence $EvidencePath $registered $KeepData $false
            if ($KeepData -and (!$verification.database_present -or $verification.state_phase -ne 'retained')) {
                throw 'The preserve operation did not leave the research database in retained state.'
            }
            return $removalTicks / [double][Diagnostics.Stopwatch]::Frequency
        }
        Start-Sleep -Milliseconds 150
    } while ([DateTime]::UtcNow -lt $deadline)
    $verification = Save-RemovalEvidence $EvidencePath $registered $KeepData $false -TimedOut
    if ($KeepData -and $registered -and "$($registered.Version)" -ceq $current.Version -and
        $verification.database_present -and $verification.state_phase -eq 'retained') {
        # The runner can continue the independent reinstall and readback checks. Record the manager failure separately.
        $registered | Remove-AppxPackage
        $remaining = Get-AppxPackage -Name $current.Name
        $cleanupEvidence = [IO.Path]::ChangeExtension($EvidencePath, 'runner-cleanup.json')
        $cleanup = Save-RemovalEvidence $cleanupEvidence $remaining $KeepData (!$remaining)
        if (!$remaining -and $cleanup.database_present -and $cleanup.state_phase -eq 'retained') { return }
    }
    throw ('The manager did not complete MSIX removal. Package registered: {0}. Instance present: {1}. Database present: {2}.' -f
        $verification.package_registered, $verification.instance_present, $verification.database_present)
}

function Test-CleanInstall([string]$SampleEvidence) {
    if ($DisconnectDuringClean) {
        $dockerDesktop = Get-ItemProperty -Path $uninstallRoots -ErrorAction SilentlyContinue |
            Where-Object DisplayName -EQ 'Docker Desktop'
        if ($dockerDesktop -or (Get-Service -Name 'com.docker.service' -ErrorAction SilentlyContinue)) {
            throw 'The offline Windows runner has Docker Desktop installed.'
        }
    }
    try {
        $sample = Invoke-OfflinePhase {
            $installed = Install-Candidate
            $mode = if ($PreserveAndReinstall) { 'preserve' } else { 'purge' }
            $cold = Test-Tauri $installed.package (Join-Path $SampleEvidence 'current-clean-uia') $mode
            $uninstallSeconds = Wait-MsixRemoval $cold ([bool]$PreserveAndReinstall) `
                (Join-Path $SampleEvidence 'first-removal.json')
            $timings = [ordered]@{
                install_registered_seconds = $installed.registration_seconds
                management_seconds = $cold.management_seconds
                first_gateway_seconds = $cold.start_seconds
                first_saved_ready_seconds = $cold.start_saved_ready_seconds
                first_migration_and_recovery_seconds = $cold.first_migration_and_recovery_seconds
                restart_migration_and_recovery_seconds = $cold.restart_migration_and_recovery_seconds
                first_workbench_action_ready_seconds = $cold.first_workbench_action_ready_seconds
                first_workbench_seconds = $cold.first_workbench_seconds
                restart_action_ready_seconds = $cold.restart_action_ready_seconds
                restart_gateway_seconds = $cold.restart_seconds
                restart_saved_ready_seconds = $cold.restart_saved_ready_seconds
                restart_workbench_action_ready_seconds = $cold.restart_workbench_action_ready_seconds
                restart_workbench_seconds = $cold.restart_workbench_seconds
                stop_listener_seconds = $cold.stop.listener_closed_seconds
                stop_reaped_seconds = $cold.stop.processes_reaped_seconds
                restart_stop_listener_seconds = $cold.restart_stop.listener_closed_seconds
                restart_stop_reaped_seconds = $cold.restart_stop.processes_reaped_seconds
            }
            if ($PreserveAndReinstall) {
                $timings.preserve_uninstall_seconds = $uninstallSeconds
                $before = Join-Path $SampleEvidence 'before-reinstall.json'
                @{ research = $cold.research } | ConvertTo-Json -Depth 6 |
                    Set-Content -LiteralPath $before -Encoding utf8
                $reinstalled = Install-Candidate
                $warm = Test-Tauri $reinstalled.package (Join-Path $SampleEvidence 'retained-data-uia') 'purge' $before
                $purgeSeconds = Wait-MsixRemoval $warm $false (Join-Path $SampleEvidence 'purge-removal.json')
                if ($null -ne $uninstallSeconds) {
                    $timings.reinstall_registered_seconds = $reinstalled.registration_seconds
                    $timings.reinstall_gateway_seconds = $warm.start_seconds
                    $timings.reinstall_workbench_seconds = $warm.first_workbench_seconds
                    $timings.purge_uninstall_seconds = $purgeSeconds
                }
            } else {
                $timings.purge_uninstall_seconds = $uninstallSeconds
            }
            @{
                timings = $timings
                cold = $cold
                preserved_reinstall_verified = [bool]($PreserveAndReinstall -and $null -ne $uninstallSeconds)
                retained_data_readback_verified = [bool]$PreserveAndReinstall
            }
        }
    } finally {
        Get-AppxPackage -Name $current.Name | Remove-AppxPackage
    }
    if ($DisconnectDuringClean) {
        @{ msix_version=$current.Version; docker_desktop_installed=$false; adapters_up=$false;
            restart_verified=$sample.cold.restart_verified; uninstalled=$true } |
            ConvertTo-Json | Set-Content -LiteralPath (Join-Path $SampleEvidence 'offline-install.json') -Encoding UTF8
    }
    return $sample
}

function Get-Percentile([double[]]$Values, [double]$Fraction) {
    $sorted = @($Values | Sort-Object)
    $position = ($sorted.Count - 1) * $Fraction
    $lower = [int][Math]::Floor($position)
    $upper = [int][Math]::Ceiling($position)
    return $sorted[$lower] + ($sorted[$upper] - $sorted[$lower]) * ($position - $lower)
}

$servicePort = if ($preview) { 8376 } else { 8276 }
$limits = if ($TimingBudget) {
    $budget = Get-Content -LiteralPath $TimingBudget -Raw | ConvertFrom-Json -AsHashtable
    if ($budget -isnot [System.Collections.IDictionary] -or !$budget.Count) {
        throw 'The timing budget must be a nonempty JSON object of metric names and p95 seconds.'
    }
    foreach ($metric in $budget.Keys) {
        $limit = $budget[$metric]
        if ($limit -isnot [ValueType] -or $limit -is [bool] -or
            ![double]::IsFinite($limit) -or $limit -le 0) {
            throw "The timing budget for $metric must be a finite positive number."
        }
    }
    $budget
}
$sampleResults = @(for ($number = 1; $number -le $Samples; $number++) {
    $samplePath = if ($Samples -eq 1) { $evidence } else {
        (New-Item -Path (Join-Path $evidence "sample-$number") -ItemType Directory -Force).FullName
    }
    Test-CleanInstall $samplePath
})
$summary = [ordered]@{}
foreach ($metric in ($sampleResults | ForEach-Object { $_.timings.Keys } | Select-Object -Unique)) {
    $values = [double[]]@($sampleResults | ForEach-Object {
        $value = $_.timings[$metric]
        if ($null -ne $value) { $value }
    })
    if (!$values.Count) { continue }
    $summary[$metric] = @{
        n = $values.Count
        p50_seconds = Get-Percentile $values 0.5
        p95_seconds = Get-Percentile $values 0.95
    }
}
$budgetFailures = @(foreach ($metric in $limits.Keys) {
    if (!$summary.Contains($metric)) { "Timing budget metric was not measured: $metric" }
    elseif ($summary[$metric].n -ne $Samples) {
        "$metric measured $($summary[$metric].n) out of $Samples samples"
    }
    elseif ($summary[$metric].p95_seconds -gt $limits[$metric]) {
        "$metric p95 $($summary[$metric].p95_seconds)s exceeded $($limits[$metric])s"
    }
})
$cold = $sampleResults[0].cold
$preserveFailures = @($sampleResults | Where-Object { $PreserveAndReinstall -and !$_.preserved_reinstall_verified })
@{
    msix_version = $current.Version
    cold_start_seconds = $cold.start_seconds
    restart_seconds = $cold.restart_seconds
    restart_verified = $cold.restart_verified
    offline_clean_verified = [bool]$DisconnectDuringClean
    research = $cold.research
    stopped = $cold.stopped
    uninstalled = $true
    preserved_reinstall_verified = [bool]($PreserveAndReinstall -and !$preserveFailures.Count)
    retained_data_readback_verified = [bool]$PreserveAndReinstall
    package_bytes = (Get-Item -LiteralPath $Msix).Length
    package_sha256 = (Get-FileHash -LiteralPath $Msix -Algorithm SHA256).Hash.ToLowerInvariant()
    signed = $current.Signed
    channel = $channel
    hardware = @{
        windows_version = [Environment]::OSVersion.Version.ToString()
        logical_processors = [Environment]::ProcessorCount
        physical_memory_bytes = (Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory
        processor_names = @(Get-CimInstance Win32_Processor | Select-Object -ExpandProperty Name)
    }
    fixture = 'installed starter bundle and research code'
    cache_conditions = 'fresh instance on first start; operating-system file cache uncontrolled'
    samples = $sampleResults
    timings = $summary
    p95_budget_seconds = $limits
    budget_failures = $budgetFailures
} | ConvertTo-Json -Depth 11 | Set-Content -LiteralPath (Join-Path $evidence 'tauri-verification.json') -Encoding utf8
if ($preserveFailures.Count) { throw 'Manager-initiated MSIX unregistration timed out. See first-removal.json for the app outcome.' }
if ($budgetFailures) { throw ($budgetFailures -join [Environment]::NewLine) }
