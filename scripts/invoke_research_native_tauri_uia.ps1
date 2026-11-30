#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][int]$ManagerPid,
    [Parameter(Mandatory = $true)][string]$ExpectedExecutable,
    [Parameter(Mandatory = $true)][ValidateRange(1024, 65535)][int]$ServicePort,
    [Parameter(Mandatory = $true)][ValidateSet('health', 'clean', 'seed', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$StateDirectory,
    [Parameter(Mandatory = $true)][string]$PythonExe,
    [string]$PreviousEvidence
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

$window = Wait-Uia 'manager window' {
    $manager.Refresh()
    if ($manager.MainWindowHandle -ne [IntPtr]::Zero) {
        [System.Windows.Automation.AutomationElement]::FromHandle($manager.MainWindowHandle)
    }
}
$elementType = [System.Windows.Automation.AutomationElement]
$descendants = [System.Windows.Automation.TreeScope]::Descendants
$invokePattern = [System.Windows.Automation.InvokePattern]::Pattern
$expandPattern = [System.Windows.Automation.ExpandCollapsePattern]::Pattern
$valuePattern = [System.Windows.Automation.ValuePattern]::Pattern
$rangePattern = [System.Windows.Automation.RangeValuePattern]::Pattern

function Find-Control([string]$Id, [string[]]$Names, $Scope = $window, [switch]$Button, $Patterns) {
    $conditions = @()
    if ($Id) {
        $conditions += [System.Windows.Automation.PropertyCondition]::new($elementType::AutomationIdProperty, $Id)
    }
    foreach ($name in $Names) {
        $conditions += [System.Windows.Automation.PropertyCondition]::new($elementType::NameProperty, $name)
    }
    foreach ($condition in $conditions) {
        if ($Button) {
            $type = [System.Windows.Automation.PropertyCondition]::new(
                $elementType::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)
            $condition = [System.Windows.Automation.AndCondition]::new(
                [System.Windows.Automation.Condition[]]@($condition, $type))
        }
        foreach ($target in $Scope.FindAll($descendants, $condition)) {
            if (!$Patterns) { return $target }
            foreach ($required in $Patterns) {
                $supported = $null
                if ($target.TryGetCurrentPattern($required, [ref]$supported)) { return $target }
            }
        }
    }
}

function Wait-Enabled([string]$Id, [string[]]$Names, [switch]$Button) {
    Wait-Uia ($Id + $Names[0]) {
        $target = Find-Control $Id $Names -Button:$Button
        if ($target -and $target.Current.IsEnabled) { return $target }
    }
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

$handler = [Net.Http.HttpClientHandler]::new()
$handler.UseProxy = $false
$handler.AllowAutoRedirect = $false
$http = [Net.Http.HttpClient]::new($handler)
$http.Timeout = [TimeSpan]::FromSeconds(2)
$endpoint = "http://127.0.0.1:$ServicePort/api/research-edition/health"
$action = 'set the local port'
try {
    $port = Wait-Enabled 'port' @('Local port', '本机端口')
    $portPattern = $null
    if ($port.TryGetCurrentPattern($rangePattern, [ref]$portPattern)) {
        $portPattern.SetValue([double]$ServicePort)
    } else {
        $portPattern = Get-ControlPattern $port $valuePattern
        $portPattern.SetValue([string]$ServicePort)
    }
    if ([int]$portPattern.Current.Value -ne $ServicePort) { throw 'The port control did not accept the test port.' }
    $action = 'start the gateway and check readiness'
    $timer = [Diagnostics.Stopwatch]::StartNew()
    Invoke-Control (Wait-Enabled 'start' @('Install and start', 'Start service', '安装并启动', '启动服务') -Button)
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
            $cause = $_.Exception.GetBaseException()
            if ($cause -isnot [Net.Http.HttpRequestException] -and
                $cause -isnot [Threading.Tasks.TaskCanceledException]) { throw }
        }
    } 180)
    $startSeconds = $timer.Elapsed.TotalSeconds

    if ($Mode -eq 'seed') {
        $action = 'open the other local client connection dialog'
        $label = Wait-Uia 'other local client row' {
            Find-Control '' @('Other local clients', 'Other local client', '其他本机客户端')
        }
        $row = [System.Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($label)
        $setup = $null
        for ($level = 0; $row -and !$setup -and $level -lt 4; $level++) {
            $setup = Find-Control '' @('Setup instructions', '接入说明') $row -Button
            $row = [System.Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($row)
        }
        if (!$setup) { throw 'The other local client row did not expose the setup action.' }
        Invoke-Control $setup
        $heading = Wait-Enabled 'harness-dialog-title' @('Other local clients', 'Other local client', '其他本机客户端')
        if ($heading.Current.Name -notin @('Other local clients', 'Other local client', '其他本机客户端')) {
            throw 'The manager opened a different connection dialog.'
        }
        $action = 'prepare the local MCP connection'
        $nameField = Wait-Enabled 'generic-name' @('Client name', '客户端名称')
        (Get-ControlPattern $nameField $valuePattern).SetValue('msi-upgrade-e2e')
        Invoke-Control (Wait-Enabled 'generic-prepare' @('Show connection settings', '显示接入配置') -Button)
        [void](Wait-Enabled 'generic-config' @('Local connection settings', '本机接入配置'))
        Invoke-Control (Wait-Enabled 'harness-close' @('Done', '完成') -Button)
    }

    $research = $null
    if ($Mode -in @('seed', 'verify')) {
        $action = 'verify research and MCP state'
        $arguments = @('-m', 'scripts.smoke_research_native_upgrade', '--port', $ServicePort, '--state', $StateDirectory)
        if ($Mode -eq 'verify') { $arguments += @('--previous-evidence', $PreviousEvidence) }
        Push-Location -LiteralPath (Join-Path $PSScriptRoot '..')
        try {
            $smoke = & $PythonExe @arguments
            if ($LASTEXITCODE -ne 0) { throw "The installed research/MCP probe failed with code $LASTEXITCODE." }
            $research = $smoke | ConvertFrom-Json
        } finally { Pop-Location }
    }

    $action = 'stop the gateway and check the listener'
    Invoke-Control (Wait-Enabled 'stop' @('Stop', '停止') -Button)
    [void](Wait-Uia 'the research listener to stop' {
        !(Get-NetTCPConnection -State Listen -LocalPort $ServicePort -ErrorAction SilentlyContinue)
    } 60)

    if ($Mode -eq 'clean') {
        $action = 'open the maintenance section'
        if (!(Find-Control 'show-purge' @('Remove everything…', '彻底卸载…') -Button)) {
            $maintenance = Wait-Uia 'the maintenance disclosure control' {
                Find-Control '' @('Installation and removal', '安装维护与卸载') -Patterns @($expandPattern, $invokePattern)
            }
            Expand-Control $maintenance
        }
        $action = 'open the removal prompt and enter its confirmation'
        Expand-Control (Wait-Enabled 'show-purge' @('Remove everything…', '彻底卸载…') -Button)
        $confirmation = Wait-Enabled 'confirmation' @(
            'Type the confirmation phrase DELETE-THIS-INSTANCE', '输入确认文字 DELETE-THIS-INSTANCE')
        (Get-ControlPattern $confirmation $valuePattern).SetValue('DELETE-THIS-INSTANCE')
        $exitControl = Wait-Enabled 'purge' @('Delete this instance and its research data', '删除本实例和研究数据') -Button
    } else {
        $action = 'choose quit in the window close setting'
        Expand-Control (Wait-Enabled 'close-behavior' @('Close button', '关闭按钮'))
        $quitChoice = Wait-Enabled '' @('Quit and stop research services', '退出并停止研究服务')
        $select = [System.Windows.Automation.SelectionItemPattern]::Pattern
        (Get-ControlPattern $quitChoice $select).Select()
        $exitControl = Wait-Enabled '' @('Close', '关闭') -Button
    }
    $action = 'exit the manager normally'
    try { Invoke-Control $exitControl }
    catch [System.Windows.Automation.ElementNotAvailableException] {
        if (!$manager.WaitForExit(3000)) { throw }
    }
    @{ technology='windows-uia'; research=$research; start_seconds=$startSeconds; stopped=$true } |
        ConvertTo-Json -Depth 6 -Compress
} catch {
    throw "UI Automation failed while attempting to ${action}. $($_.Exception.Message)"
} finally {
    $http.Dispose()
    $manager.Dispose()
}
