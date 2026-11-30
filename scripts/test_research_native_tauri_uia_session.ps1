#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$ProbeExecutable,
    [Parameter(Mandatory = $true)][string]$EvidenceDirectory,
    [switch]$IsolatedRunner,
    [Parameter(DontShow = $true)][switch]$RunTask,
    [Parameter(DontShow = $true)][string]$ExpectedSid
)

$ErrorActionPreference = 'Stop'
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT -or !$IsolatedRunner) {
    throw 'Use -IsolatedRunner on a disposable Windows runner with an interactive session.'
}
$exe = (Resolve-Path -LiteralPath $ProbeExecutable).ProviderPath
if ([IO.Path]::GetFileName($exe) -ine 'finboard-research-desktop.exe') {
    throw 'Expected the staged FinDashboard manager executable.'
}
$probe = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot 'probe_research_native_tauri_uia.ps1')).ProviderPath
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)

function Save-Record([string]$Path, $Record) {
    $partial = "$Path.part"
    $Record | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $partial -Encoding UTF8
    Move-Item -LiteralPath $partial -Destination $Path
}

if ($RunTask) {
    $evidence = (Resolve-Path -LiteralPath $EvidenceDirectory).ProviderPath
    $sessionId = (Get-Process -Id $PID).SessionId
    $result = [ordered]@{ ok = $false; session_id = $sessionId; candidate_exited = $false }
    $manager = $null
    try {
        if ($identity.User.Value -ne $ExpectedSid -or !$sessionId -or ![Environment]::UserInteractive -or
            !$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
            throw 'The task did not start under the expected elevated interactive runner account.'
        }
        $manager = Start-Process -FilePath $exe -WorkingDirectory (Split-Path -Parent $exe) -PassThru -RedirectStandardOutput (
            Join-Path $evidence 'candidate.stdout.log') -RedirectStandardError (Join-Path $evidence 'candidate.stderr.log')
        [void]$manager.Handle
        if ($manager.SessionId -ne $sessionId -or $manager.Path -ine $exe) {
            throw 'The candidate did not start in the task desktop.'
        }
        Save-Record (Join-Path $evidence 'launch.json') @{
            pid = $manager.Id
            session_id = $sessionId
            started = $manager.StartTime.ToUniversalTime().Ticks.ToString()
        }
        $result.interaction = & $probe -ManagerPid $manager.Id -ExpectedExecutable $exe | ConvertFrom-Json
        $result.ok = $true
    } catch {
        $result.error = $_.Exception.Message
    } finally {
        if ($manager) {
            try {
                if (!$manager.HasExited) { $manager.Kill() }
                $result.candidate_exited = $manager.WaitForExit(7500)
            } catch {
                $result.cleanup_error = $_.Exception.Message
            } finally { $manager.Dispose() }
        }
        Save-Record (Join-Path $evidence 'result.json') $result
    }
    if (!$result.ok -or !$result.candidate_exited) { exit 1 }
    exit 0
}

if (Get-Process -Name 'finboard-research-desktop' -ErrorAction SilentlyContinue) {
    throw 'The runner already has a FinDashboard manager process.'
}
$appRoot = Join-Path $env:LOCALAPPDATA 'FinDashboard'
foreach ($instance in @('Desktop', 'DesktopPreview', 'ResearchDesktop', 'ResearchDesktopPreview')) {
    if (Test-Path -LiteralPath (Join-Path $appRoot $instance)) {
        throw 'The runner contains an existing FinDashboard instance.'
    }
}
$root = (New-Item -Path $EvidenceDirectory -ItemType Directory -Force).FullName
$taskName = 'FinDashboard-UIA-' + [guid]::NewGuid().ToString('N')
$evidence = (New-Item -Path (Join-Path $root $taskName) -ItemType Directory).FullName
$taskShell = Join-Path $env:WINDIR 'System32/WindowsPowerShell/v1.0/powershell.exe'
$arguments = @(
    '-NoLogo', '-NoProfile', '-Mta', '-NonInteractive', '-WindowStyle', 'Hidden',
    '-File', ('"' + $PSCommandPath + '"'), '-RunTask', '-IsolatedRunner',
    '-ProbeExecutable', ('"' + $exe + '"'), '-EvidenceDirectory', ('"' + $evidence + '"'),
    '-ExpectedSid', $identity.User.Value
) -join ' '
$action = New-ScheduledTaskAction -Execute $taskShell -Argument $arguments -WorkingDirectory $PSScriptRoot
$taskPrincipal = New-ScheduledTaskPrincipal -UserId $identity.User.Value -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Seconds 80)
$registered = $false
try {
    Register-ScheduledTask -TaskName $taskName -Action $action -Principal $taskPrincipal -Settings $settings | Out-Null
    $registered = $true
    Start-ScheduledTask -TaskName $taskName
    $record = Join-Path $evidence 'result.json'
    $deadline = [DateTime]::UtcNow.AddSeconds(60)
    while (!(Test-Path -LiteralPath $record) -and [DateTime]::UtcNow -lt $deadline) {
        Start-Sleep -Milliseconds 250
    }
    if (!(Test-Path -LiteralPath $record)) {
        $status = (Get-ScheduledTaskInfo -TaskName $taskName).LastTaskResult
        throw "The interactive UI Automation task did not produce evidence. Task result $status. Logs at $evidence"
    }
    $report = Get-Content -LiteralPath $record -Raw -Encoding UTF8
    Write-Output $report
    $result = $report | ConvertFrom-Json
    if (!$result.ok -or !$result.candidate_exited) { throw "Interactive UI Automation failed. Logs at $evidence" }
} finally {
    if ($registered) {
        try {
            Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
            $launchRecord = Join-Path $evidence 'launch.json'
            if (Test-Path -LiteralPath $launchRecord) {
                $launch = Get-Content -LiteralPath $launchRecord -Raw -Encoding UTF8 | ConvertFrom-Json
                $candidate = Get-Process -Id $launch.pid -ErrorAction SilentlyContinue
                if ($candidate) {
                    try {
                        [void]$candidate.Handle
                        if (!$candidate.HasExited -and $candidate.Path -ieq $exe -and
                            $candidate.SessionId -eq $launch.session_id -and
                            $candidate.StartTime.ToUniversalTime().Ticks.ToString() -eq $launch.started) {
                            $candidate.Kill()
                            if (!$candidate.WaitForExit(7500)) { throw 'The candidate manager could not be stopped.' }
                        }
                    } finally { $candidate.Dispose() }
                }
            }
        } finally { Unregister-ScheduledTask -TaskName $taskName -Confirm:$false }
    }
}
