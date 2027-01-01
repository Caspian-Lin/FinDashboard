#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][int]$ManagerPid,
    [Parameter(Mandatory = $true)][string]$ExpectedExecutable,
    [Parameter(Mandatory = $true)][ValidateRange(1024, 65535)][int]$ServicePort,
    [Parameter(Mandatory = $true)][string]$StateDirectory,
    [Parameter(Mandatory = $true)][string]$PythonExe,
    [Parameter(Mandatory = $true)][string]$ResearchEvidence,
    [switch]$VerifyMsixSandbox,
    [ValidateSet('purge', 'preserve')][string]$UninstallMode = 'purge',
    [string]$BeforeReinstall
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Net.Http
$manager = Get-Process -Id $ManagerPid
[void]$manager.Handle
if ($manager.Path -ine $ExpectedExecutable -or $manager.SessionId -eq 0 -or
    $manager.SessionId -ne (Get-Process -Id $PID).SessionId) {
    throw 'UI Automation must target the exact candidate process in this interactive session.'
}

function Wait-Uia([string]$What, [scriptblock]$Find, [int]$Seconds = 40) {
    $deadline = [DateTime]::UtcNow.AddSeconds($Seconds)
    while ([DateTime]::UtcNow -lt $deadline -and !$manager.HasExited) {
        try {
            $control = & $Find
            if ($control) { return $control }
        } catch [System.Windows.Automation.ElementNotAvailableException] {
            # Chromium can replace elements as the manager's state changes.
        }
        Start-Sleep -Milliseconds 150
    }
    throw "UI Automation timed out waiting for $What."
}

$elementType = [System.Windows.Automation.AutomationElement]
$children = [System.Windows.Automation.TreeScope]::Children
$descendants = [System.Windows.Automation.TreeScope]::Descendants
$invokePattern = [System.Windows.Automation.InvokePattern]::Pattern
$expandPattern = [System.Windows.Automation.ExpandCollapsePattern]::Pattern
$valuePattern = [System.Windows.Automation.ValuePattern]::Pattern
$themeNames = @('Switch to light theme', 'Switch to dark theme', '切换到浅色主题', '切换到深色主题')
$startNames = @('Set up and open workspace', '初始化并打开工作台', 'Install and start', 'Start service', '安装并启动', '启动服务', 'Restore and start service', '恢复并启动服务')
$knownStartStates = @('Setup needed', '待初始化', 'Installation pending', '等待完成安装',
    'Not installed', '待安装', 'Stopped', '已停止', 'Research data kept', '研究数据已保留')
$inAppNames = @('Open in app', '在应用内打开')
$browserNames = @('Open in browser', '在浏览器中打开')
$serviceFailureMessages = @('The operation did not finish. Review Diagnostics and try again.',
    '操作未完成。请查看诊断，处理后可以重试。')
$managementHwnd = [IntPtr]::Zero

function Get-CandidateWindows {
    $condition = [System.Windows.Automation.PropertyCondition]::new($elementType::ProcessIdProperty, $ManagerPid)
    $manager.Refresh()
    $handles = @($manager.MainWindowHandle)
    foreach ($element in $elementType::RootElement.FindAll($children, $condition)) {
        $handles += [IntPtr]$element.Current.NativeWindowHandle
    }
    foreach ($handle in ($handles | Select-Object -Unique)) {
        if ($handle -eq [IntPtr]::Zero) { continue }
        $candidate = $elementType::FromHandle($handle)
        if ($candidate.Current.ProcessId -eq $ManagerPid -and !$candidate.Current.IsOffscreen) { $candidate }
    }
}

function Get-ManagerWindow {
    if ($managementHwnd -ne [IntPtr]::Zero) {
        $candidate = $elementType::FromHandle($managementHwnd)
        if ($candidate.Current.ProcessId -eq $ManagerPid) { $candidate }
    }
}

function Find-Control([string]$Id, [string[]]$Names, $Scope, [switch]$Button, $Patterns, [switch]$Enabled) {
    if (!$Scope) { $Scope = Get-ManagerWindow }
    if (!$Scope) { return }
    $conditions = @(
        if ($Id) {
            [System.Windows.Automation.PropertyCondition]::new($elementType::AutomationIdProperty, $Id)
        }
        foreach ($name in $Names) {
            [System.Windows.Automation.PropertyCondition]::new($elementType::NameProperty, $name)
        }
    )
    $filters = @(
        if ($Button) {
            [System.Windows.Automation.PropertyCondition]::new(
                $elementType::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)
        }
        if ($Enabled) {
            [System.Windows.Automation.PropertyCondition]::new($elementType::IsEnabledProperty, $true)
        }
    )
    foreach ($condition in $conditions) {
        if ($filters.Count) {
            $condition = [System.Windows.Automation.AndCondition]::new(
                [System.Windows.Automation.Condition[]](@($condition) + $filters))
        }
        if (!$Patterns) {
            $target = $Scope.FindFirst($descendants, $condition)
            if ($target) { return $target }
            continue
        }
        foreach ($target in $Scope.FindAll($descendants, $condition)) {
            foreach ($required in $Patterns) {
                $supported = $null
                if ($target.TryGetCurrentPattern($required, [ref]$supported)) { return $target }
            }
        }
    }
}

function Wait-Enabled([string]$Id, [string[]]$Names, [switch]$Button, [int]$Seconds = 40) {
    Wait-Uia $Names[0] {
        Find-Control $Id $Names -Button:$Button -Enabled
    } $Seconds
}

function Invoke-Control($Control) {
    (Get-ControlPattern $Control $invokePattern).Invoke()
}

function Get-ControlPattern($Control, $Pattern) {
    $supported = $null
    if ($Control.TryGetCurrentPattern($Pattern, [ref]$supported)) { return $supported }
    $available = ($Control.GetSupportedPatterns() | ForEach-Object { $_.ProgrammaticName }) -join ', '
    $type = $Control.Current.ControlType.ProgrammaticName
    $id = $Control.Current.AutomationId
    throw "UI Automation expected $($Pattern.ProgrammaticName) on $type id '$id'. Available patterns: [$available]."
}

function Expand-Control($Control) {
    $pattern = $null
    if ($Control.TryGetCurrentPattern($expandPattern, [ref]$pattern)) {
        if ($pattern.Current.ExpandCollapseState -ne [System.Windows.Automation.ExpandCollapseState]::Expanded) {
            $pattern.Expand()
        }
    } else { Invoke-Control $Control }
}

function Get-PostgresErrorLines([string]$LogPath) {
    $lines = @(
        Get-Content -LiteralPath $LogPath -TotalCount 70
        Get-Content -LiteralPath $LogPath -Tail 70
    )
    $errors = foreach ($line in $lines) {
        if ($line -cmatch '^(?<marker>native-stage desktop_[a-z0-9_]{1,64} (?:spawn|exit|wait|timeout) -?\d{1,10})$') {
            $Matches.marker
            continue
        }
        if ($line -match '^\s*pg_ctl:\s*could not (?<action>start server|open process token|create restricted token): error code (?<code>\d{1,10})\s*$') {
            "pg_ctl could not $($Matches.action): Windows error $($Matches.code)."
            continue
        }
        if ($line -match '^\s*pg_ctl:\s*could not open log file\b') {
            'pg_ctl could not open the server log.'
            continue
        }
        if ($line -match '^\s*The process cannot access the file because it is being used by another process\.\s*$') {
            'The PostgreSQL launcher could not share an open file.'
            continue
        }
        if ($line -notmatch '(?i)(?:\b(?:FATAL|PANIC):|^\s*initdb:\s*error:)\s*(?<reason>.+)') { continue }
        $reason = $Matches.reason
        if ($reason -match '(?i)\brestricted (?:token|process)\b.*\berror code (?<code>\d{1,10})\b') {
            "Restricted-token operation returned Windows error $($Matches.code)."
            continue
        }
        $reason = $reason -replace '"[^"]*"|''[^'']*''', '<quoted value omitted>'
        $reason = $reason -replace '(?i)\b(?:password|passwd|pwfile|secret|token|credential|bearer|authorization)\b.*', '<credential details omitted>'
        $reason = $reason -replace '(?i)(?:\b[A-Z]:[\\/]|\\\\|(?<!\w)/|\b(?:https?|postgres(?:ql)?):).*', '<path omitted>'
        $reason = $reason -replace '(?i)\b(?:user(?:name)?|account|role|owner)\s+[\w@.\\-]+', '<account omitted>'
        $reason = $reason -replace '\b[\w.-]+\\[\w@.-]+\b', '<account omitted>'
        foreach ($account in @($env:USERNAME, 'finboard')) {
            if ($account) {
                $reason = $reason -replace ('(?i)(?<![\w.-])' + [regex]::Escape($account) + '(?![\w.-])'), '<account omitted>'
            }
        }
        if ($reason.Length -gt 200) { $reason = $reason.Substring(0, 200) }
        $reason
    }
    return @($errors | Select-Object -Unique -First 6)
}

function Get-StartupLogEvidence {
    $log = if (!$manager.HasExited) { Find-Control 'log' @() }
    $lines = @()
    if ($log) {
        $lines += $log.Current.Name
        foreach ($node in $log.FindAll($descendants, [System.Windows.Automation.Condition]::TrueCondition)) {
            $lines += $node.Current.Name
        }
    }
    $codes = @([regex]::Matches(($lines -join "`n"), '\bdesktop_(?:native_)?[a-z][a-z0-9_]{1,64}\b') |
        ForEach-Object { $_.Value } | Select-Object -Unique -First 8)
    $runtime = Join-Path $StateDirectory 'logs/runtime.log'
    $gateway = Join-Path $StateDirectory 'logs/gateway.log'
    $runtimeItem = Get-Item -LiteralPath $runtime -ErrorAction SilentlyContinue
    $runtimeExists = [bool]($runtimeItem -and !$runtimeItem.PSIsContainer -and
        !($runtimeItem.Attributes -band [IO.FileAttributes]::ReparsePoint))
    $gatewayItem = Get-Item -LiteralPath $gateway -ErrorAction SilentlyContinue
    $gatewayExists = [bool]($gatewayItem -and !$gatewayItem.PSIsContainer -and
        !($gatewayItem.Attributes -band [IO.FileAttributes]::ReparsePoint))
    $runtimeStages = if ($runtimeExists) {
        foreach ($line in (Get-Content -LiteralPath $runtime -Tail 12)) {
            if ($line -cmatch '^native-startup (service_runtime_copy|sandbox_python_copy|gateway_spawn|gateway_spawned)$') {
                $Matches[1]
            }
        }
    }
    $gatewayStages = if ($gatewayExists -and $gatewayItem.Length -gt 0) {
        foreach ($line in (Get-Content -LiteralPath $gateway -TotalCount 12)) {
            if ($line -cmatch '^\{"event":"(native_gateway_(?:entrypoint|configured|schema_ready))"\}$') {
                $Matches[1]
            }
        }
    }
    $gatewayErrors = if ($gatewayExists -and $gatewayItem.Length -gt 0) {
        foreach ($line in (Get-Content -LiteralPath $gateway -Tail 12)) {
            if ($line -cmatch '^\{"error": "([A-Z][A-Za-z]{0,63})", "role": "migrate-gateway", "stage": "(migrate|gateway)"\}$') {
                "$($Matches[2]):$($Matches[1])"
            }
        }
    }
    return @{
        codes = $codes
        database_created = Test-Path -LiteralPath (Join-Path $StateDirectory 'postgres-data/PG_VERSION') -PathType Leaf
        database_staging = Test-Path -LiteralPath (Join-Path $StateDirectory 'postgres-initializing/PG_VERSION') -PathType Leaf
        runtime_log = $runtimeExists
        runtime_log_bytes = if ($runtimeExists) { $runtimeItem.Length } else { $null }
        runtime_stages = @($runtimeStages)
        postgres_errors = @(if ($runtimeExists -and $runtimeItem.Length -gt 0) { Get-PostgresErrorLines $runtime })
        pg_refused_admin = [bool]($runtimeExists -and
            (Select-String -LiteralPath $runtime -SimpleMatch -Quiet -Pattern 'Execution of PostgreSQL by a user with administrative permissions is not permitted'))
        pg_ready = [bool]($runtimeExists -and (Select-String -LiteralPath $runtime -Pattern 'database system is ready to accept connections' -SimpleMatch -Quiet))
        gateway_log = $gatewayExists
        gateway_log_bytes = if ($gatewayExists) { $gatewayItem.Length } else { $null }
        gateway_stages = @($gatewayStages)
        gateway_errors = @($gatewayErrors)
        migrations_ready = [bool]($gatewayExists -and (Select-String -LiteralPath $gateway -Pattern 'native_migrations_ready' -SimpleMatch -Quiet))
    }
}

function Get-ManagerCrashEvidence {
    $recentErrors = Get-WinEvent -FilterHashtable @{
        LogName = 'Application'; Id = 1000; StartTime = $manager.StartTime
    } -ErrorAction SilentlyContinue
    foreach ($event in $recentErrors) {
        [xml]$details = $event.ToXml()
        $fields = @{}
        foreach ($field in $details.Event.EventData.Data) { $fields[$field.Name] = $field.'#text' }
        if ($fields.AppPath -ieq $ExpectedExecutable) {
            $exception = if ($fields.ExceptionCode -match '^[a-fA-F0-9]{8}$') { $fields.ExceptionCode }
            $module = if ($fields.ModuleName -match '^[a-zA-Z0-9_.-]{1,100}$') { $fields.ModuleName }
            return @{
                exit_code = '0x{0:X8}' -f $manager.ExitCode
                exception = $exception
                module = $module
            }
        }
    }
    return @{ exit_code = '0x{0:X8}' -f $manager.ExitCode }
}

function Get-StartupDiagnostic {
    $start = Find-Control 'start' $startNames -Button
    $startAction = Find-Control 'start' $startNames -Button -Patterns @($invokePattern) -Enabled
    $startName = if ($start -and $start.Current.Name -in $startNames) { $start.Current.Name }
    $stop = Find-Control 'stop' @('Stop', '停止') -Button
    $documentType = [System.Windows.Automation.PropertyCondition]::new(
        $elementType::ControlTypeProperty, [System.Windows.Automation.ControlType]::Document)
    $windows = @(foreach ($candidate in Get-CandidateWindows) {
        $nodes = $candidate.FindAll($descendants, [System.Windows.Automation.Condition]::TrueCondition)
        $summary = for ($index = 0; $index -lt [Math]::Min($nodes.Count, 30); $index++) {
            $node = $nodes[$index].Current
            @{
                id = if ($node.AutomationId -match '^[a-zA-Z0-9_-]{1,64}$') { $node.AutomationId } else { $null }
                type = $node.ControlType.ProgrammaticName
            }
        }
        @{
            hwnd = $candidate.Current.NativeWindowHandle
            class = $candidate.Current.ClassName
            document = [bool]$candidate.FindFirst($descendants, $documentType)
            theme = [bool](Find-Control 'desktop-theme' $themeNames $candidate)
            nodes = @($summary)
        }
    })
    $known = @{
        'service-state' = $knownStartStates + @('Starting', '启动中', 'Service ready', '服务就绪',
            'Unconfirmed', '未确认',
            'Docker Desktop is missing', '未安装 Docker Desktop', 'Docker Desktop unavailable', 'Docker Desktop 不可用',
            'Linux containers required', '需要 Linux 容器模式')
        'service-detail' = @('Refresh local status.', '请刷新本机状态。',
            'First start checks local components and prepares your research database, then opens the workspace using your preferred method.',
            '首次启动会检查本机组件并准备研究数据库。就绪后会按你的偏好打开工作台。',
            'The first start verifies the local runtime and creates the private database.',
            '首次启动会校验本机组件并创建专用数据库。',
            'Local setup needs attention. Open Diagnostics for details.', '本机配置需要检查。请打开运行诊断查看详情。')
        'result-status' = @('Open this screen in the installed FinDashboard desktop app.',
            '请在已安装的 FinDashboard 桌面应用内打开此界面。',
            'Starting the research service…', '正在启动研究服务…') + $serviceFailureMessages
    }
    $status = [ordered]@{
        management_hwnd = $managementHwnd.ToInt64()
        candidate_windows = $windows
        start_found = [bool]$start
        start_enabled = [bool]($start -and $start.Current.IsEnabled)
        start_name = $startName
        start_invokable = [bool]$startAction
        stop_found = [bool]$stop
        stop_enabled = [bool]($stop -and $stop.Current.IsEnabled)
        workbench_controls = @(foreach ($id in @('open-workbench', 'open-workbench-alternate')) {
            $button = Find-Control $id @()
            $pattern = $null
            $name = if ($button -and $button.Current.Name -in ($inAppNames + $browserNames)) {
                $button.Current.Name
            }
            @{
                id = $id
                found = [bool]$button
                name = $name
                enabled = [bool]($button -and $button.Current.IsEnabled)
                offscreen = [bool]($button -and $button.Current.IsOffscreen)
                invoke = [bool]($button -and $button.TryGetCurrentPattern($invokePattern, [ref]$pattern))
            }
        })
        startup = Get-StartupLogEvidence
    }
    foreach ($id in $known.Keys) {
        # Match only known application strings. The manager's configuration and logs may contain secrets.
        $element = Find-Control '' $known[$id]
        $status[$id] = if ($element -and $element.Current.Name -in $known[$id]) { $element.Current.Name } else { $null }
    }
    return ($status | ConvertTo-Json -Depth 5 -Compress)
}

$handler = [Net.Http.HttpClientHandler]::new()
$handler.UseProxy = $false
$handler.AllowAutoRedirect = $false
$http = [Net.Http.HttpClient]::new($handler)
$http.Timeout = [TimeSpan]::FromSeconds(2)
$endpoint = "http://127.0.0.1:$ServicePort/api/research-edition/health"
$action = 'find the management page'
$startDispatch = $null
$startSeconds = $null

function Start-ResearchGateway([int]$ControlWaitSeconds = 40) {
    $script:startDispatch = $null
    $observed = @{ state = $null }
    $controlWait = [Diagnostics.Stopwatch]::StartNew()
    $start = Wait-Uia 'the enabled start control after native status initialization' {
        $control = Find-Control 'start' $startNames -Button -Patterns @($invokePattern) -Enabled
        $serviceState = Find-Control '' $knownStartStates
        if (!$control -or !$serviceState) {
            $observed.state = $null
            return
        }
        # WebView2 can rebuild the accessibility element while the action and service state stay stable.
        $stamp = $control.Current.Name + ' ' + $serviceState.Current.Name
        if ($observed.state -eq $stamp) { return $control }
        $observed.state = $stamp
    } $ControlWaitSeconds
    $actionReadySeconds = $controlWait.Elapsed.TotalSeconds
    $timer = [Diagnostics.Stopwatch]::StartNew()
    try { Invoke-Control $start }
    catch {
        $provider = $_.Exception.GetBaseException()
        if ($provider -isnot [Runtime.InteropServices.COMException] -and
            $provider -isnot [System.Windows.Automation.ElementNotAvailableException]) { throw }
        # The provider may invalidate the element after dispatching the click. Never send it twice.
        $script:startDispatch = '0x{0:X8}' -f $provider.HResult
    }
    [void](Wait-Uia 'the actual research HTTP gateway' {
        try {
            $response = $http.GetAsync($endpoint).GetAwaiter().GetResult()
            try {
                if ($response.IsSuccessStatusCode) {
                    $health = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult() | ConvertFrom-Json
                    return $health.status -eq 'ready'
                }
            } finally { $response.Dispose() }
        } catch {
            $cause = $_.Exception
            while ($cause -and $cause -isnot [Net.Http.HttpRequestException] -and
                $cause -isnot [Threading.Tasks.TaskCanceledException]) {
                $cause = $cause.InnerException
            }
            if (!$cause) { throw }
        }
        if (Find-Control '' $serviceFailureMessages) {
            throw 'The manager reported that the native start operation failed.'
        }
    } 360)
    $seconds = $timer.Elapsed.TotalSeconds

    # The manager publishes its instance state after the gateway answers.
    [void](Wait-Uia 'the saved ready state for the research gateway' {
        $stateRecord = Join-Path $StateDirectory 'state.json'
        if (Test-Path -LiteralPath $stateRecord -PathType Leaf) {
            $state = Get-Content -LiteralPath $stateRecord -Raw | ConvertFrom-Json
            $state.phase -eq 'ready' -and $state.port -eq $ServicePort
        }
    })
    $savedReadySeconds = $timer.Elapsed.TotalSeconds
    $log = Join-Path $StateDirectory 'logs/gateway.log'
    $migrationSeconds = if (Test-Path -LiteralPath $log -PathType Leaf) {
        $marker = Get-Content -LiteralPath $log | Select-String -CaseSensitive `
            -Pattern '^\{"event":\s*"native_migrations_ready",\s*"elapsed_ms":\s*([0-9]+(?:\.[0-9]+)?)\}$' |
            Select-Object -First 1
        if ($marker) {
            [double]::Parse($marker.Matches[0].Groups[1].Value, [Globalization.CultureInfo]::InvariantCulture) / 1000
        }
    }
    return @{
        action_ready_seconds = $actionReadySeconds
        gateway_seconds = $seconds
        saved_ready_seconds = $savedReadySeconds
        migration_and_recovery_seconds = $migrationSeconds
    }
}

function Test-Workbench([bool]$WithSample) {
    $readyText = if ($WithSample) {
        'Native research clean installation verification'
    } else {
        @('No research topics yet', '还没有研究课题')
    }
    $search = @{ expanded = $false }
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $open = Wait-Uia 'the enabled in-app workbench action' {
        $button = Find-Control 'open-workbench' ($inAppNames + $browserNames) -Button
        if ($button -and $button.Current.Name -in $browserNames) {
            if (!$search.expanded) {
                $options = Find-Control '' @('Opening options and address', '打开方式与地址') `
                    -Patterns @($expandPattern, $invokePattern)
                if ($options) {
                    Expand-Control $options
                    $search.expanded = $true
                }
            }
            $button = Find-Control 'open-workbench-alternate' $inAppNames -Button
        }
        $pattern = $null
        if ($button -and $button.Current.IsEnabled -and $button.Current.Name -notin $browserNames -and
            $button.TryGetCurrentPattern($invokePattern, [ref]$pattern)) { return $button }
        $button = Find-Control '' $inAppNames -Button -Patterns @($invokePattern)
        if ($button -and $button.Current.IsEnabled) { return $button }
    } 70
    $actionReadySeconds = $timer.Elapsed.TotalSeconds
    $timer.Restart()
    Invoke-Control $open
    [void](Wait-Uia 'the research workbench topic list to render' {
        foreach ($window in Get-CandidateWindows) {
            if ($window.Current.NativeWindowHandle -ne $managementHwnd.ToInt64() -and
                (Find-Control '' $readyText $window)) {
                return $true
            }
        }
    })
    @{
        action_ready_seconds = $actionReadySeconds
        topic_list_seconds = $timer.Elapsed.TotalSeconds
    }
}

function Stop-ResearchGateway {
    # The gateway can answer before the manager finishes the operation and its
    # client inventory refresh. The stop control is disabled until both return.
    $stop = Wait-Enabled 'stop' @('Stop', '停止') -Button -Seconds 70
    $editionRuntime = Join-Path (Split-Path -Parent $ExpectedExecutable) 'edition/runtime'
    $private = Join-Path $StateDirectory 'private'
    $ownedRuntimeRoots = @($editionRuntime, (Join-Path $private 'postgres-runtime'),
        (Join-Path $private 'service-runtime')) | ForEach-Object {
        [IO.Path]::GetFullPath($_).TrimEnd([char]92, [char]47) + [IO.Path]::DirectorySeparatorChar
    }
    $children = @(Get-Process -Name 'python', 'postgres' -ErrorAction SilentlyContinue | Where-Object {
        $path = $_.Path
        $path -and ($ownedRuntimeRoots | Where-Object { $path.StartsWith($_, [StringComparison]::OrdinalIgnoreCase) })
    })
    try {
        $gateway = @(Get-NetTCPConnection -State Listen -LocalPort $ServicePort |
            Select-Object -ExpandProperty OwningProcess -Unique)
        $postgres = [int](Get-Content -LiteralPath (Join-Path $StateDirectory 'postgres-data/postmaster.pid') -TotalCount 1)
        if (!$gateway.Count -or $postgres -notin $children.Id -or
            ($gateway | Where-Object { $_ -notin $children.Id })) {
            throw 'Cannot establish ownership of the active native research processes.'
        }
        # Open the handles before stopping, so a reused process ID cannot count as a survivor.
        foreach ($child in $children) { [void]$child.Handle }
        $timer = [Diagnostics.Stopwatch]::StartNew()
        Invoke-Control $stop
        [void](Wait-Uia 'the research listener to stop' {
            !(Get-NetTCPConnection -State Listen -LocalPort $ServicePort -ErrorAction SilentlyContinue)
        } 60)
        $listenerSeconds = $timer.Elapsed.TotalSeconds
        [void](Wait-Uia 'the native runtime processes to exit' {
            -not ($children | Where-Object { !$_.HasExited })
        } 30)
        @{
            listener_closed_seconds = $listenerSeconds
            processes_reaped_seconds = $timer.Elapsed.TotalSeconds
            process_count = $children.Count
        }
    } finally {
        foreach ($child in $children) { $child.Dispose() }
    }
}

function Invoke-InstalledResearchProbe([string[]]$Arguments, [string]$LogName) {
    $probeLog = Join-Path (Split-Path -Parent $ResearchEvidence) $LogName
    $savedPreference = $ErrorActionPreference
    Push-Location -LiteralPath (Join-Path $PSScriptRoot '..')
    try {
        $ErrorActionPreference = 'Continue'
        $output = & $PythonExe @Arguments 2> $probeLog
        if ($LASTEXITCODE -ne 0) { throw "The installed research/MCP probe failed with code $LASTEXITCODE. See $LogName." }
        $output | ConvertFrom-Json
    } finally {
        $ErrorActionPreference = $savedPreference
        Pop-Location
    }
}

try {
    $management = Wait-Uia 'the candidate window that exposes the management theme control' {
        foreach ($candidate in Get-CandidateWindows) {
            $theme = Find-Control 'desktop-theme' $themeNames $candidate
            if ($theme -and $theme.Current.IsEnabled) { return $candidate }
        }
    }
    $managementHwnd = [IntPtr]$management.Current.NativeWindowHandle
    $managementSeconds = ([DateTime]::UtcNow - $manager.StartTime.ToUniversalTime()).TotalSeconds
    $action = 'start the gateway and check readiness'
    $start = Start-ResearchGateway
    $startSeconds = $start.gateway_seconds
    $action = 'open the first in-app research workbench'
    $firstWorkbench = if ($VerifyMsixSandbox) { Test-Workbench ([bool]$BeforeReinstall) }

    $action = 'verify research and MCP state'
    $edition = Join-Path (Split-Path -Parent $ExpectedExecutable) 'edition'
    if ($VerifyMsixSandbox) {
        $action = 'verify the installed MSIX sandbox runtime and private files'
        $sandbox = Join-Path $PSScriptRoot '../desktop/native-sandbox/tests/smoke_windows.py'
        $sandboxOutput = Join-Path (Split-Path -Parent $ResearchEvidence) 'msix-sandbox.log'
        $savedPreference = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            $launcher = Join-Path $StateDirectory 'private/sandbox-runtime/runtime/finboard-research-sandbox.exe'
            & $PythonExe $sandbox --launcher $launcher `
                --scratch (Split-Path -Parent $ResearchEvidence) --public-runtime (Join-Path $StateDirectory 'sandbox-python') `
                --private-path $launcher `
                --private-path (Join-Path $edition 'runtime/app/native_entrypoint.py') `
                --private-path (Join-Path $edition 'runtime/postgres/bin/postgres.exe') `
                --private-path (Join-Path $StateDirectory 'private/postgres-runtime/bin/postgres.exe') `
                --private-path (Join-Path $StateDirectory 'private/service-runtime/python/python.exe') `
                --private-path (Join-Path $StateDirectory 'private/service-runtime/git/cmd/git.exe') `
                --private-path (Join-Path $StateDirectory 'private/service-runtime/app/native_entrypoint.py') 2>&1 |
                ForEach-Object { $_.ToString() } | Set-Content -LiteralPath $sandboxOutput -Encoding UTF8
            if ($LASTEXITCODE -ne 0) { throw "MSIX sandbox isolation failed. See $sandboxOutput." }
        } finally { $ErrorActionPreference = $savedPreference }
    }
    $action = 'register research code and complete a sample run through installed MCP'
    $arguments = @('-m', 'scripts.smoke_research_native_installed', '--port', $ServicePort,
        '--state', $StateDirectory, '--edition', $edition)
    $research = if ($BeforeReinstall) {
        Invoke-InstalledResearchProbe ($arguments + @('--before-reinstall', $BeforeReinstall)) 'reinstalled-research.log'
    } else {
        Invoke-InstalledResearchProbe $arguments 'installed-research.log'
    }
    @{ start_seconds=$startSeconds; research=$research } |
        ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $ResearchEvidence -Encoding UTF8

    $action = 'stop the gateway before restarting'
    $stop = Stop-ResearchGateway
    $action = 'restart the gateway and check readiness'
    # Reaping the service processes can precede completion of the manager's client inventory.
    $restart = Start-ResearchGateway -ControlWaitSeconds 70
    $restartSeconds = $restart.gateway_seconds
    $action = 'open the in-app research workbench after restarting'
    $restartWorkbench = if ($VerifyMsixSandbox) { Test-Workbench $true }
    $action = 'read the frozen research evidence through the same MCP client after restarting'
    $research = Invoke-InstalledResearchProbe ($arguments + @('--before-restart', $ResearchEvidence)) 'restarted-research.log'
    @{
        start_seconds = $startSeconds
        restart_action_ready_seconds = $restart.action_ready_seconds
        restart_seconds = $restartSeconds
        restart_verified = $true
        research = $research
    } |
        ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $ResearchEvidence -Encoding UTF8

    $action = 'stop the restarted gateway and check the listener'
    $restartStop = Stop-ResearchGateway

    $action = 'open the maintenance section'
    if (!(Find-Control 'show-purge' @('Remove everything…', '彻底卸载…') -Button)) {
        $maintenance = Wait-Uia 'the maintenance disclosure control' {
            Find-Control '' @('Backup, recovery and removal', '备份、恢复与卸载', 'Installation and removal', '安装维护与卸载') -Patterns @($expandPattern, $invokePattern)
        }
        Expand-Control $maintenance
    }
    if ($UninstallMode -eq 'preserve') {
        $exitControl = Wait-Enabled 'preserve' @('Uninstall and keep research data', '卸载并保留研究数据') -Button
    } else {
        $action = 'open the removal prompt and enter its confirmation'
        Expand-Control (Wait-Enabled 'show-purge' @('Remove everything…', '彻底卸载…') -Button)
        $confirmation = Wait-Enabled 'confirmation' @(
            'Type the confirmation phrase DELETE-THIS-INSTANCE', '输入确认文字 DELETE-THIS-INSTANCE')
        (Get-ControlPattern $confirmation $valuePattern).SetValue('DELETE-THIS-INSTANCE')
        $exitControl = Wait-Enabled 'purge' @('Delete this instance and its research data', '删除本实例和研究数据') -Button
    }
    $action = 'exit the manager normally'
    $removalStartedTicks = [Diagnostics.Stopwatch]::GetTimestamp()
    try { Invoke-Control $exitControl }
    catch [System.Windows.Automation.ElementNotAvailableException] {
        if (!$manager.WaitForExit(3000)) { throw }
    }
    @{
        technology = 'windows-uia'
        research = $research
        start_seconds = $startSeconds
        restart_seconds = $restartSeconds
        management_seconds = $managementSeconds
        start_saved_ready_seconds = $start.saved_ready_seconds
        restart_action_ready_seconds = $restart.action_ready_seconds
        first_migration_and_recovery_seconds = $start.migration_and_recovery_seconds
        restart_migration_and_recovery_seconds = $restart.migration_and_recovery_seconds
        restart_saved_ready_seconds = $restart.saved_ready_seconds
        first_workbench_action_ready_seconds = $firstWorkbench.action_ready_seconds
        first_workbench_seconds = $firstWorkbench.topic_list_seconds
        restart_workbench_action_ready_seconds = $restartWorkbench.action_ready_seconds
        restart_workbench_seconds = $restartWorkbench.topic_list_seconds
        stop = $stop
        restart_stop = $restartStop
        removal_started_ticks = $removalStartedTicks
        stopped = $true
        restart_verified = $true
        start_dispatch_hresult = $startDispatch
    } |
        ConvertTo-Json -Depth 6 -Compress
} catch {
    $failure = $_.Exception.Message
    if ($startDispatch) { $failure += " The start control's Invoke returned $startDispatch." }
    if ($null -ne $startSeconds) { $failure += " The gateway returned ready after $startSeconds seconds." }
    if (!$manager.HasExited) {
        try { $failure += ' ' + (Get-StartupDiagnostic) }
        catch { $failure += ' Startup UI state was unavailable.' }
    } else {
        try {
            $failure += ' ' + (@{ manager = Get-ManagerCrashEvidence; startup = Get-StartupLogEvidence } |
                ConvertTo-Json -Depth 4 -Compress)
        } catch { $failure += ' Startup crash state was unavailable.' }
    }
    throw "UI Automation failed while attempting to ${action}. $failure"
} finally {
    $http.Dispose()
    $manager.Dispose()
}
