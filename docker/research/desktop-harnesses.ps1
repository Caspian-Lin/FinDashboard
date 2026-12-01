# Discover installed Windows harnesses without launching any client.
$DesktopManagedHarnesses = @("codex", "dsh", "opencode", "claude", "gemini", "antigravity")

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

function Get-DesktopClaudePackages {
    if (Get-Command Get-AppxPackage -ErrorAction SilentlyContinue) {
        Get-AppxPackage -Name Claude -ErrorAction SilentlyContinue |
            Where-Object InstallLocation | Sort-Object Version -Descending
    }
}

function Get-DesktopHarnessInventory {
    $commands = [ordered]@{
        codex = "codex"; dsh = "dsh"; opencode = @("opencode", "opencode2"); claude = "claude"; gemini = "gemini"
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
            foreach ($command in $commands[$name]) {
                # One installation can expose .cmd, .ps1 and a POSIX shim in the same directory.
                foreach ($extension in @(".exe", ".cmd")) {
                    $path = Join-Path $directory.path ($command + $extension)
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
    }
    $claudePackages = @(Get-DesktopClaudePackages)
    foreach ($app in $claudePackages) {
        $source = if ($app.SignatureKind -eq "Store") { "store" } else { "msix" }
        [PSCustomObject]@{name = "claude-desktop"; surface = "desktop"; source = $source
            path = $app.InstallLocation; program = $null}
    }
    $registry = @("HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*")
    $desktopNames = [ordered]@{
        dsh = '^DeepSeek Harness(?:$|\s)'; opencode = '^OpenCode(?:$|\s)'
        zcode = '^ZCode(?:$|\s)'; cursor = '^Cursor(?:$|\s)'; vscode = '^(Microsoft )?Visual Studio Code(?:$|\s)'
        antigravity = '^(?:Google )?Antigravity(?: Desktop| App| IDE)?(?:$|\s+v?\d)'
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
            if ($name -ceq "claude-desktop" -and $location -iin @($claudePackages.InstallLocation)) { break }
            $program = $null
            if ($location) {
                $relative = switch -CaseSensitive ($name) {
                    "opencode" { "resources/opencode-cli.exe" }
                    "dsh" { "resources/runtime/cli/bin/dsh.cmd" }
                    "antigravity" { "Antigravity.exe" }
                }
                if ($relative) {
                    $bundled = Join-Path $location $relative
                    if (Test-Path -LiteralPath $bundled -PathType Leaf) { $program = $bundled }
                }
            }
            [PSCustomObject]@{name = $name; surface = "desktop"; source = "registry"; path = $location; program = $program}
            break
        }
    }
    if ($env:LOCALAPPDATA) {
        $location = Join-Path $env:LOCALAPPDATA "Programs/antigravity"
        $program = Join-Path $location "Antigravity.exe"
        if ((Test-Path -LiteralPath $program -PathType Leaf) -and $seen.Add("antigravity|$location")) {
            [PSCustomObject]@{name = "antigravity"; surface = "desktop"; source = "local"
                path = $location; program = $program}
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

function Get-DesktopHarnessCandidates([string]$Name) {
    if ($DesktopSelectedInstallation -and $DesktopSelectedInstallation.name -ceq $Name) {
        return $DesktopSelectedInstallation
    }
    Get-DesktopHarnessInventory | Where-Object { $_.name -ceq $Name -and $_.program }
}

function Find-DesktopHarnessProgram([string]$Name) {
    foreach ($candidate in (Get-DesktopHarnessCandidates $Name)) {
        try {
            # A missing marketplace manifest makes `list` fail even on a supported Codex.
            $arguments = if ($Name -ceq "codex") { @("plugin", "marketplace", "remove", "--help") } else { @("--version") }
            $probe = Invoke-DesktopHarnessProgram $candidate.program $arguments 7
            if ($probe.exitCode -eq 0) { return $candidate.program }
        } catch { continue }
    }
}

function Get-DesktopOpenCodeGeneration {
    $candidates = @(Get-DesktopHarnessCandidates "opencode" | Sort-Object { $_.surface -cne "desktop" })
    if (!$candidates.Count) { throw "desktop_client_missing: Install OpenCode and retry its Desktop setup." }
    foreach ($candidate in $candidates) {
        try { $probe = Invoke-DesktopHarnessProgram $candidate.program @("--version") 7 }
        catch { continue }
        # Releases may print either a bare semver or an OpenCode-prefixed version line.
        if ($probe.exitCode -eq 0 -and $probe.stdout -match '(?im)^\s*(?:opencode\s+)?v?([12])\.\d+\.\d+(?:[-+][\w.+-]+)?\s*$') {
            return $Matches[1]
        }
    }
    throw "desktop_opencode_version: The selected OpenCode installation must report a supported 1.x or 2.x version."
}

function Get-DesktopJsonHarnessFile([string]$Name) {
    if ($Name -ceq "claude") {
        return (Join-Path $(if ($env:CLAUDE_CONFIG_DIR) { $env:CLAUDE_CONFIG_DIR } else { $HOME }) ".claude.json")
    }
    if ($Name -ceq "gemini") {
        return (Join-Path $(if ($env:GEMINI_CLI_HOME) { $env:GEMINI_CLI_HOME } else { $HOME }) ".gemini/settings.json")
    }
    if ($Name -ceq "antigravity") {
        return (Join-Path (Get-DesktopClientWorkspace $Name) ".agents/mcp_config.json")
    }
    throw "desktop_invalid_arguments: Unknown local JSON client."
}

function Get-DesktopBridgeArguments([string]$Name) {
    return @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", (Join-Path $Root "mcp-bridge.ps1"),
        "-InstallRoot", $Root, "-Client", $Name)
}

# JSONC comments and trailing commas are valid in workspace settings. Keep source
# positions so removing a FinDashboard entry leaves the rest of the file intact.
function Read-DesktopJsonc([string]$Path) {
    $content = [IO.File]::ReadAllText($Path)
    $pattern = '(?<comment>//[^\r\n]*|/\*[\s\S]*?\*/)|"(?:\\.|[^"\\])*"|[^\s{}\[\],:/"]+|[^\s]'
    $matches = [regex]::Matches($content, $pattern)
    $tokens = @($matches | Where-Object { !$_.Groups["comment"].Success })
    $strict = for ($index = 0; $index -lt $tokens.Count; $index++) {
        if ($tokens[$index].Value -ceq "," -and $tokens[$index + 1].Value -cin @("}", "]")) { continue }
        $tokens[$index].Value
    }
    $config = ($strict -join " ") | ConvertFrom-Json -ErrorAction Stop
    if ($config -isnot [PSCustomObject]) { throw "Expected a JSON object." }
    return @{content = $content; tokens = $tokens; config = $config; comments = $matches.Count - $tokens.Count}
}

function Get-DesktopJsoncProperty($Document, [string]$Name, [int]$ObjectStart = 0) {
    $tokens = $Document.tokens
    if ($tokens[$ObjectStart].Value -cne "{") { return }
    $found = $null
    $previousComma = $null
    for ($index = $ObjectStart + 1; $tokens[$index].Value -cne "}"; $index = $end + 2) {
        $start = $index + 2
        $end = $start
        if ($tokens[$start].Value -cin @("{", "[")) {
            $depth = 1
            while ($depth -gt 0) {
                $end++
                switch -CaseSensitive ($tokens[$end].Value) {
                    { $_ -cin @("{", "[") } { $depth++ }
                    { $_ -cin @("}", "]") } { $depth-- }
                }
            }
        }
        $nextComma = if ($tokens[$end + 1].Value -ceq ",") { $tokens[$end + 1] }
        if ($tokens[$index].Value -notmatch '^"' -or $tokens[$index + 1].Value -cne ":") {
            throw "Unsupported JSONC property syntax."
        }
        if (($tokens[$index].Value | ConvertFrom-Json) -ceq $Name) {
            if ($found) { throw "Duplicate JSONC property." }
            $found = @{name = $tokens[$index]; start = $start; end = $end; previous = $previousComma; next = $nextComma}
        }
        if (!$nextComma) { break }
        $previousComma = $nextComma
    }
    return $found
}

function Remove-DesktopJsoncProperty($Document, $Property) {
    $last = $Document.tokens[$Property.end]
    $start = $Property.name.Index
    $content = $Document.content.Remove($start, $last.Index + $last.Length - $start)
    # Remove the comma separately to preserve comments between properties.
    if ($Property.next) {
        return $content.Remove($start + $Property.next.Index - $last.Index - $last.Length, 1)
    }
    if ($Property.previous) { return $content.Remove($Property.previous.Index, 1) }
    return $content
}

function Test-DesktopJsonHarnessServer($Server, [string]$Name) {
    $arguments = @(Get-DesktopBridgeArguments $Name)
    return ($Server.command -ieq "powershell.exe" -and $Server.args -is [array] -and
        ($Server.args -join [char]0) -ceq ($arguments -join [char]0))
}

function Remove-DesktopJsonHarnessEntry([string]$Path, [string]$Name) {
    try {
        Assert-DesktopPath $Path
        if (!(Test-Path -LiteralPath $Path -PathType Leaf)) { return }
        $document = Read-DesktopJsonc $Path
        if (!(Test-DesktopJsonHarnessServer $document.config.mcpServers.$DesktopProject $Name)) { return }
        $map = Get-DesktopJsoncProperty $document "mcpServers"
        $entry = Get-DesktopJsoncProperty $document $DesktopProject $map.start
    } catch {
        Write-Warning "Could not verify the $Name settings. Remove the FinDashboard entry from the client if it remains."
        return
    }
    if ($entry) { Write-File $Path (Remove-DesktopJsoncProperty $document $entry) }
}

function Update-DesktopJsonHarness([string]$Name, [switch]$Remove, [switch]$Check) {
    $path = Get-DesktopJsonHarnessFile $Name
    if ($Remove) {
        $paths = @($path)
        if ($Name -ceq "claude") { $paths += Join-Path $HOME ".claude.json" }
        if ($Name -ceq "gemini") { $paths += Join-Path $HOME ".gemini/settings.json" }
        foreach ($file in ($paths | Select-Object -Unique)) { Remove-DesktopJsonHarnessEntry $file $Name }
        return
    }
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
        if (!(Test-DesktopJsonHarnessServer $property.Value $Name)) {
            throw "desktop_client_conflict: An unrelated server already uses this Desktop instance's name."
        }
    }
    if ($Check) { return [bool]$property }
    if ($Name -ceq "antigravity") {
        if (!(Get-DesktopHarnessCandidates $Name | Where-Object surface -CEQ "desktop" | Select-Object -First 1)) {
            throw "desktop_client_missing: Install Antigravity Desktop and retry."
        }
        Remember-DesktopClientWorkspace $Name (Get-DesktopClientWorkspace $Name)
    } elseif (!(Find-DesktopHarnessProgram $Name)) {
        throw "desktop_client_missing: Install the selected CLI and retry."
    }
    if ($property) { return }
    if (!$config.mcpServers) { $config | Add-Member -NotePropertyName mcpServers -NotePropertyValue ([PSCustomObject]@{}) -Force }
    $entry = @{command = "powershell.exe"; args = $arguments}
    if ($Name -ceq "claude") { $entry.type = "stdio" }
    $config.mcpServers | Add-Member -NotePropertyName $DesktopProject -NotePropertyValue $entry
    Write-File $path ($config | ConvertTo-Json -Depth 100)
}
