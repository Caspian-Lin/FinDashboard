$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "../docker/research/desktop-host.ps1")
. (Join-Path $PSScriptRoot "../docker/research/installer-clients.ps1")
$decryptClientCredential = (Get-Item Function:Get-Plaintext).ScriptBlock

$fixtureProject = "finboard-research-desktop-test-" + [Guid]::NewGuid().ToString("N").Substring(0, 12)
$fixtureRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot "../.tmp/$fixtureProject"))
$previousDshHome = $env:DSH_HOME
$env:DSH_HOME = Join-Path $fixtureRoot "dsh"
$DesktopAction = $true
$DesktopResourceRoot = Join-Path $fixtureRoot "package files"
$instanceRoot = Join-Path $fixtureRoot $fixtureProject
$env:FINBOARD_DESKTOP_TEST_ROOT = $instanceRoot
$env:FINBOARD_DESKTOP_TEST_PROJECT = $fixtureProject
$Compose = Join-Path $DesktopResourceRoot "compose.yaml"
$Utf8 = New-Object Text.UTF8Encoding($false)
$archivePath = Join-Path $DesktopResourceRoot "images.tar"
$stateFile = Join-Path $instanceRoot "state.json"
$credentialFile = Join-Path $instanceRoot "codex.json"
$secondProject = "$fixtureProject-other"
$fixture = @{
    docker = $true; port = 0; running = $false; portBusy = $false; failVolume = $false
    loads = 0; downs = 0; composeArgs = @(); operator = @()
    sourceToken = $null; sourceCode = "credentials_missing"; failRestart = $false; sourceRestarts = 0
    clientRecords = @{}
    container = @{}; network = @{}; volume = @{}; images = @{}; sharedTag = $null
    marketplace = $true; installedPlugin = $true
}

function Require($Condition, [string]$Message) {
    if (!$Condition) { throw $Message }
}

function Require-Failure([scriptblock]$Operation, [string]$Code) {
    try { & $Operation }
    catch {
        if (!$_.Exception.Message.StartsWith($Code + ":")) { throw }
        return
    }
    throw "Expected $Code."
}

function Write-File([string]$Path, [string]$Value) {
    if ($fixture.failWritePath -and $Path -ceq $fixture.failWritePath) {
        throw "fixture_profile_write_failed: simulated DSH file write failure"
    }
    [void][IO.Directory]::CreateDirectory((Split-Path -Parent $Path))
    [IO.File]::WriteAllText($Path, $Value, $Utf8)
}

function Find-DesktopDocker { return "fixture-docker.exe" }

function Initialize-State {
    if (!(Test-Path -LiteralPath $env:FINBOARD_DB_SECRET_FILE)) {
        Write-File $env:FINBOARD_DB_SECRET_FILE "isolated-fixture"
    }
}

function Configure-Client {
    Write-File $DesktopCredentialPath (@{
        sealed = "fixture"; preset = $Options["--preset"]; profile = $Options["--profile"]
    } | ConvertTo-Json)
}

function Get-Plaintext([string]$Sealed) {
    if ($Sealed -ceq "fixture") { return $Sealed }
    return & $decryptClientCredential $Sealed
}
function New-RandomBytes([int]$Length) {
    $bytes = [byte[]]::new($Length)
    $random = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $random.GetBytes($bytes) } finally { $random.Dispose() }
    return ,$bytes
}
function To-Hex([byte[]]$Bytes) { return [BitConverter]::ToString($Bytes).Replace("-", "").ToLowerInvariant() }
function Test-Credential([string]$Token) {
    if ($Token -ceq "fixture") { return $true }
    $hash = [Security.Cryptography.SHA256]::Create()
    try { $digest = To-Hex ($hash.ComputeHash($Utf8.GetBytes($Token))) } finally { $hash.Dispose() }
    return [bool]($fixture.clientRecords.Values | Where-Object token_hash -ceq $digest)
}
function Invoke-Operator([string]$Command, [string]$InputText) {
    $request = $InputText | ConvertFrom-Json
    if ($Command -ceq "client-register") {
        $fixture.clientRecords[$request.client_id] = $request
        return @{registered = $true}
    }
    if ($Command -ceq "client-revoke") {
        $present = $fixture.clientRecords.ContainsKey($request.client_id)
        $fixture.clientRecords.Remove($request.client_id)
        return @{revoked = $present}
    }
    throw "Unexpected test operator."
}
function Install-Skill([string]$Skills) { [void][IO.Directory]::CreateDirectory($Skills) }
function Revoke-Client {
    Require ($DesktopDetachedOperator -or $Action -ceq "desktop-detach") "Uninstall must revoke independently of the stopped gateway."
    [IO.File]::Delete($DesktopCredentialPath)
}

function Test-NativeCodexRuntime {
    $oldEdition = $env:FINBOARD_RESEARCH_INSTALLED_EDITION
    $oldCodex = $env:CODEX_HOME
    $oldDatabase = $env:FINBOARD_DB_URL
    try {
        $DesktopNative = $true
        $DesktopProject = $fixtureProject
        $Root = $instanceRoot
        $env:CODEX_HOME = Join-Path $fixtureRoot "codex-config-fixture"
        $env:FINBOARD_DB_URL = "operator-fixture"
        Write-File (Join-Path $env:CODEX_HOME "config.toml") "# isolated config"
        function Invoke-DesktopNative([string]$Program, [string[]]$Arguments) {
            $expected = if ($env:FINBOARD_RESEARCH_INSTALLED_EDITION) { Join-Path $Root "private/service-runtime" }
                else { Join-Path $DesktopResourceRoot "runtime" }
            Require ($Program -ceq (Join-Path $expected "python/python.exe")) "Wrong interpreter for native client operations."
            if ($Arguments[2] -ceq "-c") {
                Require ($Arguments[3] -match 'import tomllib') "Codex configuration must use the bundled TOML parser."
                $output = @{name = $DesktopProject; root = (Join-Path $Root "codex-marketplace")} | ConvertTo-Json -Compress
                return Result $output
            }
            Require ($Arguments[3] -ceq (Join-Path $expected "app/native_entrypoint.py")) "The native operator must load the matching app modules."
            Require (($Arguments | Select-Object -Last 2) -join ' ' -ceq 'operator client-register') "Wrong native operator command."
            return Result '{"registered":true}'
        }
        foreach ($edition in @($null, $DesktopResourceRoot)) {
            $env:FINBOARD_RESEARCH_INSTALLED_EDITION = $edition
            Require ([bool](Get-DesktopCodexMarketplace)) "The native Codex status must find the owned marketplace."
            Require ((Invoke-DesktopNativeOperator "client-register").exitCode -eq 0) "The private operator must be usable for Codex credentials."
        }
    } finally {
        $env:FINBOARD_RESEARCH_INSTALLED_EDITION = $oldEdition
        $env:CODEX_HOME = $oldCodex
        $env:FINBOARD_DB_URL = $oldDatabase
    }
}

function Invoke-DesktopCodex {
    if ($args[1] -ceq "marketplace" -and $args[2] -ceq "list") {
        $markets = @()
        if ($fixture.marketplace) {
            $root = if ($fixture.foreignMarketplace) { $fixtureRoot } else { Join-Path $instanceRoot "codex-marketplace" }
            $markets += @{name = $fixtureProject; root = $root}
        }
        return (@{marketplaces = $markets} | ConvertTo-Json -Depth 6 -Compress)
    }
    if ($args[1] -ceq "list") {
        $plugins = @()
        if ($fixture.installedPlugin) { $plugins += @{name = "finboard-research"; marketplaceName = $fixtureProject} }
        return (@{installed = $plugins} | ConvertTo-Json -Depth 6 -Compress)
    }
    if ($args[1] -ceq "remove") { $fixture.installedPlugin = $false; return "{}" }
    if ($args[1] -ceq "marketplace" -and $args[2] -ceq "remove") { $fixture.marketplace = $false; return "{}" }
    throw "Unexpected Codex command."
}

function Test-CodexDesktopLifecycle {
    $previousLocalAppData = $env:LOCALAPPDATA
    $previousCodexHome = $env:CODEX_HOME
    $env:LOCALAPPDATA = Join-Path $fixtureRoot "local-app-data"
    $env:CODEX_HOME = Join-Path $fixtureRoot "codex-home"
    try {
        $DesktopNative = $true
        $DesktopProject = "finboard-research-native-preview"
        $Client = "codex"
        $Options = @{"--preset" = "topic-writer"}
        $Endpoint = "http://127.0.0.1:18198"
        $Root = Join-Path $env:LOCALAPPDATA "FinDashboard/ResearchDesktopPreview/state"
        $legacyProject = "finboard-research-desktop-preview"
        $legacyRoot = Join-Path $env:LOCALAPPDATA "FinDashboard/DesktopPreview"
        $currentMarket = Join-Path $Root "codex-marketplace"
        $legacyMarket = Join-Path $legacyRoot "codex-marketplace"
        $zipMarket = Join-Path $fixtureRoot "zip-install/state/codex-marketplace"
        $BridgeArgs = @("-NoProfile", "-File", (Join-Path $Root "mcp-bridge.ps1"), "-InstallRoot", $Root, "-Client", "codex")
        $markets = @{
            $legacyProject = @{name = $legacyProject; root = '\\?\' + $legacyMarket}
            $DesktopProject = @{name = $DesktopProject; root = '\\?\' + $currentMarket}
            "finboard-local" = @{name = "finboard-local"; root = $zipMarket}
        }
        $installed = @{
            $legacyProject = $true; $DesktopProject = $true; "finboard-local" = $true
        }
        $operations = [System.Collections.Generic.List[string]]::new()
        function Read-DesktopCodexMarketplaceRegistration { return $markets[$DesktopProject] }
        function Invoke-DesktopCodex {
            $identity = $args[2] -replace '^finboard-research@', ''
            if ($args[1] -ceq "add") { $installed[$identity] = $true; return "{}" }
            if ($args[1] -ceq "remove") {
                $operations.Add("plugin:$identity")
                $installed.Remove($identity)
                $cache = Join-Path $env:CODEX_HOME "plugins/cache/$identity/finboard-research/1.0.0/.mcp.json"
                if (Test-Path -LiteralPath $cache -PathType Leaf) { [IO.File]::Delete($cache) }
                return "{}"
            }
            if ($args[1] -ceq "marketplace" -and $args[2] -ceq "add") {
                $markets[$DesktopProject] = @{name = $DesktopProject; root = $args[3]}
                return "{}"
            }
            if ($args[1] -ceq "marketplace" -and $args[2] -ceq "remove") {
                $operations.Add("market:$($args[3])")
                $markets.Remove($args[3])
                return "{}"
            }
            throw "Unexpected Codex fixture command."
        }
        Set-ClientCredential
        Set-ClientCredential
        Require ($installed.Count -eq 3 -and $installed[$DesktopProject] -and $operations.Count -eq 0) "Reconnect must keep one native plugin and leave other installations registered."

        $manifestPath = Join-Path $currentMarket "plugins/finboard-research/.codex-plugin/plugin.json"
        $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
        Require ($manifest.interface.displayName -ceq "FinDashboard Research Desktop (Preview)") "Codex must distinguish the native preview plugin in the UI."

        # Codex cannot list a registered marketplace if its original manifest has been removed.
        [IO.File]::Delete((Join-Path $currentMarket ".agents/plugins/marketplace.json"))
        Unregister-DesktopCodex
        Require (!$installed[$DesktopProject] -and !$markets[$DesktopProject] -and
            ($operations -join ",") -ceq "plugin:$DesktopProject,market:$DesktopProject") "Detach must clean the current plugin before removing its marketplace."
        Set-ClientCredential

        # A marketplace removed before its plugin may never appear in Codex's plugin list.
        $markets.Remove($DesktopProject)
        [IO.File]::Delete((Join-Path $Root "codex.json"))
        $mcpPath = Join-Path $currentMarket "plugins/finboard-research/.mcp.json"
        $cachePath = Join-Path $env:CODEX_HOME "plugins/cache/$DesktopProject/finboard-research/1.0.0/.mcp.json"
        $cacheJson = Get-Content -LiteralPath $mcpPath -Raw
        $foreignCache = $cacheJson | ConvertFrom-Json
        $foreignCache.mcpServers.$DesktopProject.args[-3] = $legacyRoot
        Write-File $cachePath ($foreignCache | ConvertTo-Json -Depth 8)
        Unregister-DesktopCodex
        Require ($installed[$DesktopProject] -and (Test-Path -LiteralPath $cachePath)) "Detach removed an orphan cache with a foreign bridge."
        Write-File $cachePath $cacheJson
        $status = Get-DesktopHarnessStatus "codex" $false
        Require ($status.configured -and $status.repair_required) "The management console must expose an owned orphan cache for cleanup."
        Unregister-DesktopCodex
        $count = $operations.Count
        Unregister-DesktopCodex
        Require (!$installed[$DesktopProject] -and !(Test-Path -LiteralPath $cachePath) -and $operations.Count -eq $count) "Detach must remove the owned orphan cache and be safe to retry."
        Require ($installed["finboard-local"] -and $installed[$legacyProject] -and
            $markets["finboard-local"].root -ceq $zipMarket -and $markets[$legacyProject].root -ceq ('\\?\' + $legacyMarket)) "Detach touched a different connection."
    } finally {
        $env:LOCALAPPDATA = $previousLocalAppData
        $env:CODEX_HOME = $previousCodexHome
    }
}

function Result([string]$Stdout = "", [int]$ExitCode = 0, [string]$Stderr = "") {
    return [PSCustomObject]@{exitCode = $ExitCode; stdout = $Stdout; stderr = $Stderr}
}

function Add-FixtureResource([string]$Kind, [string]$Name, [string]$Project, [string]$Owner) {
    $fixture[$Kind][$Name] = @{name = $Name; project = $Project; owner = $Owner}
}

function Invoke-DesktopDocker(
    [string[]]$Arguments, [int]$Timeout = 30, [IO.Stream]$InputData = $null
) {
    if ($Arguments[0] -ceq "info") {
        if ($fixture.docker) { return Result "linux" }
        return Result "" 1 "permission denied"
    }
    if ($Arguments[0] -ceq "compose") {
        Require ($Arguments[2] -ceq $fixtureProject) "The Compose project is missing or belongs to another instance."
        $operation = $Arguments[9]
        $fixture.composeArgs += ($Arguments -join " ")
        Require ($operation -cne "pull") "Offline desktop must not call Compose pull."
        switch ($operation) {
            "up" {
                Require ("--pull" -cin $Arguments -and "never" -cin $Arguments) "Compose up must prohibit pulls."
                if ($fixture.portBusy) { return Result "" 1 "address already in use" }
                $parts = if ($Arguments[-1] -ceq "postgres") { @("postgres") } else { @("postgres", "migrate", "worker", "gateway") }
                foreach ($part in $parts) {
                    Add-FixtureResource "container" "$fixtureProject-$part-1" $fixtureProject $env:FINBOARD_DESKTOP_INSTANCE
                }
                Add-FixtureResource "network" "$($fixtureProject)_default" $fixtureProject $env:FINBOARD_DESKTOP_INSTANCE
                Add-FixtureResource "volume" "$($fixtureProject)_postgres" $fixtureProject $env:FINBOARD_DESKTOP_INSTANCE
                Add-FixtureResource "volume" "$($fixtureProject)_research" $fixtureProject $env:FINBOARD_DESKTOP_INSTANCE
                if ($Arguments[-1] -cne "postgres") { $fixture.port = [int]$env:FINBOARD_PORT; $fixture.running = $true }
                return Result
            }
            "stop" { $fixture.running = $false; return Result }
            "restart" {
                Require ($Arguments[-2] -ceq "gateway" -and $Arguments[-1] -ceq "worker") "Tushare may restart the research services only."
                $fixture.sourceRestarts += 1
                if ($fixture.failRestart) { return Result "" 1 "injected restart error" }
                return Result
            }
            "down" {
                $fixture.downs += 1
                foreach ($kind in @("container", "network")) {
                    foreach ($resource in @($fixture[$kind].Values | Where-Object { $_.project -ceq $fixtureProject })) {
                        $fixture[$kind].Remove($resource.name)
                    }
                }
                $fixture.running = $false
                return Result
            }
            "ps" {
                if (!$fixture.running) { return Result }
                $lines = @("postgres", "worker", "gateway" | ForEach-Object {
                    @{Service = $_; State = "running"; Health = "healthy"} | ConvertTo-Json -Compress
                })
                return Result ($lines -join [Environment]::NewLine)
            }
            "exec" {
                if ($Arguments[-1] -cin @("source-configure", "source-status")) {
                    $checks = @{daily = $fixture.sourceCode}
                    $exitCode = 0
                    if ($Arguments[-1] -ceq "source-configure") {
                        $reader = New-Object IO.StreamReader($InputData)
                        try { $fixture.sourceToken = $reader.ReadToEnd() } finally { $reader.Dispose() }
                        if ($fixture.sourceCode -ceq "available") { $checks.trade_cal = "available" }
                        else { $exitCode = 1 }
                    }
                    $reply = @{
                        source = "tushare"; capabilities = $checks
                        arbitrary_log = $fixture.sourceToken
                    } | ConvertTo-Json -Compress
                    return Result $reply $exitCode
                }
                Require ($Arguments[-1] -ceq "import" -and $null -ne $InputData) "Import bypassed the existing operator."
                $reader = New-Object IO.StreamReader($InputData)
                try { $fixture.operator += $reader.ReadToEnd() } finally { $reader.Dispose() }
                return Result '{"release_id":"synthetic-starter-v1"}'
            }
        }
        throw "Unexpected Compose operation."
    }
    $kind, $verb = $Arguments
    if ($kind -ceq "image") {
        switch ($verb) {
            "inspect" {
                if (!$fixture.images.ContainsKey($Arguments[-1])) { return Result "" 1 "Error: No such image: missing" }
                return Result "$($fixture.images[$Arguments[-1]]) linux amd64"
            }
            "load" {
                $fixture.loads += 1
                foreach ($image in $manifest.images) { $fixture.images[$image.tag] = $image.id }
                return Result
            }
            "rm" { $fixture.images.Remove($Arguments[-1]); return Result }
        }
    }
    if ($verb -ceq "ls") {
        $filter = $Arguments[([Array]::IndexOf($Arguments, "--filter") + 1)]
        if ($filter.StartsWith("ancestor=")) {
            if ($filter -ceq "ancestor=$($fixture.sharedTag)") { return Result "$secondProject-gateway-1" }
            return Result
        }
        $value = $filter.Split("=")[-1]
        $items = if ($filter.StartsWith("label=")) {
            $fixture[$kind].Values | Where-Object { $_.project -ceq $value }
        } else { $fixture[$kind].Values | Where-Object { $_.name.Contains($value) } }
        return Result (($items | ForEach-Object { $_.name }) -join [Environment]::NewLine)
    }
    if ($verb -ceq "inspect") {
        if ($Arguments[2] -ceq "--format") {
            if ($Arguments[3] -ceq "{{.Config.Image}}") { return Result $fixture.sharedTag }
            return Result ('[{"HostIp":"127.0.0.1","HostPort":"' + $fixture.port + '"}]')
        }
        $items = foreach ($name in $Arguments[2..($Arguments.Count - 1)]) {
            $entry = $fixture[$kind][$name]
            $labels = @{"com.docker.compose.project" = $entry.project; "io.findashboard.desktop.instance" = $entry.owner}
            @{Name = $entry.name; Labels = $labels; Config = @{Labels = $labels}}
        }
        return Result (ConvertTo-Json -InputObject @($items) -Depth 6 -Compress)
    }
    if ($kind -ceq "volume" -and $verb -ceq "rm") {
        if ($fixture.failVolume -and $Arguments[-1].EndsWith("_research")) {
            return Result "" 1 "injected interruption"
        }
        $fixture.volume.Remove($Arguments[-1])
        return Result
    }
    throw "Unexpected Docker operation: $($Arguments -join ' ')"
}

function Run-Desktop([string]$Name, [hashtable]$Arguments = @{}) {
    $Action = "desktop-$Name"
    $Options = $Arguments
    Invoke-DesktopAction
}

try {
    Test-NativeCodexRuntime
    [void][IO.Directory]::CreateDirectory($DesktopResourceRoot)
    Write-File $archivePath "test-image-archive"
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot "../docker/research/mcp-bridge.ps1") -Destination $DesktopResourceRoot
    Write-File (Join-Path $DesktopResourceRoot "starter.zip") "synthetic-bundle"
    $manifest = @{
        schema_version = 1
        archive_sha256 = (Get-FileHash -LiteralPath $archivePath).Hash.ToLowerInvariant()
        images = @(
            @{tag = "finboard-research-desktop/app:test"; id = "sha256:" + ("a" * 64); compatible_ids = @("sha256:" + ("d" * 64))},
            @{tag = "finboard-research-desktop/postgres:test"; id = "sha256:" + ("b" * 64)}
        )
    }
    Write-File (Join-Path $DesktopResourceRoot "offline-manifest.json") ($manifest | ConvertTo-Json -Depth 6)
    $originalAppData = $env:LOCALAPPDATA
    try {
        $env:LOCALAPPDATA = $fixtureRoot
        $env:FINBOARD_DESKTOP_TEST_ROOT = $null
        $env:FINBOARD_DESKTOP_TEST_PROJECT = $null
        $previewRoot = Resolve-DesktopRoot @{channel = "preview"}
        Require ($previewRoot -ceq (Join-Path $fixtureRoot "FinDashboard\DesktopPreview")) "Preview must have separate local state."
        Require ($DesktopProject -ceq "finboard-research-desktop-preview" -and $DesktopDefaultPort -eq 8376) "Preview must have a separate Compose project and port."
        $releaseRoot = Resolve-DesktopRoot $manifest
        Require ($releaseRoot -ceq (Join-Path $fixtureRoot "FinDashboard\Desktop")) "Release state must remain in its normal location."
        Require ($DesktopProject -ceq "finboard-research-desktop" -and $DesktopDefaultPort -eq 8276) "Release must use its own Compose project and port."
    } finally {
        $env:LOCALAPPDATA = $originalAppData
        $env:FINBOARD_DESKTOP_TEST_ROOT = $instanceRoot
        $env:FINBOARD_DESKTOP_TEST_PROJECT = $fixtureProject
    }
    Add-FixtureResource "volume" "$($secondProject)_research" $secondProject "foreign-owner"
    Add-FixtureResource "container" "$secondProject-gateway-1" $secondProject "foreign-owner"

    $fixture.docker = $false
    $status = Run-Desktop "status" | ConvertFrom-Json
    Require ($status.docker -ceq "unavailable" -and $status.repair) "Docker unavailability needs a fix hint."
    Require-Failure { Run-Desktop "uninstall" @{"--mode" = "purge"} } "desktop_confirmation_required"
    Require-Failure { Run-Desktop "install" } "desktop_docker_unavailable"
    $fixture.docker = $true

    Add-FixtureResource "volume" "$($fixtureProject)_research" $secondProject "foreign-owner"
    Require-Failure { Run-Desktop "install" } "desktop_resource_conflict"
    $fixture.volume.Remove("$($fixtureProject)_research")
    Write-File $archivePath "damaged"
    Require-Failure { Run-Desktop "install" } "desktop_archive_checksum"
    Require ($fixture.loads -eq 0 -and !$fixture.composeArgs) "An invalid archive reached Docker image loading."
    Write-File $archivePath "test-image-archive"

    Run-Desktop "install" @{"--port" = "18198"}
    $unconfigured = Run-Desktop "source-status" | ConvertFrom-Json
    Require ($unconfigured.capabilities.daily -ceq "credentials_missing") "An empty instance must report the missing Tushare credential."
    $fixtureSourceToken = "tushare-fixture-not-a-real-token"
    foreach ($check in @("invalid_credentials", "permission_denied", "quota_exhausted", "connection_failed", "available")) {
        $fixture.sourceCode = $check
        $inputData = [IO.MemoryStream]::new($Utf8.GetBytes($fixtureSourceToken))
        try { $report = Invoke-DesktopSource $true 18198 $inputData }
        finally { $inputData.Dispose() }
        Require ($fixture.sourceToken -ceq $fixtureSourceToken) "Tushare credential must travel via stdin."
        Require ($report.capabilities.daily -ceq $check) "An interface result was lost."
        Require ($report.saved -eq ($check -ceq 'available')) "Only verified setup can report a saved credential."
        Require (($report | ConvertTo-Json -Depth 4) -notmatch $fixtureSourceToken) "Tushare output leaked a credential."
    }
    Require ($report.restart -ceq "ready" -and $fixture.sourceRestarts -eq 1) "Only a saved credential should restart the services."
    $fixture.failRestart = $true
    $inputData = [IO.MemoryStream]::new($Utf8.GetBytes($fixtureSourceToken))
    try { $report = Invoke-DesktopSource $true 18198 $inputData }
    finally { $inputData.Dispose() }
    Require ($report.saved -and $report.restart -ceq "failed") "A restart failure must distinguish an already saved credential."
    $fixture.failRestart = $false
    Require-Failure { Invoke-DesktopSource $false 18199 } "desktop_gateway_unavailable"
    $configText = Run-Desktop "client-config" @{"--name" = "zcode"}
    $config = $configText | ConvertFrom-Json
    Require ($config.connection.server -ceq $fixtureProject -and $config.connection.command -ceq "powershell.exe" -and
        $config.connection.args[-1] -ceq "generic-zcode") "Manual setup must return the instance's local command."
    Require ($configText -notmatch 'fbmc_|credential|scopes|Authorization') "The copyable setup must contain no credentials."
    $genericFile = Join-Path $instanceRoot "generic-clients/client-zcode.json"
    $record = Get-Content -LiteralPath $genericFile -Raw | ConvertFrom-Json
    $token = Get-Plaintext $record.sealed
    Require (Test-Credential $token) "The local bridge credential was not validated."
    Require ($fixture.clientRecords[$record.client_id].preset -ceq "topic-writer") "Local setup must enable the standard research actions."
    $again = Run-Desktop "client-config" @{"--name" = "zcode"} | ConvertFrom-Json
    Require ((Get-Content -LiteralPath $genericFile -Raw | ConvertFrom-Json).client_id -ceq $record.client_id) "Copying again must keep the working connection."
    Require (($again.connection.args -join ',') -ceq ($config.connection.args -join ',')) "Repeated setup changed the local command."
    $statusText = Run-Desktop "status"
    $status = $statusText | ConvertFrom-Json
    Require ($status.generic_clients.Count -eq 1 -and $status.generic_clients[0].name -ceq "zcode") "List prepared local clients independently."
    Require (!$statusText.Contains($token)) "Generic credential leaked into regular status."
    Require-Failure { Run-Desktop "client-revoke" @{"--name" = "../other"} } "desktop_invalid_arguments"
    Run-Desktop "client-revoke" @{"--name" = "zcode"}
    Require (!(Test-Credential $token)) "Disconnect must disable the selected local client."
    Require-Failure { Run-Desktop "client-issue" @{"--name" = "zcode"} } "desktop_invalid_action"

    $profilePath = Join-Path $env:DSH_HOME "profiles/desk-test/cordis.patch.yml"
    $otherDsh = "- id: skill-filesystem" + [Environment]::NewLine + "  disabled: true"
    Write-File $profilePath $otherDsh
    $Root = $instanceRoot
    $DesktopProject = $fixtureProject
    $Endpoint = "http://127.0.0.1:18198"
    $BridgeArgs = @("-NoProfile", "-File", (Join-Path $Root "mcp-bridge.ps1"), "-InstallRoot", $Root, "-Client", "dsh")
    $Options = @{"--profile" = "desk-test"}
    Install-Dsh
    $profileText = [IO.File]::ReadAllText($profilePath)
    Require ($profileText.Contains($otherDsh) -and $profileText.Contains("# BEGIN FINDASHBOARD $fixtureProject")) "DSH setup overwrote an unrelated setting."
    Require ($profileText.Contains("transport: stdio") -and !$profileText.Contains($Endpoint) -and
        !$profileText.Contains("-PrintToken")) "DSH Desktop must resolve the current instance through the stdio bridge."
    Require (Test-DesktopDshBridge $profilePath) "The current DSH bridge should be recognized."
    Write-File $profilePath ($profileText.Replace("transport: stdio", "transport: streamable-http"))
    Require (!(Test-DesktopDshBridge $profilePath)) "A DSH profile using a fixed HTTP endpoint needs repair."
    Install-Dsh
    Require ([IO.File]::ReadAllText($profilePath) -ceq $profileText) "DSH setup must be repeatable."
    $replacementPatch = Join-Path $env:DSH_HOME "profiles/desk-new/cordis.patch.yml"
    Write-File $replacementPatch $otherDsh
    $dshCredential = Join-Path $instanceRoot "dsh.json"
    $Client = "dsh"
    $Options = @{"--profile" = "desk-new"; "--preset" = "readonly"}
    Write-File $dshCredential (@{ client_id = "MC-fixture"; sealed = "fixture"; preset = "readonly"; profile = "desk-test" } | ConvertTo-Json)
    $fixture.failWritePath = $profilePath
    Require-Failure { Set-ClientCredential } "fixture_profile_write_failed"
    $pending = [IO.File]::ReadAllText($dshCredential) | ConvertFrom-Json
    Require ($pending.profile -ceq "desk-new" -and $pending.pending_remove_profile -ceq "desk-test") "A failed DSH profile cleanup must retain its old profile identity."
    Require ((Get-DesktopHarnessStatus "dsh" $false).repair_required) "The desktop status must mark a pending DSH cleanup."
    Require ([IO.File]::ReadAllText($profilePath) -ceq $profileText) "A failed cleanup must keep the existing DSH profile untouched."
    $fixture.failWritePath = $null
    Set-ClientCredential
    $state = [IO.File]::ReadAllText($dshCredential) | ConvertFrom-Json
    Require (!$state.pending_remove_profile) "Retry must finish the saved DSH cleanup."
    Require ([IO.File]::ReadAllText($profilePath).TrimEnd() -ceq $otherDsh) "Retry must preserve DSH settings outside this installation."
    [IO.File]::Delete($dshCredential)
    $manualHome = Join-Path $fixtureRoot "manual clients"
    $zcodeFile = Join-Path $manualHome ".zcode/cli/config.json"
    $zcodeServer = @{command = "powershell.exe"; args = @(Get-DesktopBridgeArguments "generic-zcode")}
    $zcodeConfig = @{mcp = @{servers = @{$fixtureProject = $zcodeServer}}}
    Write-File $zcodeFile ($zcodeConfig | ConvertTo-Json -Depth 8)
    Require (Test-DesktopManualHarness "zcode" $manualHome) "The enabled ZCode user configuration was not detected."
    $zcodeServer.enabled = $false
    Write-File $zcodeFile ($zcodeConfig | ConvertTo-Json -Depth 8)
    Require (!(Test-DesktopManualHarness "zcode" $manualHome)) "A disabled ZCode configuration cannot count as active."
    $zcodeConfig.mcp.servers['another-instance'] = @{command = "other.exe"; args = @()}
    Write-File $zcodeFile ("// Keep these user settings`r`n" + ($zcodeConfig | ConvertTo-Json -Depth 8))
    $cursorFile = Join-Path $manualHome ".cursor/mcp.json"
    $foreign = "{""mcpServers"":{""$fixtureProject"":{""command"":""other.exe"",""args"":[]}}}"
    Write-File $cursorFile $foreign
    Remove-DesktopKnownManualHarnesses @("zcode", "cursor") $manualHome
    $manualRemaining = Read-DesktopJsonc $zcodeFile
    Require (!$manualRemaining.config.mcp.servers.$fixtureProject -and $manualRemaining.config.mcp.servers.'another-instance' -and
        $manualRemaining.content.StartsWith("// Keep these user settings")) "Manual cleanup must remove even a disabled instance entry while preserving other servers and comments."
    Require ([IO.File]::ReadAllText($cursorFile) -ceq $foreign) "Manual cleanup removed a same-name server for another root."
    $defaultWorkspace = Join-Path $instanceRoot "documents-workspace"
    $customWorkspace = Join-Path $fixtureRoot "custom workspace"
    $settings = Run-Desktop "status" | ConvertFrom-Json
    Require ($settings.workspace_default -ceq $defaultWorkspace) "The default workspace was not reported."
    Require-Failure { Run-Desktop "workspace-set" @{"--path" = "relative"} } "desktop_workspace_path"
    Run-Desktop "workspace-set" @{"--path" = $customWorkspace}
    $settings = Run-Desktop "status" | ConvertFrom-Json
    Require ($settings.workspace_root -ceq $customWorkspace) "The custom workspace was not persisted."
    $workspace = Run-Desktop "client-workspace" @{"--client" = "dsh"; "--mode" = "location"} | ConvertFrom-Json
    Require ($workspace.workspace -ceq $defaultWorkspace) "Changing the default must keep the workspace of an existing connection."
    Run-Desktop "attach" @{"--client" = "dsh"; "--preset" = "readonly"; "--profile" = "desk-test"}
    Run-Desktop "detach" @{"--client" = "dsh"}
    Require ([IO.File]::ReadAllText($profilePath).TrimEnd() -ceq $otherDsh) "Revocation must only remove the active instance's DSH configuration."
    $dshDesktop = Join-Path $env:DSH_HOME "profiles/desktop/package.json"
    $dshBundle = Join-Path $instanceRoot "dsh-bundle"
    Write-File $dshDesktop (@{dependencies = @{$fixtureProject = "link:$dshBundle"; "other-bundle" = "1.0.0"}
        dsh = @{profile = @{bundles = @($fixtureProject, "other-bundle")}}} | ConvertTo-Json -Depth 8)
    & {
        function Find-DesktopDshPlugin { return }
        Revoke-DesktopHarness "dsh" -LocalOnly
    }
    $dshConfig = Read-DesktopJson $dshDesktop "Cannot read the DSH fixture."
    Require (!$dshConfig.dependencies.$fixtureProject -and $dshConfig.dependencies.'other-bundle' -ceq "1.0.0" -and
        ($dshConfig.dsh.profile.bundles -join ',') -ceq "other-bundle") "DSH Desktop cleanup must remove only the verified link even if DSH and its credential have already been removed."
    $versionShim = Join-Path $fixtureRoot "bin/opencode.cmd"
    $openCodePath = Join-Path $customWorkspace "opencode.jsonc"
    $oldOpenCodePath = Join-Path $instanceRoot "opencode-workspace/opencode.jsonc"
    $openCodeRecord = Join-Path $instanceRoot "opencode.json"
    Write-File $oldOpenCodePath "{}"
    Write-File $openCodeRecord "{}"
    Require ((Get-DesktopClientWorkspace "opencode") -ceq $customWorkspace) "OpenCode must not discover an earlier workspace layout."
    [IO.File]::Delete($openCodeRecord)
    $previousPath = $env:PATH
    $previousSelection = $DesktopSelectedInstallation
    $DesktopSelectedInstallation = @{name = "opencode"; surface = "cli"; path = $versionShim; program = $versionShim}
    try {
        $env:PATH = (Split-Path -Parent $versionShim) + ";" + $previousPath
        Write-File $versionShim "@echo off`r`necho 1.9.0`r`n"
        Install-OpenCode
        Require (Test-DesktopManagedOpenCode $openCodePath) "OpenCode 1 should use the chosen project folder."
        Run-Desktop "workspace-set"
        $settings = Run-Desktop "status" | ConvertFrom-Json
        Require ($settings.workspace_root -ceq $defaultWorkspace) "The workspace setting could not be reset."
        Require ((Get-DesktopClientWorkspace "opencode") -ceq $customWorkspace) "The configured OpenCode workspace was not preserved."
        Write-File $versionShim "@echo off`r`necho opencode v2.0.0`r`n"
        Install-OpenCode
        $openCodeConfig = (Get-Content -LiteralPath $openCodePath | Select-Object -Skip 1) -join "`n" | ConvertFrom-Json
        Require ($openCodeConfig.mcp.servers.$fixtureProject.type -ceq "local") "OpenCode 2 needs an instance-specific stdio server."
        $ownedEntry = $openCodeConfig.mcp.servers.$fixtureProject | ConvertTo-Json -Compress
        $extended = @"
// FinDashboard Desktop $fixtureProject
{
  // Keep the model and project MCP settings
  "model": "custom",
  "mcp": { "servers": {
    "$fixtureProject": $ownedEntry,
    "other": { "type": "local", "command": ["other.exe"] },
  } },
}
"@
        Write-File $openCodePath $extended
        Write-File $oldOpenCodePath $extended
        Revoke-DesktopHarness "opencode" -LocalOnly
        $remaining = Read-DesktopJsonc $openCodePath
        Require (!$remaining.config.mcp.servers.$fixtureProject -and $remaining.config.mcp.servers.other.command[0] -ceq "other.exe" -and
            $remaining.config.model -ceq "custom" -and $remaining.content.Contains("// Keep the model")) "OpenCode detach must preserve unrelated JSONC settings."
        Require ([IO.File]::ReadAllText($oldOpenCodePath) -ceq $extended) "OpenCode detach must leave an earlier workspace layout for manual cleanup."
        Run-Desktop "workspace-set" @{"--path" = $customWorkspace}
        Install-OpenCode
        Require (Test-DesktopManagedOpenCode $openCodePath) "OpenCode must reconnect to a workspace that retained its other settings."
        $foreignOpenCode = $extended.Replace($ownedEntry, '{"type":"local","command":["other.exe"]}')
        Write-File $openCodePath $foreignOpenCode
        Remove-DesktopOpenCodeConfiguration $openCodePath
        Require ([IO.File]::ReadAllText($openCodePath) -ceq $foreignOpenCode) "OpenCode detach must preserve a same-name MCP entry using another bridge."
        Write-File $openCodePath "// FinDashboard Desktop $fixtureProject`r`n{""model"":""custom""}"
        Require-Failure { Install-OpenCode } "desktop_opencode_config"
    } finally {
        $env:PATH = $previousPath
        $DesktopSelectedInstallation = $previousSelection
    }
    $state = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
    Require ($state.port -eq 18198 -and $fixture.loads -eq 1) "The first install did not commit the expected port and image load."
    $savedOwner = $state.instance_id
    Run-Desktop "install"
    Require ($fixture.loads -eq 1) "A regular restart must reuse verified images."
    $fixture.portBusy = $true
    Require-Failure { Run-Desktop "install" @{"--port" = "18199"} } "desktop_port_in_use"
    Require ((Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json).port -eq 18198) "The failed port was committed."
    $fixture.portBusy = $false
    $fixture.images[$manifest.images[0].tag] = "sha256:" + ("c" * 64)
    Require-Failure { Run-Desktop "install" } "desktop_image_conflict"
    $fixture.images[$manifest.images[0].tag] = $manifest.images[0].compatible_ids[0]
    Run-Desktop "install"
    Require ($fixture.loads -eq 1) "The same archived image on another Docker storage engine should be reused."

    Test-CodexDesktopLifecycle
    $receipt = Run-Desktop "import" | ConvertFrom-Json
    Require ($receipt.release_id -ceq "synthetic-starter-v1" -and $fixture.operator[-1] -ceq "synthetic-bundle") "The included starter was not imported."
    $fixture.port = 18199
    Require-Failure { Run-Desktop "attach" @{"--preset" = "readonly"} } "desktop_gateway_unavailable"
    $fixture.port = 18198
    Run-Desktop "attach" @{"--preset" = "readonly"}
    Run-Desktop "attach" @{"--preset" = "topic-writer"}
    $status = Run-Desktop "status" | ConvertFrom-Json
    Require ($status.running -and $status.credential_active -and $status.preset -ceq "topic-writer" -and
        "research.run" -cin $status.scopes) "The live credential status did not expose its actual preset."
    Run-Desktop "stop"
    Require (!(Run-Desktop "status" | ConvertFrom-Json).running) "A stopped project is reported running."

    $fixture.foreignMarketplace = $true
    Require-Failure { Run-Desktop "uninstall" @{"--mode" = "preserve"} } "desktop_codex_conflict"
    Require ($fixture.downs -eq 0 -and (Test-Path -LiteralPath $credentialFile)) "Foreign Codex ownership was ignored."
    $fixture.foreignMarketplace = $false
    $fixture.sharedTag = $manifest.images[1].tag
    Run-Desktop "uninstall" @{"--mode" = "preserve"}
    Require (!$fixture.marketplace -and !$fixture.installedPlugin -and !(Test-Path -LiteralPath $credentialFile)) "The original Codex access remains."
    Require ($fixture.volume.ContainsKey("$($fixtureProject)_postgres") -and $fixture.images.ContainsKey($fixture.sharedTag)) "Preserve deleted protected data or a shared Docker image."
    Require (!$fixture.container.ContainsKey("$fixtureProject-gateway-1") -and $fixture.container.ContainsKey("$secondProject-gateway-1")) "Preserve affected the wrong Docker project."
    $status = Run-Desktop "status" | ConvertFrom-Json
    Require ($status.has_instance -and $status.phase -ceq "retained" -and !$status.installed) "Retained data cannot be managed from status."
    $pgVolumeName = "$($fixtureProject)_postgres"
    $originalVolume = $fixture.volume[$pgVolumeName]
    $fixture.volume.Remove($pgVolumeName)
    $operationsBeforeMissingVolume = $fixture.composeArgs.Count
    Require-Failure { Run-Desktop "install" } "desktop_missing_volume"
    Require ($fixture.composeArgs.Count -eq $operationsBeforeMissingVolume) "A missing database silently started Compose."
    $fixture.volume[$pgVolumeName] = $originalVolume

    Run-Desktop "install"
    $state = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
    Require ($state.instance_id -ceq $savedOwner -and $state.port -eq 18198) "Reinstall failed to restore the retained identity."
    $legacy = @{tag = "finboard-research-desktop/app:old-preview"; id = "sha256:" + ("e" * 64)}
    $state.owned_images = @($state.owned_images) + @($legacy)
    Write-File $stateFile ($state | ConvertTo-Json -Depth 8 -Compress)
    $fixture.images[$legacy.tag] = "sha256:" + ("f" * 64)
    $fixture.failVolume = $true
    Require-Failure { Run-Desktop "uninstall" @{"--mode" = "purge"; "--confirm" = "DELETE-THIS-INSTANCE"} } "desktop_cleanup_pending"
    Require ((Test-Path -LiteralPath $stateFile) -and $fixture.volume.ContainsKey("$($fixtureProject)_research")) "An interrupted purge lost its retry state."
    $status = Run-Desktop "status" | ConvertFrom-Json
    Require ($status.has_instance -and $status.phase -ceq "purging") "Interrupted purge is not visible in status."
    Require-Failure { Run-Desktop "install" } "desktop_cleanup_pending"
    Require-Failure { Run-Desktop "uninstall" @{"--mode" = "preserve"} } "desktop_cleanup_pending"
    $fixture.failVolume = $false
    Run-Desktop "uninstall" @{"--mode" = "purge"; "--confirm" = "DELETE-THIS-INSTANCE"}
    Require (!(Test-Path -LiteralPath $stateFile) -and !$fixture.volume.ContainsKey("$($fixtureProject)_research") -and
        $fixture.volume.ContainsKey("$($secondProject)_research")) "Purge did not obey instance ownership."
    Require ($fixture.images.ContainsKey($legacy.tag)) "An old tag with unverified identity was removed."

    $Root = $instanceRoot
    $Script:DesktopProject = $fixtureProject
    $StatePath = $stateFile
    $Client = "codex"
    $DesktopNative = $true
    $DesktopDefaultPort = 18198
    $savedDatabase = $env:FINBOARD_DB_URL
    $env:FINBOARD_DB_URL = $null
    try { & {
        function Read-DesktopCodexMarketplaceRegistration {
            if ($fixture.marketplace) { @{name = $DesktopProject; root = (Join-Path $Root 'codex-marketplace')} }
        }
        function Remove-DesktopKnownManualHarnesses { }
        Write-File $StatePath '{"schema_version":1,"port":18198,"phase":"retained"}'
        Write-File $credentialFile '{"client_id":"MC-123456789abc","pending_revoke_id":"MC-0123456789ab","sealed":"fixture"}'
        $Action = "desktop-detach"
        Invoke-NativeDesktopClientAction
        $pending = Join-Path $Root 'pending-client-revokes'
        Require (!(Test-Path -LiteralPath $credentialFile)) "Offline native detach left its local credential."
        Require (@(Get-ChildItem -LiteralPath $pending -File).Count -eq 2) "Offline native detach lost a pending revocation."
        $fixture.marketplace = $true
        $fixture.installedPlugin = $true
        $Action = "desktop-uninstall"
        $Options = @{"--mode" = "preserve"}
        Invoke-NativeDesktopClientAction
        Require (!$fixture.marketplace -and !$fixture.installedPlugin -and (Test-Path -LiteralPath $StatePath)) `
            "Native preserve left an orphaned Codex registration or deleted its saved state."
    } } finally { $env:FINBOARD_DB_URL = $savedDatabase }
    Write-Host "Desktop host faults, offline installation and ownership checks passed."
} finally {
    $env:DSH_HOME = $previousDshHome
    $cwd = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot "../.tmp"))
    $resolved = [IO.Path]::GetFullPath($fixtureRoot)
    if ($resolved.StartsWith($cwd.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase) -and
        (Test-Path -LiteralPath $resolved)) {
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
