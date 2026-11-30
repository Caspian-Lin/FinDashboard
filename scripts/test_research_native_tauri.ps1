#requires -Version 7.4
<#
.SYNOPSIS
Exercises the installed Tauri manager in a disposable Windows user session.
.EXAMPLE
npm ci --prefix web
./scripts/test_research_native_tauri.ps1 -IsolatedRunner -Msi .tmp/current.msi -EvidenceDirectory .tmp/tauri-evidence
.EXAMPLE
./scripts/test_research_native_tauri.ps1 -IsolatedRunner -PreviousMsi .tmp/previous.msi -Msi .tmp/current.msi -EvidenceDirectory .tmp/upgrade-evidence
.EXAMPLE
./scripts/test_research_native_tauri.ps1 -IsolatedRunner -BackendOnly -PreviousMsi .tmp/previous.msi -Msi .tmp/current.msi -EvidenceDirectory .tmp/backend-evidence
#>
[CmdletBinding(DefaultParameterSetName = 'Installed')]
param(
    [Parameter(Mandatory = $true, ParameterSetName = 'Installed')][string]$Msi,
    [Parameter(Mandatory = $true, ParameterSetName = 'Probe')][string]$ProbeExecutable,
    [Parameter(Mandatory = $true)][string]$EvidenceDirectory,
    [Parameter(ParameterSetName = 'Installed')][string]$PreviousMsi,
    [Parameter(ParameterSetName = 'Installed')][switch]$UseWindowsUia,
    [Parameter(ParameterSetName = 'Installed')][switch]$BackendOnly,
    [Parameter(ParameterSetName = 'Installed')][switch]$DisconnectDuringClean,
    [switch]$IsolatedRunner
)

$ErrorActionPreference = 'Stop'
if (!$IsWindows -or !$IsolatedRunner) {
    throw 'Use -IsolatedRunner on a disposable Windows test machine.'
}
if ($BackendOnly -and !$PreviousMsi) {
    throw 'Backend-only upgrade verification requires a previous and a current MSI.'
}
if ($BackendOnly -and $UseWindowsUia) {
    throw 'Choose either the installed backend or Windows UI Automation.'
}
if ($DisconnectDuringClean -and (!$UseWindowsUia -or $env:RUNNER_ENVIRONMENT -cne 'github-hosted')) {
    throw 'Network disconnection is only supported for the clean UI Automation test on a disposable GitHub-hosted runner.'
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
if (!$ProbeExecutable -and !$UseWindowsUia -and !$BackendOnly) {
    $webDirectory = Join-Path $PSScriptRoot '../web'
    & node -e "require.resolve('playwright', { paths: [process.argv[1]] })" $webDirectory
    if ($LASTEXITCODE -ne 0) { throw 'Install the pinned Web test dependencies with npm ci --prefix web.' }
}
$tokenSource = Join-Path $PSScriptRoot 'native_tauri_test_tokens.cs'
if (!$UseWindowsUia -and !$BackendOnly -and !('FinboardTauriTestTokens' -as [type])) { Add-Type -Path $tokenSource }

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

$current = $null
$previous = $null
if (!$ProbeExecutable) {
    $Msi = (Resolve-Path -LiteralPath $Msi).Path
    $current = Read-MsiIdentity $Msi
    if ($PreviousMsi) {
        $PreviousMsi = (Resolve-Path -LiteralPath $PreviousMsi).Path
        $previous = Read-MsiIdentity $PreviousMsi
        if ($previous.UpgradeCode -ne $current.UpgradeCode -or $previous.ProductName -ne $current.ProductName -or
            $previous.ProductCode -eq $current.ProductCode -or
            [version]$previous.ProductVersion -ge [version]$current.ProductVersion) {
            throw 'The upgrade requires older and newer products with the same channel and UpgradeCode.'
        }
    }
}

$evidence = (New-Item -Path $EvidenceDirectory -ItemType Directory -Force).FullName
$target = Join-Path $env:ProgramFiles ('FinDashboard-Tauri-E2E-' + [guid]::NewGuid().ToString('N'))
$exe = Join-Path $target 'finboard-research-desktop.exe'
if ($ProbeExecutable) {
    $exe = (Resolve-Path -LiteralPath $ProbeExecutable).ProviderPath
    $target = Split-Path -Parent $exe
}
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

function Test-InstalledBackend([string]$Stage, [string]$PreviousEvidence) {
    $arguments = @(
        '-m', 'scripts.smoke_research_native_upgrade', '--port', $servicePort,
        '--state', (Join-Path $instance 'state'), '--installed-edition', (Join-Path $target 'edition'),
        '--evidence-directory', (Join-Path $evidence "$Stage-backend")
    )
    if ($PreviousEvidence) { $arguments += @('--previous-evidence', $PreviousEvidence) }
    Push-Location -LiteralPath (Join-Path $PSScriptRoot '..')
    try {
        $result = & python @arguments
        if ($LASTEXITCODE -ne 0) { throw "Installed backend failed in the $Stage stage with code $LASTEXITCODE." }
    } finally { Pop-Location }
    $result | Set-Content -LiteralPath (Join-Path $evidence "$Stage-backend.json") -Encoding utf8
    $result | ConvertFrom-Json
}

function Test-Tauri([string]$Stage, [string]$Mode, [string]$PreviousEvidence) {
    if ($UseWindowsUia) {
        $options = @{
            ProbeExecutable = $exe
            EvidenceDirectory = (Join-Path $evidence "$Stage-uia")
            IsolatedRunner = $true
            Mode = $Mode
            ServicePort = $servicePort
            StateDirectory = (Join-Path $instance 'state')
            PythonExe = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
            PreviousEvidence = $PreviousEvidence
        }
        $witness = & (Join-Path $PSScriptRoot 'test_research_native_tauri_uia_session.ps1') @options | ConvertFrom-Json
        if (!$witness.ok -or !$witness.candidate_exited -or !$witness.interaction.stopped) {
            throw 'The interactive manager did not complete the UI Automation stage.'
        }
        if (Get-NetTCPConnection -State Listen -LocalPort $servicePort -ErrorAction SilentlyContinue) {
            throw 'The research service still has a listener after stopping and quitting.'
        }
        $witness.interaction | ConvertTo-Json -Depth 6 |
            Set-Content -LiteralPath (Join-Path $evidence "$Stage-tauri.json") -Encoding utf8
        return $witness.interaction
    }
    do { $cdpPort = Get-AvailablePort } while ($cdpPort -eq $servicePort)
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    $needsLimitedTask = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    $nonce = [guid]::NewGuid().ToString('N')
    $taskName = "FinDashboard-Native-GUI-$nonce"
    $localProfile = (Resolve-Path -LiteralPath ([Environment]::GetFolderPath('LocalApplicationData'))).ProviderPath
    $launchDirectory = Join-Path $localProfile $taskName
    $launchRecord = Join-Path $launchDirectory "$Stage-launch-$nonce.json"
    $command = Join-Path $PSHOME 'pwsh.exe'
    $launchScript = Join-Path $launchDirectory 'launch.ps1'
    $launchTokens = Join-Path $launchDirectory (Split-Path -Leaf $tokenSource)
    $arguments = @(
        '-NoLogo', '-NoProfile', '-NonInteractive', '-File', ('"' + $launchScript + '"'),
        '-Executable', ('"' + $exe + '"'), '-LaunchRecord', ('"' + $launchRecord + '"'),
        '-ExpectedSid', $identity.User.Value, '-DebugPort', $cdpPort
    )
    $taskRegistered = $false
    $directoryCreated = $false
    $launcher = $null
    $manager = $null
    $debug = [ordered]@{ limited_scheduled_task = $needsLimitedTask; listener_found = $false; target_found = $false }
    try {
        [void](New-Item -Path $launchDirectory -ItemType Directory)
        $directoryCreated = $true
        # A medium token may not be able to write an administrator-owned checkout.
        # Only the test account and SYSTEM can access this single-use handoff directory.
        $acl = [Security.AccessControl.DirectorySecurity]::new()
        $acl.SetAccessRuleProtection($true, $false)
        $acl.SetOwner($identity.User)
        foreach ($sid in @($identity.User, [Security.Principal.SecurityIdentifier]::new('S-1-5-18'))) {
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
                $sid, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
        }
        Set-Acl -LiteralPath $launchDirectory -AclObject $acl
        if ($needsLimitedTask) {
            & "$env:WINDIR/System32/icacls.exe" $launchDirectory /setintegritylevel '(OI)(CI)M' | Out-Null
            if ($LASTEXITCODE -ne 0) { throw 'Could not set medium integrity on the one-use launcher directory.' }
        }
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'launch_research_native_tauri_session.ps1') -Destination $launchScript
        Copy-Item -LiteralPath $tokenSource -Destination $launchTokens
        if ($needsLimitedTask) {
            # WebView2 >= 150 ignores debugger environment overrides in elevated hosts.
            # Use the same test account without elevation and never alter WebView policy.
            $action = New-ScheduledTaskAction -Execute $command -Argument ($arguments -join ' ') -WorkingDirectory $target
            $taskUser = New-ScheduledTaskPrincipal -UserId $identity.User.Value -LogonType Interactive -RunLevel Limited
            $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 8)
            Register-ScheduledTask -TaskName $taskName -Action $action -Principal $taskUser -Settings $settings | Out-Null
            $taskRegistered = $true
            Start-ScheduledTask -TaskName $taskName
        } else {
            $launcher = Start-Process -FilePath $command -ArgumentList $arguments -WindowStyle Hidden -PassThru
        }
        $deadline = [DateTime]::UtcNow.AddSeconds(35)
        while (!(Test-Path -LiteralPath $launchRecord) -and [DateTime]::UtcNow -lt $deadline) {
            Start-Sleep -Milliseconds 250
        }
        if (!(Test-Path -LiteralPath $launchRecord)) {
            throw 'The test account did not start the launcher in an interactive session.'
        }
        $launch = Get-Content -LiteralPath $launchRecord -Raw | ConvertFrom-Json
        if (!$launch.pid) { throw "The test session could not start the manager: $($launch.error)" }
        $process = Get-Process -Id $launch.pid -ErrorAction SilentlyContinue
        if ($process -and $process.Path -eq $exe) {
            $manager = $process
            [void]$manager.Handle
        }
        if (!$manager -or $manager.SessionId -ne $launch.session_id) {
            throw 'The manager process identity or session did not match the recorded launch.'
        }
        $debug.manager_integrity_rid = [FinboardTauriTestTokens]::IntegrityOfProcess($manager.Id)
        if ($debug.manager_integrity_rid -ne 8192) { throw 'The installed manager needs a Medium token for WebView2 debugging.' }
        $deadline = [DateTime]::UtcNow.AddSeconds(35)
        $connected = $false
        while ([DateTime]::UtcNow -lt $deadline -and !$manager.HasExited) {
            $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $cdpPort -ErrorAction SilentlyContinue)
            if ($listeners | Where-Object LocalAddress -NotIn @('127.0.0.1', '::1')) {
                throw 'WebView2 debugging must listen on loopback only.'
            }
            if ($listeners) { $debug.listener_found = $true }
            $owner = if ($listeners) { Get-Process -Id $listeners[0].OwningProcess -ErrorAction SilentlyContinue }
            if ($owner.ProcessName -eq 'msedgewebview2' -and $owner.SessionId -eq $manager.SessionId) {
                $debug.webview_integrity_rid = [FinboardTauriTestTokens]::IntegrityOfProcess($owner.Id)
                if ($debug.webview_integrity_rid -ne 8192) { throw 'The WebView2 debugger owner did not have Medium integrity.' }
                try {
                    $targets = Invoke-RestMethod "http://127.0.0.1:$cdpPort/json/list" -TimeoutSec 2 -NoProxy
                    $debug.devtools_http_ok = $true
                    $debug.target_types = @($targets | ForEach-Object type | Sort-Object -Unique)
                    $connected = [bool]($targets | Where-Object url -In @('https://tauri.localhost/', 'https://tauri.localhost/index.html'))
                    $debug.target_found = $connected
                    if ($connected) { break }
                } catch { Write-Verbose 'WebView2 DevTools is still initializing.' }
            }
            Start-Sleep -Milliseconds 250
        }
        if (!$connected) { throw 'The installed Tauri process did not expose its management WebView2 target.' }
        if ($Mode -eq 'probe') { return }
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
        try {
            $webviewId = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
            $debug.webview_versions = @(
                (Get-ItemProperty -LiteralPath "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\$webviewId" -ErrorAction SilentlyContinue).pv
                (Get-ItemProperty -LiteralPath "HKCU:\Software\Microsoft\EdgeUpdate\Clients\$webviewId" -ErrorAction SilentlyContinue).pv
            ) | Where-Object { $_ }
            $debug.enable_lua = (Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System' -ErrorAction SilentlyContinue).EnableLUA
            if ($manager -and !$manager.HasExited) {
                $debug.webview_child_with_debug_port = [bool](
                    Get-CimInstance Win32_Process -Filter "Name='msedgewebview2.exe' AND ParentProcessId=$($manager.Id)" -ErrorAction SilentlyContinue |
                        Where-Object CommandLine -Match "(?:^|\s)--remote-debugging-port=$cdpPort(?:\s|$)"
                )
            }
            if ($taskRegistered) { $debug.task_result = (Get-ScheduledTaskInfo -TaskName $taskName -ErrorAction SilentlyContinue).LastTaskResult }
            $debug | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $evidence "$Stage-webview.json") -Encoding utf8
        } finally {
            if ($manager) {
                if (!$manager.HasExited) { $manager.Kill(); [void]$manager.WaitForExit(10000) }
                $manager.Dispose()
            }
            if ($launcher) {
                if (!$launcher.WaitForExit(10000)) { $launcher.Kill() }
                $launcher.Dispose()
            }
            if ($taskRegistered) {
                Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
                Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
            }
            if ($directoryCreated) {
                $resolved = (Resolve-Path -LiteralPath $launchDirectory).ProviderPath
                $attributes = (Get-Item -LiteralPath $resolved -Force).Attributes
                if ($resolved -ne $launchDirectory -or ($attributes -band [IO.FileAttributes]::ReparsePoint)) {
                    throw 'The one-use launcher directory changed unexpectedly.'
                }
                foreach ($file in @($launchRecord, "$launchRecord.stdout.log", "$launchRecord.stderr.log")) {
                    $item = Get-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue
                    if (!$item) { continue }
                    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                        throw 'The launcher evidence path is not a regular file.'
                    }
                    Copy-Item -LiteralPath $file -Destination $evidence
                }
                foreach ($file in @($launchScript, $launchTokens, $launchRecord, "$launchRecord.part", "$launchRecord.stdout.log", "$launchRecord.stderr.log")) {
                    if (Test-Path -LiteralPath $file -PathType Leaf) { Remove-Item -LiteralPath $file -Force }
                }
                if (!(Get-ChildItem -LiteralPath $resolved -Force)) { Remove-Item -LiteralPath $resolved -Force }
            }
        }
    }
}

function Test-CleanInstall {
    $disconnected = @()
    try {
        if ($DisconnectDuringClean) {
            $dockerDesktop = Get-ItemProperty -Path $uninstallRoots -ErrorAction SilentlyContinue |
                Where-Object DisplayName -EQ 'Docker Desktop'
            if ($dockerDesktop -or (Get-Service -Name 'com.docker.service' -ErrorAction SilentlyContinue)) {
                throw 'The offline Windows runner has Docker Desktop installed.'
            }
            foreach ($adapter in @(Get-NetAdapter | Where-Object Status -EQ 'Up')) {
                $disconnected += $adapter.InterfaceGuid
                $adapter | Disable-NetAdapter -Confirm:$false
            }
            if (Get-NetAdapter | Where-Object Status -EQ 'Up') {
                throw 'A network adapter remained connected during the offline test.'
            }
        }
        Install-Candidate $Msi $current 'current-clean'
        try {
            return Test-Tauri 'current-clean' 'clean'
        } finally {
            if ($DisconnectDuringClean) {
                if (Get-NetAdapter | Where-Object Status -EQ 'Up') {
                    throw 'A network adapter reconnected during the offline test.'
                }
                @{ msi_version=$current.ProductVersion; docker_desktop_installed=$false; adapters_up=$false } |
                    ConvertTo-Json | Set-Content -LiteralPath (Join-Path $evidence 'offline-install.json') -Encoding UTF8
            }
        }
    } finally {
        if ($disconnected) {
            Get-NetAdapter | Where-Object InterfaceGuid -In $disconnected | Enable-NetAdapter -Confirm:$false
        }
    }
}

$servicePort = if (!$UseWindowsUia) { Get-AvailablePort } elseif ($preview) { 8376 } else { 8276 }
if ($ProbeExecutable) {
    Test-Tauri 'probe' 'probe'
    return
}
$ownedCodes = @($current.ProductCode)
if ($previous) { $ownedCodes += $previous.ProductCode }
try {
    if ($UseWindowsUia -or ($previous -and !$BackendOnly)) {
        $cold = Test-CleanInstall
        # The normal purge command closes the manager before its helper removes the WebView profile.
        $purgeDeadline = [DateTime]::UtcNow.AddSeconds(35)
        while ((Test-Path -LiteralPath $instance) -and [DateTime]::UtcNow -lt $purgeDeadline) {
            Start-Sleep -Milliseconds 250
        }
        if (Test-Path -LiteralPath $instance) { throw 'The clean-install fixture was not purged by the manager.' }
        Invoke-Installer @('/x', $current.ProductCode) 'current-clean-uninstall.log'
        if (Get-ResearchInstalls) { throw 'Clean-install uninstall left a registered Research product.' }
    }
    if ($previous) {
        Install-Candidate $PreviousMsi $previous 'previous'
        # The original MSI can seed the same database and DPAPI store with its
        # installed backend. Its manager predates the Windows startup fixes.
        if ($BackendOnly -or $UseWindowsUia) {
            $before = Test-InstalledBackend 'previous'
            if ($UseWindowsUia) {
                $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
                $acl = [Security.AccessControl.DirectorySecurity]::new()
                $acl.SetSecurityDescriptorSddlForm("D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;$sid)",
                    [Security.AccessControl.AccessControlSections]::Access)
                Set-Acl -LiteralPath (Join-Path $instance 'state') -AclObject $acl
            }
        } else { [void](Test-Tauri 'previous' 'seed') }
        if (!(Test-Path -LiteralPath (Join-Path $instance 'state/postgres-data/PG_VERSION') -PathType Leaf)) {
            throw 'The previous MSI did not create the expected native data directory.'
        }
    }
    if ($previous -or !$UseWindowsUia) { Install-Candidate $Msi $current 'current' }
    if ($BackendOnly) {
        $after = Test-InstalledBackend 'current' (Join-Path $evidence 'previous-backend.json')
    } elseif ($previous) {
        $previousEvidence = if ($UseWindowsUia) { 'previous-backend.json' } else { 'previous-tauri.json' }
        $after = Test-Tauri 'current' 'verify' (Join-Path $evidence $previousEvidence)
        if ($UseWindowsUia -and $after.dpapi_record_sha256 -cne $before.dpapi_record_sha256) {
            throw 'The upgraded manager changed the original sealed MCP record.'
        }
    } elseif ($UseWindowsUia) { $after = $cold }
    else { $after = Test-Tauri 'current' 'health' }
} finally {
    foreach ($entry in @(Get-ResearchInstalls | Where-Object PSChildName -In $ownedCodes)) {
        Invoke-Installer @('/x', $entry.PSChildName) 'uninstall.log'
    }
}
if ((Get-ResearchInstalls) -or (Test-Path -LiteralPath $exe)) { throw 'MSI uninstall left a registered product or desktop executable.' }
if ($BackendOnly) {
    @{
        msi_version = $current.ProductVersion
        product_code = $current.ProductCode
        previous_msi_version = $previous.ProductVersion
        previous_product_code = $previous.ProductCode
        upgrade_code = $current.UpgradeCode
        channel = $channel
        upgrade_verified = $true
        verification = 'backend-only'
        manifest_sha256 = $after.manifest_sha256
        previous_manifest_sha256 = $before.manifest_sha256
        research = $after.research
        dpapi_record_sha256 = $after.dpapi_record_sha256
        stopped = $after.stopped
        uninstalled = $true
    } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $evidence 'backend-verification.json') -Encoding utf8
    return
}
@{
    msi_version = $current.ProductVersion
    previous_msi_version = if ($previous) { $previous.ProductVersion }
    upgrade_verified = [bool]$previous
    cold_start_seconds = if ($cold) { $cold.start_seconds } else { $after.start_seconds }
    cold_research = if ($cold) { $cold.research }
    offline_clean_verified = [bool]$DisconnectDuringClean
    upgraded_start_seconds = if ($previous) { $after.start_seconds }
    research = $after.research
    stopped = $after.stopped
    uninstalled = $true
} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $evidence 'tauri-verification.json') -Encoding utf8
