#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][int]$ManagerPid,
    [Parameter(Mandatory = $true)][string]$ExpectedExecutable,
    [ValidateRange(5, 55)][int]$TimeoutSeconds = 40
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$manager = Get-Process -Id $ManagerPid
$expected = (Resolve-Path -LiteralPath $ExpectedExecutable).ProviderPath
if ($manager.Path -ine $expected) { throw 'The PID does not belong to the candidate manager.' }
if ($manager.SessionId -eq 0 -or $manager.SessionId -ne (Get-Process -Id $PID).SessionId) {
    throw 'Start the probe on the same interactive desktop as the candidate manager.'
}

$deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
function Wait-Probe([string]$What, [scriptblock]$Find) {
    while ([DateTime]::UtcNow -lt $deadline -and !$manager.HasExited) {
        try {
            $found = & $Find
            if ($found) { return $found }
        } catch [System.Windows.Automation.ElementNotAvailableException] {
            # Chromium may replace its accessibility tree during startup.
        }
        Start-Sleep -Milliseconds 150
    }
    throw "UI Automation timed out waiting for $What."
}

$window = Wait-Probe 'candidate window' {
    $manager.Refresh()
    if ($manager.MainWindowHandle -ne [IntPtr]::Zero) {
        [System.Windows.Automation.AutomationElement]::FromHandle($manager.MainWindowHandle)
    }
}

function Get-Control([string]$Id, [string[]]$Names) {
    $type = [System.Windows.Automation.AutomationElement]
    $scope = [System.Windows.Automation.TreeScope]::Descendants
    $condition = [System.Windows.Automation.PropertyCondition]::new($type::AutomationIdProperty, $Id)
    $control = $window.FindFirst($scope, $condition)
    if ($control) { return $control }
    foreach ($name in $Names) {
        $condition = [System.Windows.Automation.PropertyCondition]::new($type::NameProperty, $name)
        $control = $window.FindFirst($scope, $condition)
        if ($control) { return $control }
    }
}

function Get-Theme {
    Get-Control 'desktop-theme' @('Switch to light theme', 'Switch to dark theme', '切换到浅色主题', '切换到深色主题')
}

function Get-PortField {
    $control = Get-Control 'port' @('Local port', '本机端口')
    if (!$control -or !$control.Current.IsEnabled) { return }
    $pattern = $null
    foreach ($type in @([System.Windows.Automation.RangeValuePattern], [System.Windows.Automation.ValuePattern])) {
        if ($control.TryGetCurrentPattern($type::Pattern, [ref]$pattern) -and !$pattern.Current.IsReadOnly) {
            return @{ control = $control; pattern = $pattern; type = $type.Name }
        }
    }
}

$theme = Wait-Probe 'theme button' { Get-Theme }
$themeName = $theme.Current.Name
$themeAutomationId = $theme.Current.AutomationId
$invoke = [System.Windows.Automation.InvokePattern]::Pattern
try {
    $theme.GetCurrentPattern($invoke).Invoke()
    [void](Wait-Probe 'changed theme label' {
        $current = Get-Theme
        $current -and $current.Current.Name -and $current.Current.Name -cne $themeName
    })
} finally {
    $current = Get-Theme
    if ($current -and $current.Current.Name -cne $themeName) {
        $current.GetCurrentPattern($invoke).Invoke()
    }
}
[void](Wait-Probe 'restored theme label' { (Get-Theme).Current.Name -ceq $themeName })

$options = Get-Control 'startup-options' @('Startup options', '启动选项')
if ($options -and !(Get-Control 'port' @('Local port', '本机端口'))) {
    $options.GetCurrentPattern($invoke).Invoke()
}
$field = Wait-Probe 'editable port' { Get-PortField }
$original = [int]$field.pattern.Current.Value
$candidate = if ($original -lt 65535) { $original + 1 } else { $original - 1 }
try {
    $field.pattern.SetValue($candidate)
    [void](Wait-Probe 'changed port value' { [int](Get-PortField).pattern.Current.Value -eq $candidate })
} finally {
    (Get-PortField).pattern.SetValue($original)
}
[void](Wait-Probe 'restored port value' { [int](Get-PortField).pattern.Current.Value -eq $original })

[ordered]@{
    technology = 'windows-uia'
    session_id = $manager.SessionId
    theme_automation_id = $themeAutomationId
    port_automation_id = $field.control.Current.AutomationId
    port_pattern = $field.type
    theme_invoke_and_restore = $true
    port_value_and_restore = $true
} | ConvertTo-Json -Compress
