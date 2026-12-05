#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$ProbeExecutable,
    [Parameter(Mandatory = $true)][string]$EvidenceDirectory,
    [switch]$IsolatedRunner,
    [ValidateSet('probe', 'clean')][string]$Mode = 'probe',
    [int]$ServicePort,
    [string]$StateDirectory,
    [string]$PythonExe,
    [string]$MsixPackageFullName,
    [ValidateSet('purge', 'preserve')][string]$UninstallMode = 'purge',
    [string]$BeforeReinstall,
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
$appRoot = Join-Path $env:LOCALAPPDATA 'FinDashboard'
$candidateDirectory = Split-Path -Parent $exe
$package = if ($MsixPackageFullName) {
    Get-AppxPackage -Name 'FinDashboard.Research*' | Where-Object PackageFullName -CEQ $MsixPackageFullName
}
if ($MsixPackageFullName -and (!$package -or $package.InstallLocation -ine $candidateDirectory)) {
    throw 'The UI Automation package must match the registered MSIX executable.'
}
if (($UninstallMode -eq 'preserve' -or $BeforeReinstall) -and (!$package -or $Mode -eq 'probe')) {
    throw 'Preserved reinstall requires an installed MSIX and the full probe.'
}
if ($Mode -ne 'probe') {
    $staged = (Split-Path -Parent $candidateDirectory) -ieq $env:ProgramFiles -and
        (Split-Path -Leaf $candidateDirectory) -match '^FinDashboard-Tauri-E2E-[a-f0-9]{32}$'
    if ((!$package -and !$staged) -or !$PythonExe) {
        throw 'Full UI Automation requires the isolated installed candidate and its own instance.'
    }
    $manifest = Get-Content -LiteralPath (Join-Path $candidateDirectory 'edition/native-runtime.json') -Raw |
        ConvertFrom-Json
    $channel = switch -CaseSensitive ($manifest.channel) {
        'release' { @{ port = 8276; state = 'ResearchDesktop/state' } }
        'preview' { @{ port = 8376; state = 'ResearchDesktopPreview/state' } }
        default { throw 'Expected a known native edition channel.' }
    }
    if ($manifest.backend -cne 'windows-native' -or $ServicePort -ne $channel.port -or
        [IO.Path]::GetFullPath($StateDirectory) -ine [IO.Path]::GetFullPath((Join-Path $appRoot $channel.state))) {
        throw 'Expected the native edition default port and instance directory.'
    }
    $fullProbe = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot 'invoke_research_native_tauri_uia.ps1')).ProviderPath
}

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
        if ($package) {
            $explorer = Join-Path $env:WINDIR 'explorer.exe'
            Start-Process -FilePath $explorer -ArgumentList "shell:AppsFolder\$($package.PackageFamilyName)!Research" -WindowStyle Hidden
            $deadline = [DateTime]::UtcNow.AddSeconds(30)
            do {
                $manager = Get-Process -Name 'finboard-research-desktop' -ErrorAction SilentlyContinue |
                    Where-Object { $_.Path -ieq $exe -and $_.SessionId -eq $sessionId } |
                    Select-Object -First 1
                if ($manager) { break }
                Start-Sleep -Milliseconds 150
            } while ([DateTime]::UtcNow -lt $deadline)
            if (!$manager) { throw 'Windows did not activate the registered MSIX application.' }
        } else {
            $manager = Start-Process -FilePath $exe -WorkingDirectory (Split-Path -Parent $exe) -PassThru -RedirectStandardOutput (
                Join-Path $evidence 'candidate.stdout.log') -RedirectStandardError (Join-Path $evidence 'candidate.stderr.log')
        }
        [void]$manager.Handle
        if ($manager.SessionId -ne $sessionId -or $manager.Path -ine $exe) {
            throw 'The candidate did not start in the task desktop.'
        }
        Save-Record (Join-Path $evidence 'launch.json') @{
            pid = $manager.Id
            session_id = $sessionId
            started = $manager.StartTime.ToUniversalTime().Ticks.ToString()
        }
        if ($Mode -eq 'probe') {
            $result.interaction = & $probe -ManagerPid $manager.Id -ExpectedExecutable $exe | ConvertFrom-Json
        } else {
            $options = @{
                ManagerPid = $manager.Id
                ExpectedExecutable = $exe
                ServicePort = $ServicePort
                StateDirectory = $StateDirectory
                PythonExe = $PythonExe
                ResearchEvidence = Join-Path $evidence 'research-before-shutdown.json'
                VerifyMsixSandbox = [bool]$package
                UninstallMode = $UninstallMode
                BeforeReinstall = $BeforeReinstall
            }
            $result.interaction = & $fullProbe @options | ConvertFrom-Json
            if (!$manager.WaitForExit(30000) -or $manager.ExitCode -ne 0) {
                throw 'The manager did not exit normally after the UI Automation action.'
            }
        }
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
if ($Mode -ne 'probe') {
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $ServicePort)
    try { $listener.Start() }
    catch { throw "The native edition default loopback port $ServicePort is already in use." }
    finally { $listener.Stop() }
}
if ($Mode -eq 'probe') {
    foreach ($instance in @('Desktop', 'DesktopPreview', 'ResearchDesktop', 'ResearchDesktopPreview')) {
        if (Test-Path -LiteralPath (Join-Path $appRoot $instance)) {
            throw 'The runner contains an existing FinDashboard instance.'
        }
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
    '-ExpectedSid', $identity.User.Value, '-Mode', $Mode
)
$timeoutSeconds = 60
if ($Mode -ne 'probe') {
    $arguments += @('-ServicePort', $ServicePort, '-StateDirectory', ('"' + $StateDirectory + '"'),
        '-PythonExe', ('"' + $PythonExe + '"'), '-UninstallMode', $UninstallMode)
    if ($MsixPackageFullName) { $arguments += @('-MsixPackageFullName', $MsixPackageFullName) }
    if ($BeforeReinstall) {
        $previous = (Resolve-Path -LiteralPath $BeforeReinstall).ProviderPath
        $arguments += @('-BeforeReinstall', ('"' + $previous + '"'))
    }
    $timeoutSeconds = 1020
}
$action = New-ScheduledTaskAction -Execute $taskShell -Argument ($arguments -join ' ') -WorkingDirectory $PSScriptRoot
$taskPrincipal = New-ScheduledTaskPrincipal -UserId $identity.User.Value -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Seconds ($timeoutSeconds + 20))
$registered = $false
try {
    Register-ScheduledTask -TaskName $taskName -Action $action -Principal $taskPrincipal -Settings $settings | Out-Null
    $registered = $true
    Start-ScheduledTask -TaskName $taskName
    $record = Join-Path $evidence 'result.json'
    $deadline = [DateTime]::UtcNow.AddSeconds($timeoutSeconds)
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
