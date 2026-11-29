# Discover installed Windows harnesses without launching any client.
$DesktopManagedHarnesses = @("codex", "dsh", "opencode", "claude", "gemini")

function Get-DesktopHarnessDirectories {
    $known = [ordered]@{}
    if ($env:APPDATA) { $known[(Join-Path $env:APPDATA "npm")] = "npm" }
    if ($env:LOCALAPPDATA) {
        $known[(Join-Path $env:LOCALAPPDATA "Microsoft/WinGet/Links")] = "winget"
        $known[(Join-Path $env:LOCALAPPDATA "Volta/bin")] = "volta"
    }
    $known[(Join-Path $HOME "scoop/shims")] = "scoop"
    $npmPrefix = $env:NPM_CONFIG_PREFIX
    if (!$npmPrefix) {
        $npmFile = if ($env:NPM_CONFIG_USERCONFIG) { $env:NPM_CONFIG_USERCONFIG } else { Join-Path $HOME ".npmrc" }
        if ($npmFile -match '^[a-zA-Z]:[\\/]') {
            $line = Get-Content -LiteralPath $npmFile -ErrorAction SilentlyContinue |
                Where-Object { $_ -match '^\s*prefix\s*=' } | Select-Object -Last 1
            if ($line) { $npmPrefix = ($line -split '=', 2)[1].Trim().Trim('"', "'") }
        }
    }
    if ($npmPrefix) { $known[$npmPrefix] = "npm" }
    $seen = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
    $paths = @($env:Path, [Environment]::GetEnvironmentVariable("Path", "User"),
        [Environment]::GetEnvironmentVariable("Path", "Machine")) -join ";"
    foreach ($raw in @($paths -split ';') + @($known.Keys)) {
        $path = [Environment]::ExpandEnvironmentVariables($raw.Trim().Trim('"'))
        if ($path -notmatch '^[a-zA-Z]:[\\/]') { continue }
        try { $path = [IO.Path]::GetFullPath($path) } catch { continue }
        if (!$seen.Add($path)) { continue }
        $source = $known[$path]
        if (!$source) { $source = "path" }
        [PSCustomObject]@{path = $path; source = $source}
    }
}

function Get-DesktopCodexPackage {
    if (Get-Command Get-AppxPackage -ErrorAction SilentlyContinue) {
        return (Get-AppxPackage -Name OpenAI.Codex -ErrorAction SilentlyContinue |
            Sort-Object Version -Descending | Select-Object -First 1)
    }
}

function Get-DesktopHarnessInventory {
    $commands = [ordered]@{
        codex = "codex"; dsh = "dsh"; opencode = "opencode"; claude = "claude"; gemini = "gemini"
        zcode = "zcode"; cursor = "cursor"; vscode = "code"; copilot = "copilot"
    }
    $packages = @{
        codex = "@openai/codex"; dsh = "@deepseek-ai/dsh"; opencode = "opencode-ai"
        claude = "@anthropic-ai/claude-code"; gemini = "@google/gemini-cli"; copilot = "@github/copilot"
    }
    $package = Get-DesktopCodexPackage
    $programs = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
    if ($package.InstallLocation) {
        $cli = Join-Path $package.InstallLocation "app/resources/codex.exe"
        [void]$programs.Add($cli)
        [PSCustomObject]@{name = "codex"; surface = "desktop"; source = "store"; path = $package.InstallLocation
            program = if (Test-Path -LiteralPath $cli -PathType Leaf) { $cli }}
    }
    foreach ($directory in Get-DesktopHarnessDirectories) {
        if (!(Test-Path -LiteralPath $directory.path -PathType Container)) { continue }
        foreach ($name in $commands.Keys) {
            # One npm installation can expose .cmd, .ps1 and a POSIX shim in the same directory.
            foreach ($extension in @(".exe", ".cmd")) {
                $path = Join-Path $directory.path ($commands[$name] + $extension)
                if (!(Test-Path -LiteralPath $path -PathType Leaf)) { continue }
                if (!$programs.Add($path)) { break }
                $source = $directory.source
                if ($packages[$name] -and (Test-Path -LiteralPath (Join-Path $directory.path "node_modules/$($packages[$name])/package.json"))) {
                    $source = "npm"
                }
                [PSCustomObject]@{name = $name; surface = "cli"; source = $source; path = $path; program = $path}
                break
            }
        }
    }
    $registry = @("HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*")
    $desktopNames = [ordered]@{
        dsh = '^DeepSeek Harness(?:$|\s)'; opencode = '^OpenCode(?:$|\s)'
        zcode = '^ZCode(?:$|\s)'; cursor = '^Cursor(?:$|\s)'; vscode = '^(Microsoft )?Visual Studio Code(?:$|\s)'
        'claude-desktop' = '^Claude( Desktop)?(?:$| \()'
    }
    $seen = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
    foreach ($app in Get-ItemProperty -Path $registry -ErrorAction SilentlyContinue) {
        if (!$app.DisplayName) { continue }
        foreach ($name in $desktopNames.Keys) {
            if ($app.DisplayName -notmatch $desktopNames[$name]) { continue }
            $location = $app.InstallLocation
            if (!$location -and $app.DisplayIcon -match '^"?([a-zA-Z]:.+?\.exe)"?(?:,-?\d+)?$') {
                $location = Split-Path -Parent $Matches[1]
            }
            if (!$seen.Add("$name|${location}")) { break }
            $program = $null
            if ($name -ceq "opencode" -and $location) {
                $bundled = Join-Path $location "resources/opencode-cli.exe"
                if (Test-Path -LiteralPath $bundled -PathType Leaf) { $program = $bundled }
            }
            [PSCustomObject]@{name = $name; surface = "desktop"; source = "registry"; path = $location; program = $program}
            break
        }
    }
    foreach ($editor in @(".vscode/extensions", ".vscode-insiders/extensions", ".cursor/extensions")) {
        $path = Join-Path $HOME $editor
        $extension = Get-ChildItem -LiteralPath $path -Filter "openai.chatgpt-*" -Directory -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($extension) {
            [PSCustomObject]@{name = "codex"; surface = "editor"; source = "extension"; path = $path; program = $null}
        }
    }
}

function Invoke-DesktopHarnessProgram([string]$Program, [string[]]$Arguments, [int]$Timeout = 25) {
    if ([IO.Path]::GetExtension($Program) -ine ".cmd") {
        return Invoke-DesktopNative $Program $Arguments $Timeout
    }
    # ProcessStartInfo cannot start npm .cmd directly. Pass argv as data to PowerShell.
    $payload = [Convert]::ToBase64String($Utf8.GetBytes(
        (@{file = $Program; argv = $Arguments} | ConvertTo-Json -Compress)))
    $script = @'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
$data = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__PAYLOAD__')) | ConvertFrom-Json
$arguments = @($data.argv)
& $data.file @arguments
exit $LASTEXITCODE
'@
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($script.Replace("__PAYLOAD__", $payload)))
    $powershell = Join-Path $env:WINDIR "System32/WindowsPowerShell/v1.0/powershell.exe"
    return Invoke-DesktopNative $powershell @("-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", $encoded) $Timeout
}

function Find-DesktopHarnessProgram([string]$Name) {
    foreach ($candidate in Get-DesktopHarnessInventory) {
        if ($candidate.name -cne $Name -or !$candidate.program) { continue }
        try {
            $arguments = if ($Name -ceq "codex") { @("plugin", "marketplace", "list", "--json") } else { @("--version") }
            $probe = Invoke-DesktopHarnessProgram $candidate.program $arguments 7
            if ($probe.exitCode -eq 0) { return $candidate.program }
        } catch { continue }
    }
}

function Get-DesktopJsonHarnessFile([string]$Name) {
    if ($Name -ceq "claude") {
        return (Join-Path $(if ($env:CLAUDE_CONFIG_DIR) { $env:CLAUDE_CONFIG_DIR } else { $HOME }) ".claude.json")
    }
    if ($Name -ceq "gemini") {
        return (Join-Path $(if ($env:GEMINI_CLI_HOME) { $env:GEMINI_CLI_HOME } else { $HOME }) ".gemini/settings.json")
    }
    throw "desktop_invalid_arguments: Unknown local JSON client."
}

function Get-DesktopBridgeArguments([string]$Name) {
    return @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", (Join-Path $Root "mcp-bridge.ps1"),
        "-InstallRoot", $Root, "-Client", $Name)
}

function Update-DesktopJsonHarness([string]$Name, [switch]$Remove, [switch]$Check) {
    $path = Get-DesktopJsonHarnessFile $Name
    Assert-DesktopPath $path
    $config = if (Test-Path -LiteralPath $path -PathType Leaf) {
        Read-DesktopJson $path "desktop_client_setup: The client settings could not be read."
    } else { [PSCustomObject]@{} }
    if ($config -isnot [PSCustomObject] -or ($null -ne $config.mcpServers -and $config.mcpServers -isnot [PSCustomObject])) {
        throw "desktop_client_setup: The client settings do not contain a valid MCP server map."
    }
    $property = if ($config.mcpServers) { $config.mcpServers.PSObject.Properties[$DesktopProject] }
    $arguments = @(Get-DesktopBridgeArguments $Name)
    if ($property) {
        $server = $property.Value
        $ours = $server.command -ieq "powershell.exe" -and
            ($server.args -join [char]0) -ceq ($arguments -join [char]0)
        if (!$ours) { throw "desktop_client_conflict: An unrelated server already uses this Desktop instance's name." }
    }
    if ($Check) { return [bool]$property }
    if ($Remove) {
        if (!$property) { return }
        $config.mcpServers.PSObject.Properties.Remove($DesktopProject)
    } else {
        if ($property) { return }
        if (!(Find-DesktopHarnessProgram $Name)) {
            throw "desktop_client_missing: Install the selected CLI and retry."
        }
        if (!$config.mcpServers) { $config | Add-Member -NotePropertyName mcpServers -NotePropertyValue ([PSCustomObject]@{}) -Force }
        $entry = @{command = "powershell.exe"; args = $arguments}
        if ($Name -ceq "claude") { $entry.type = "stdio" }
        $config.mcpServers | Add-Member -NotePropertyName $DesktopProject -NotePropertyValue $entry
    }
    Write-File $path ($config | ConvertTo-Json -Depth 100)
}
