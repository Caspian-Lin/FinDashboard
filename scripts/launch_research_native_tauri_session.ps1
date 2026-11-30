#requires -Version 7.4
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Executable,
    [Parameter(Mandatory = $true)][string]$LaunchRecord,
    [Parameter(Mandatory = $true)][string]$ExpectedSid,
    [Parameter(Mandatory = $true)][ValidateRange(1024, 65535)][int]$DebugPort,
    [switch]$Reduced
)

$ErrorActionPreference = 'Stop'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$result = @{
    session_id = (Get-Process -Id $PID).SessionId
    interactive = [Environment]::UserInteractive
    same_user = $identity.User.Value -eq $ExpectedSid
    administrator = ([Security.Principal.WindowsPrincipal]::new($identity)).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
    restricted_launch = [bool]$Reduced
}
$groups = & "$env:WINDIR/System32/whoami.exe" /groups /fo csv /nh
$integrity = [regex]::Match(($groups -join ' '), '"S-1-16-(\d+)"')
$result.integrity_rid = if ($integrity.Success) { [int]$integrity.Groups[1].Value } else { 0 }

function Publish-LaunchRecord {
    $temp = $LaunchRecord + '.part'
    $result | ConvertTo-Json | Set-Content -LiteralPath $temp -Encoding utf8
    Move-Item -LiteralPath $temp -Destination $LaunchRecord
}

$manager = $null
$limitedHelper = $null
try {
    if (!$result.same_user -or !$result.interactive -or $result.session_id -eq 0) {
        throw 'The launcher needs the test account in an interactive Windows session.'
    }
    if ($result.integrity_rid -ge 12288 -and !$Reduced) {
        Add-Type -Path (Join-Path $PSScriptRoot 'native_tauri_test_tokens.cs')
        $command = Join-Path $PSHOME 'pwsh.exe'
        $arguments = @(
            '-NoLogo', '-NoProfile', '-NonInteractive', '-File', ('"' + $PSCommandPath + '"'),
            '-Executable', ('"' + $Executable + '"'), '-LaunchRecord', ('"' + $LaunchRecord + '"'),
            '-ExpectedSid', $ExpectedSid, '-DebugPort', $DebugPort, '-Reduced'
        ) -join ' '
        $limitedHelper = [FinboardTauriTestTokens]::StartSameUserMedium($command, $arguments, $PSScriptRoot)
        $limitedHelper.WaitForExit()
        if (!(Test-Path -LiteralPath $LaunchRecord)) {
            throw "The restricted launcher exited without a launch record (exit $($limitedHelper.ExitCode))."
        }
        exit $limitedHelper.ExitCode
    }
    if ($result.integrity_rid -ne 8192 -or $result.administrator) {
        throw 'The launcher needs the unelevated test account token for WebView2 debugging.'
    }
    $manager = Start-Process -FilePath $Executable -WorkingDirectory (Split-Path -Parent $Executable) -PassThru -Environment @{
        WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = "--remote-debugging-address=127.0.0.1 --remote-debugging-port=$DebugPort"
    } -RedirectStandardOutput ($LaunchRecord + '.stdout.log') -RedirectStandardError ($LaunchRecord + '.stderr.log')
    $result.pid = $manager.Id
    Publish-LaunchRecord
    $manager.WaitForExit()
    exit $manager.ExitCode
} catch {
    if (!(Test-Path -LiteralPath $LaunchRecord)) {
        $result.error = $_.Exception.Message
        Publish-LaunchRecord
    }
    throw
} finally {
    if ($manager) {
        if (!$manager.HasExited) { $manager.Kill(); [void]$manager.WaitForExit(10000) }
        $manager.Dispose()
    }
    if ($limitedHelper) {
        if (!$limitedHelper.HasExited) { $limitedHelper.Kill(); [void]$limitedHelper.WaitForExit(10000) }
        $limitedHelper.Dispose()
    }
}
