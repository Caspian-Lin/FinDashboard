function Test-Credential([string]$Token) {
    try {
        $init = @{
            jsonrpc = "2.0"; id = 1; method = "initialize"
            params = @{protocolVersion = "2025-06-18"; capabilities = @{}; clientInfo = @{name = "finboard-setup"; version = "1"}}
        } | ConvertTo-Json -Depth 6 -Compress
        Add-Type -AssemblyName System.Net.Http
        $handler = New-Object System.Net.Http.HttpClientHandler
        $handler.AllowAutoRedirect = $false
        $handler.UseProxy = $false
        $http = New-Object System.Net.Http.HttpClient($handler)
        $http.Timeout = [TimeSpan]::FromSeconds(10)
        $http.DefaultRequestHeaders.Add("Authorization", "Bearer $Token")
        $http.DefaultRequestHeaders.Add("Accept", "application/json, text/event-stream")
        $content = New-Object System.Net.Http.StringContent($init, [Text.Encoding]::UTF8, "application/json")
        try {
            $response = $http.PostAsync("$Endpoint/mcp", $content).GetAwaiter().GetResult()
            try {
                if (!$response.IsSuccessStatusCode) { return $false }
                $reply = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult() | ConvertFrom-Json
                return ($reply.result.serverInfo.name -eq "finboard")
            } finally { $response.Dispose() }
        } finally {
            $content.Dispose()
            $http.Dispose()
        }
    } catch { return $false }
}

function Get-Plaintext([string]$Sealed) {
    Add-Type -AssemblyName System.Security
    $bytes = [Security.Cryptography.ProtectedData]::Unprotect(
        [Convert]::FromBase64String($Sealed), $null, [Security.Cryptography.DataProtectionScope]::CurrentUser)
    return $Utf8.GetString($bytes)
}

function Protect-ClientToken([string]$Token) {
    Add-Type -AssemblyName System.Security
    return [Convert]::ToBase64String([Security.Cryptography.ProtectedData]::Protect(
        $Utf8.GetBytes($Token), $null, [Security.Cryptography.DataProtectionScope]::CurrentUser))
}

function Install-Skill([string]$Skills) {
    [void][IO.Directory]::CreateDirectory($Skills)
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot "finboard-research") -Destination $Skills -Force -Recurse
}

function Install-Codex {
    $market = Join-Path $Root "codex-marketplace"
    $plugin = Join-Path $market "plugins/finboard-research"
    $marketplaceName = if ($DesktopAction) { $DesktopProject } else { "finboard-local" }
    $serverName = if ($DesktopAction) { $DesktopProject } else { "finboard" }
    $label = switch -CaseSensitive ($marketplaceName) {
        "finboard-research-native" { "FinDashboard Research Desktop" }
        "finboard-research-native-preview" { "FinDashboard Research Desktop (Preview)" }
        "finboard-research-desktop" { "FinDashboard Research Desktop (Docker)" }
        "finboard-research-desktop-preview" { "FinDashboard Research Desktop (Docker Preview)" }
        "finboard-local" { "FinDashboard Research (ZIP)" }
        default { "FinDashboard Research Desktop" }
    }
    if ($DesktopAction) {
        Assert-DesktopPath (Join-Path $plugin ".codex-plugin/plugin.json")
        Assert-DesktopPath (Join-Path $plugin ".mcp.json")
        Assert-DesktopPath (Join-Path $plugin "skills/finboard-research")
        Assert-DesktopPath (Join-Path $market ".agents/plugins/marketplace.json")
        [void](Get-DesktopCodexMarketplace)
    }
    $entry = @{
        name = "finboard-research"
        source = @{source = "local"; path = "./plugins/finboard-research"}
        policy = @{installation = "AVAILABLE"; authentication = "ON_INSTALL"}
        category = "Productivity"
    }
    Write-File (Join-Path $market ".agents/plugins/marketplace.json") (@{
        name = $marketplaceName; interface = @{displayName = $label}; plugins = @($entry)
    } | ConvertTo-Json -Depth 8)
    Write-File (Join-Path $plugin ".codex-plugin/plugin.json") (@{
        name = "finboard-research"; version = "1.0.0"; description = $label
        interface = @{displayName = $label}
        skills = "./skills/"; mcpServers = "./.mcp.json"
    } | ConvertTo-Json)
    Write-File (Join-Path $plugin ".mcp.json") (@{mcpServers = @{$serverName = @{
        command = "powershell.exe"; args = $BridgeArgs; startup_timeout_sec = 25; tool_timeout_sec = 360
    }}} | ConvertTo-Json -Depth 6)
    Install-Skill (Join-Path $plugin "skills")
    if ($DesktopAction) {
        [void](Invoke-DesktopCodex "plugin" "marketplace" "add" $market)
        [void](Invoke-DesktopCodex "plugin" "add" "finboard-research@$marketplaceName")
        return
    }
    & codex plugin marketplace add $market
    if ($LASTEXITCODE -ne 0) { throw "Update Codex CLI and retry finboard setup." }
    & codex plugin add "finboard-research@finboard-local"
    if ($LASTEXITCODE -ne 0) { throw "Codex plugin install failed. Check codex plugin marketplace list." }
}

function Read-DesktopOpenCodeConfiguration([string]$Path) {
    try {
        $document = Read-DesktopJsonc $Path
        $mcp = Get-DesktopJsoncProperty $document "mcp"
        $configuration = @{document = $document; mcp = $mcp; owner = $document.content -cmatch
            ('\A// FinDashboard Desktop ' + [regex]::Escape($DesktopProject) + '\r?\n')}
        if ($document.config.mcp -isnot [PSCustomObject]) { return $configuration }
        $direct = Get-DesktopJsoncProperty $document $DesktopProject $mcp.start
        $nested = Get-DesktopJsoncProperty $document "servers" $mcp.start
        $underServers = if ($nested) { Get-DesktopJsoncProperty $document $DesktopProject $nested.start }
        if ($direct -and $underServers) { throw "Ambiguous OpenCode server configuration." }
        $configuration.generation = if ($underServers -or (!$direct -and $nested)) { "2" } else { "1" }
        $configuration.map = if ($configuration.generation -ceq "2") { $nested } else { $mcp }
        $configuration.entry = if ($underServers) { $underServers } else { $direct }
        $servers = if ($underServers -or $configuration.generation -ceq "2") { $document.config.mcp.servers }
            else { $document.config.mcp }
        $server = $servers.PSObject.Properties[$DesktopProject].Value
        $command = @("powershell.exe") + @(Get-DesktopBridgeArguments "opencode")
        $configuration.owned = $server.type -ceq "local" -and $server.command -is [array] -and
            ($server.command -join [char]0) -ceq ($command -join [char]0)
        $configuration.onlyServer = @($servers.PSObject.Properties).Count -eq 1 -and
            ($configuration.generation -ceq "1" -or @($document.config.mcp.PSObject.Properties).Count -eq 1)
        return $configuration
    } catch { throw "desktop_opencode_config: The OpenCode workspace configuration could not be read safely." }
}

function Test-DesktopManagedOpenCode([string]$Path) {
    if (!(Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
    $configuration = Read-DesktopOpenCodeConfiguration $Path
    return [bool]($configuration.owned -and $configuration.document.config.mcp -and
        $(if ($configuration.generation -ceq "2") { $configuration.document.config.mcp.servers.$DesktopProject.enabled -ne $false }
            else { $configuration.document.config.mcp.$DesktopProject.enabled -ne $false }))
}

function Remove-DesktopOpenCodeConfiguration([string]$Path) {
    Assert-DesktopPath $Path
    if (!(Test-Path -LiteralPath $Path -PathType Leaf)) { return }
    try { $configuration = Read-DesktopOpenCodeConfiguration $Path }
    catch {
        if ([IO.File]::ReadAllText($Path) -cmatch ('\A// FinDashboard Desktop ' + [regex]::Escape($DesktopProject) + '\r?\n')) { throw }
        return
    }
    if (!$configuration.owned) { return }
    $document = $configuration.document
    if ($configuration.owner -and $configuration.onlyServer -and $document.comments -eq 1 -and
        @($document.config.PSObject.Properties).Count -eq 1) {
        [IO.File]::Delete($Path)
    } else {
        Write-File $Path (Remove-DesktopJsoncProperty $document $configuration.entry)
    }
}

function Install-OpenCode {
    if ($DesktopAction) {
        $generation = Get-DesktopOpenCodeGeneration
        $workspace = Get-DesktopClientWorkspace "opencode"
        $name = "$DesktopProject"
        $entry = @{type = "local"; command = @("powershell.exe") + @(Get-DesktopBridgeArguments "opencode")}
        $mcp = if ($generation -ceq "2") { @{servers = @{$name = $entry}} }
            else { @{$name = $entry} }
        $path = Join-Path $workspace "opencode.jsonc"
        $owner = "// FinDashboard Desktop $DesktopProject"
        Assert-DesktopPath (Join-Path $workspace ".opencode/skills")
        Assert-DesktopPath $path
        Remember-DesktopClientWorkspace "opencode" $workspace
        if (!(Test-Path -LiteralPath $path -PathType Leaf)) {
            Write-File $path ($owner + [Environment]::NewLine + (@{mcp = $mcp} | ConvertTo-Json -Depth 8))
        } else {
            $configuration = Read-DesktopOpenCodeConfiguration $path
            if (!$configuration.owned -and (!$configuration.owner -or !$configuration.map -or $configuration.entry)) {
                throw "desktop_opencode_config: Desktop will only update its own OpenCode workspace configuration."
            }
            $document = $configuration.document
            if ($configuration.generation -cne $generation) {
                if (!$configuration.onlyServer) {
                    throw "desktop_opencode_config: Move the existing MCP settings to the schema used by the new OpenCode version first."
                }
                $first = $document.tokens[$configuration.mcp.start]
                $last = $document.tokens[$configuration.mcp.end]
                $value = $mcp | ConvertTo-Json -Depth 8 -Compress
                $content = $document.content.Remove($first.Index, $last.Index + $last.Length - $first.Index).Insert($first.Index, $value)
                Write-File $path $content
            } elseif (!$configuration.entry) {
                $brace = $document.tokens[$configuration.map.start]
                if ($brace.Value -cne "{") { throw "desktop_opencode_config: The OpenCode server map is invalid." }
                $property = '"' + $DesktopProject + '": ' + ($entry | ConvertTo-Json -Depth 8 -Compress)
                if ($document.tokens[$configuration.map.start + 1].Value -cne "}") { $property += "," }
                Write-File $path ($document.content.Insert($brace.Index + 1, [Environment]::NewLine + "    $property" + [Environment]::NewLine))
            }
        }
        Install-Skill (Join-Path $workspace ".opencode/skills")
        return
    }
    $arguments = @("mcp", "add", "finboard-research", "--global", "--", "powershell.exe") + $BridgeArgs
    $shim = Get-Command opencode.cmd -ErrorAction SilentlyContinue
    if ($shim) { & $shim.Source @arguments } else { & opencode @arguments }
    if ($LASTEXITCODE -ne 0) { throw "Update OpenCode and retry finboard setup." }
    $config = if ($env:XDG_CONFIG_HOME) { $env:XDG_CONFIG_HOME } else { Join-Path (Resolve-Path "~").Path ".config" }
    Install-Skill (Join-Path $config "opencode/skills")
}

function Get-DshProfileRoot {
    $dsh = Join-Path (Resolve-Path "~").Path ".dsh"
    $configured = $env:DSH_HOME
    if (!$configured -and $DesktopAction) { $configured = [Environment]::GetEnvironmentVariable("DSH_HOME", "User") }
    if ($configured) { $dsh = [Environment]::ExpandEnvironmentVariables($configured) }
    return (Join-Path $dsh "profiles")
}

function Get-DshProfilePatch([string]$Profile) {
    if ($Profile -notmatch "^[a-zA-Z0-9_-]{1,64}$") { throw "Invalid DSH profile name." }
    return (Join-Path (Get-DshProfileRoot) "$Profile/cordis.patch.yml")
}

function Get-DesktopDshMarker {
    $name = [regex]::Escape($DesktopProject)
    return "(?ms)^# BEGIN FINDASHBOARD $name\r?\n.*?^# END FINDASHBOARD $name\r?\n?"
}

function Test-DesktopDshBridge([string]$Path) {
    Assert-DesktopPath $Path
    if (!(Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
    $match = [regex]::Match([IO.File]::ReadAllText($Path), (Get-DesktopDshMarker))
    $argsJson = ConvertTo-Json -Compress -InputObject @(Get-DesktopBridgeArguments "dsh")
    return ($match.Success -and $match.Value -cmatch '(?m)^        transport: stdio\r?$' -and
        $match.Value.Contains("args: $argsJson"))
}

function Remove-DesktopDshRawPatch([string]$Profile) {
    if (!$Profile) { return }
    $path = Get-DshProfilePatch $Profile
    Assert-DesktopPath $path
    if (Test-Path -LiteralPath $path) {
        $old = [IO.File]::ReadAllText($path)
        $next = [regex]::Replace($old, (Get-DesktopDshMarker), "")
        if ($next -cne $old) { Write-File $path $next }
    }
}

function Get-DesktopDshBundleState {
    $profile = Split-Path -Parent (Get-DshProfilePatch "desktop")
    $manifest = Join-Path $profile "package.json"
    $bundle = Join-Path $Root "dsh-bundle"
    $state = @{path = $bundle; manifest = $manifest; linked = $false; enabled = $false; conflict = $false}
    Assert-DesktopPath $manifest
    Assert-DesktopPath $bundle
    if (!(Test-Path -LiteralPath $manifest -PathType Leaf)) { return $state }
    $config = Read-DesktopJson $manifest "desktop_client_setup: The DSH Desktop profile could not be read."
    $state.config = $config
    $reference = $config.dependencies.$DesktopProject
    if (!$reference) { return $state }
    if ($reference -cmatch '^link:(.+)$') {
        $target = $Matches[1]
        if (![IO.Path]::IsPathRooted($target)) { $target = Join-Path $profile $target }
        $state.linked = [IO.Path]::GetFullPath($target) -ieq $bundle
    }
    $state.conflict = !$state.linked
    $state.enabled = $state.linked -and $DesktopProject -cin @($config.dsh.profile.bundles) -and
        (Test-Path -LiteralPath (Join-Path $bundle "cordis.patch.yml") -PathType Leaf)
    return $state
}

function Find-DesktopDshPlugin {
    if ($DesktopSelectedInstallation.name -ceq "dsh" -and
        $DesktopSelectedInstallation.surface -ceq "desktop") { $DesktopSelectedInstallation }
    else {
        Get-DesktopHarnessInventory | Where-Object { $_.name -ceq "dsh" -and $_.surface -ceq "desktop" -and $_.program } |
            Select-Object -First 1
    }
}

function Invoke-DesktopDshPlugin([string[]]$Arguments, $Candidate = (Find-DesktopDshPlugin)) {
    if (!$Candidate) {
        throw "desktop_dsh_command_missing: DSH Desktop's bundled command was not found. Update DSH Desktop and retry."
    }
    $previousOffline = $env:npm_config_offline
    try {
        $env:npm_config_offline = "true"
        $result = Invoke-DesktopHarnessProgram $Candidate.program (@("plugin", "--profile", "desktop") + $Arguments) 80
    } finally { $env:npm_config_offline = $previousOffline }
    if ($result.exitCode -ne 0) {
        throw "desktop_dsh_plugin: Fully quit DeepSeek Harness Desktop and retry the Desktop plugin operation."
    }
}

function Install-DesktopDshBundle([string]$Block) {
    $state = Get-DesktopDshBundleState
    if ($state.conflict) {
        throw "desktop_dsh_bundle_conflict: Another DSH Desktop bundle uses the same name."
    }
    $manifest = Join-Path $state.path "package.json"
    $patch = Join-Path $state.path "cordis.patch.yml"
    Assert-DesktopPath $manifest
    Assert-DesktopPath $patch
    Write-File $manifest (@{
        name = $DesktopProject; version = "1.0.0"; description = "FinDashboard Research"
        dsh = @{bundle = @{patch = "./cordis.patch.yml"}}
    } | ConvertTo-Json -Depth 5)
    Write-File $patch ($Block + [Environment]::NewLine)
    if (!$state.enabled) {
        Invoke-DesktopDshPlugin @("add", "link:$($state.path)")
        if (!(Get-DesktopDshBundleState).enabled) {
            throw "desktop_dsh_plugin: DSH Desktop did not enable the FinDashboard bundle."
        }
    }
    Remove-DesktopDshRawPatch "desktop"
}

function Remove-DesktopDshPatch([string]$Profile) {
    if ($Profile -ceq "desktop") {
        $state = Get-DesktopDshBundleState
        if ($state.linked) {
            $candidate = Find-DesktopDshPlugin
            if ($candidate) {
                Invoke-DesktopDshPlugin @("remove", $DesktopProject) $candidate
                if ((Get-DesktopDshBundleState).linked) {
                    throw "desktop_dsh_plugin: DSH Desktop still lists the FinDashboard bundle."
                }
            } else {
                # DSH itself may already be uninstalled. The exact local link proves ownership.
                $state.config.dependencies.PSObject.Properties.Remove($DesktopProject)
                if ($state.config.dsh.profile.bundles -is [array]) {
                    $state.config.dsh.profile.bundles = @($state.config.dsh.profile.bundles | Where-Object { $_ -cne $DesktopProject })
                }
                Write-File $state.manifest ($state.config | ConvertTo-Json -Depth 100)
            }
        }
    }
    Remove-DesktopDshRawPatch $Profile
}

function Remove-DesktopDshConfiguration {
    $profiles = Get-DshProfileRoot
    Assert-DesktopPath $profiles
    if (!(Test-Path -LiteralPath $profiles -PathType Container)) { return }
    foreach ($profile in (Get-ChildItem -LiteralPath $profiles -Directory)) {
        if ($profile.Name -cmatch '^[a-zA-Z0-9_-]{1,64}$' -and
            !($profile.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            Remove-DesktopDshPatch $profile.Name
        }
    }
}

function Install-Dsh {
    $profile = if ($Options["--profile"]) { $Options["--profile"] } else { "desktop" }
    $path = Get-DshProfilePatch $profile
    $profileRoot = Split-Path -Parent $path
    if (!(Test-Path -LiteralPath $profileRoot)) { throw "Open DSH once to create profile '$profile', then run setup again." }
    if ($DesktopAction) { Assert-DesktopPath $path }
    $existing = if (Test-Path -LiteralPath $path) { [IO.File]::ReadAllText($path) } else { "" }
    $marker = if ($DesktopAction) { Get-DesktopDshMarker }
        else { '(?ms)^# BEGIN FINDASHBOARD\r?\n.*?^# END FINDASHBOARD\r?\n?' }
    $existing = [regex]::Replace($existing, $marker, "")
    $withoutComments = [regex]::Replace($existing, '(?m)^[ \t]*#.*$', "").Trim()
    if ($withoutComments -eq "[]") {
        $existing = [regex]::Replace($existing, '(?m)^[ \t]*\[\][ \t]*\r?$', "")
        $withoutComments = ""
    }
    if ($withoutComments -ne "" -and $existing -notmatch '(?m)^-\s') {
        throw "DSH patch must be a YAML list. See research edition documentation."
    }
    $transport = if ($DesktopAction) {
        $cliArgs = ConvertTo-Json -Compress -InputObject @(Get-DesktopBridgeArguments "dsh")
        @"
        transport: stdio
        command: powershell.exe
        args: $cliArgs
"@
    } else {
        $cliArgs = ConvertTo-Json -Compress -InputObject @($BridgeArgs + "-PrintToken")
        $auth = ('(function(){return "Bearer "+process.getBuiltinModule("node:child_process").execFileSync("powershell.exe",' + $cliArgs + ',{encoding:"utf8",windowsHide:true}).trim()})()').Replace("'", "''")
        @"
        transport: streamable-http
        url: $Endpoint/mcp
        headers:
          Authorization: !!js '$auth'
"@
    }
    $skillEntry = ""
    if (!$DesktopAction) {
        if ($existing -match '(?m)^- id: skill-filesystem\s*$') {
            $existing = [regex]::Replace($existing, '(?m)(^- id: skill-filesystem\s*\r?\n[ \t]+disabled:)\s*true\b', '$1 false')
        } else {
            $skillEntry = @"
- id: skill-filesystem
  disabled: false
"@
        }
    }
    $ownership = if ($DesktopAction) { " $DesktopProject" } else { "" }
    $serverName = if ($DesktopAction) { $DesktopProject } else { "finboard-research" }
    if ($serverName -ceq "finboard-research-desktop-preview") { $serverName = "finboard-research-preview" }
    $block = @"
# BEGIN FINDASHBOARD$ownership
- insert:
    - id: $serverName-mcp
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: $serverName
$transport
        maxInstructionBytes: 262144
        toolCallTimeoutMs: 360000
        failOnStartupError: false
$skillEntry
# END FINDASHBOARD$ownership
"@
    $workspace = if ($DesktopAction) { Get-DesktopClientWorkspace "dsh" } else { Join-Path $Root "workspace" }
    if ($DesktopAction) {
        Assert-DesktopPath (Join-Path $workspace ".agents/skills")
        Remember-DesktopClientWorkspace "dsh" $workspace
    }
    if ($DesktopAction -and $profile -ceq "desktop") { Install-DesktopDshBundle $block }
    else { Write-File $path ($existing.TrimEnd() + [Environment]::NewLine + $block + [Environment]::NewLine) }
    Install-Skill (Join-Path $workspace ".agents/skills")
    Write-Host "For DSH skills, open this project folder: $workspace"
}

function Invoke-ClientChange([scriptblock]$Action) {
    $lockPath = Join-Path $Root "$Client.lock"
    try {
        $lock = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    } catch [IO.IOException] {
        throw "Another $Client credential operation is in progress. Retry after it completes."
    }
    try { & $Action } finally { $lock.Dispose() }
}

function Complete-ClientRotation([string]$Path, $Credential) {
    if ($Credential.pending_revoke_id) {
        [void](Invoke-Operator "client-revoke" (@{client_id = $Credential.pending_revoke_id} | ConvertTo-Json -Compress))
        $Credential.PSObject.Properties.Remove("pending_revoke_id")
        Write-File $Path ($Credential | ConvertTo-Json -Compress)
    }
    if ($Credential.pending_remove_profile) {
        Remove-DesktopDshPatch $Credential.pending_remove_profile
        $Credential.PSObject.Properties.Remove("pending_remove_profile")
        Write-File $Path ($Credential | ConvertTo-Json -Compress)
    }
}

function Configure-Client {
    Invoke-ClientChange { Set-ClientCredential }
}

function Register-ClientCredential([string]$ClientName, [string]$Preset) {
    $id = "MC-" + (To-Hex (New-RandomBytes 6))
    $secret = [Convert]::ToBase64String((New-RandomBytes 32)).TrimEnd("=").Replace("+", "-").Replace("/", "_")
    $token = "fbmc_${id}_$secret"
    $hash = [Security.Cryptography.SHA256]::Create()
    try { $digest = To-Hex ($hash.ComputeHash($Utf8.GetBytes($token))) }
    finally { $hash.Dispose() }
    $registration = @{
        client_id = $id; token_hash = $digest; token_prefix = $secret.Substring(0, 16)
        client = $ClientName; preset = $Preset
    } | ConvertTo-Json -Compress
    [void](Invoke-Operator "client-register" $registration)
    return @{client_id = $id; token = $token}
}

function Set-ClientCredential {
    $path = Join-Path $Root "$Client.json"
    $old = if (Test-Path -LiteralPath $path) { Get-Content -LiteralPath $path -Raw | ConvertFrom-Json } else { $null }
    $preset = if ($Options["--preset"]) { $Options["--preset"] } elseif ($old) { $old.preset } else { "readonly" }
    if ($preset -notin @("readonly", "topic-writer")) { throw "Invalid credential preset." }
    Complete-ClientRotation $path $old
    # Finish client registration before changing the credential read by existing bridges.
    switch ($Client) {
        "codex" { Install-Codex }
        "dsh" { Install-Dsh }
        "opencode" { Install-OpenCode }
        "claude" { Update-DesktopJsonHarness "claude" }
        "gemini" { Update-DesktopJsonHarness "gemini" }
        "antigravity" { Update-DesktopJsonHarness "antigravity" }
    }
    $valid = $false
    if ($old -and $old.preset -eq $preset) {
        try { $valid = Test-Credential (Get-Plaintext $old.sealed) } catch { $valid = $false }
    }
    $profile = if ($DesktopAction -and $Client -ceq "dsh") { $Options["--profile"] }
    $oldProfile = if ($old) { $old.profile }
    $installation = if ($DesktopAction -and $DesktopSelectedInstallation) { $DesktopSelectedInstallation.path }
        elseif ($old) { $old.installation }
    $movedProfile = $profile -and $oldProfile -and $profile -ine $oldProfile
    if (!$valid) {
        $registered = Register-ClientCredential $Client $preset
        $id = $registered.client_id
        $token = $registered.token
        try {
            if (!(Test-Credential $token)) { throw "MCP initialization failed. Check finboard status and rerun setup." }
            $sealed = Protect-ClientToken $token
            $credential = [PSCustomObject]@{client_id = $id; preset = $preset; sealed = $sealed}
            if ($installation) { $credential | Add-Member -NotePropertyName installation -NotePropertyValue $installation }
            if ($profile) { $credential | Add-Member -NotePropertyName profile -NotePropertyValue $profile }
            if ($old) {
                $credential | Add-Member -NotePropertyName pending_revoke_id -NotePropertyValue $old.client_id
            }
            if ($movedProfile) {
                $credential | Add-Member -NotePropertyName pending_remove_profile -NotePropertyValue $oldProfile
            }
            Write-File $path ($credential | ConvertTo-Json -Compress)
        } catch {
            $failure = $_
            try {
                [void](Invoke-Operator "client-revoke" (@{client_id = $id} | ConvertTo-Json -Compress))
            } catch {
                Write-Warning "Could not revoke the unused new credential. Its token was not installed."
            }
            throw $failure
        }
        Complete-ClientRotation $path $credential
    } elseif (($profile -and $profile -ine $oldProfile) -or ($installation -and $installation -ine $old.installation)) {
        if ($movedProfile) {
            $old | Add-Member -NotePropertyName pending_remove_profile -NotePropertyValue $oldProfile
        }
        if ($profile) { $old | Add-Member -NotePropertyName profile -NotePropertyValue $profile -Force }
        if ($installation) { $old | Add-Member -NotePropertyName installation -NotePropertyValue $installation -Force }
        Write-File $path ($old | ConvertTo-Json -Compress)
        Complete-ClientRotation $path $old
    }
    if ($DesktopNative -and $Client -ceq "codex") { Remove-DesktopLegacyCodex }
    Write-Host "FinDashboard is ready at $Endpoint. Reopen $Client to use the connection."
}

function Revoke-Client {
    Invoke-ClientChange {
        $path = Join-Path $Root "$Client.json"
        if (Test-Path -LiteralPath $path) {
            $credential = Get-Content -LiteralPath $path -Raw | ConvertFrom-Json
            Complete-ClientRotation $path $credential
            [void](Invoke-Operator "client-revoke" (@{client_id = $credential.client_id} | ConvertTo-Json -Compress))
            [IO.File]::Delete($path)
        }
    }
}
