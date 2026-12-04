param(
    [Parameter(Mandatory=$true)][string]$InstallRoot,
    [Parameter(Mandatory=$true)][ValidatePattern('^(codex|opencode|dsh|claude|gemini|generic-[a-z0-9][a-z0-9_-]{0,31})$')][string]$Client,
    [switch]$PrintToken,
    [switch]$Status
)
$ErrorActionPreference = "Stop"
if ($Status -and $PrintToken) { throw "Choose only one bridge command." }

function Get-McpEndpoint {
    $catalog = $null
    $state = Get-Content -LiteralPath (Join-Path $InstallRoot "state.json") -Raw | ConvertFrom-Json
    if ("$($state.port)" -cnotmatch '^\d{4,5}$' -or [int]$state.port -lt 1024 -or [int]$state.port -gt 65535) {
        throw "desktop_native_runtime_unavailable"
    }
    $base = "http://127.0.0.1:$([int]$state.port)"
    if ($state.PSObject.Properties["phase"]) {
        if ($state.phase -cne "ready" -or $state.runtime.backend -cne "windows-native" -or
            $state.runtime.channel -cnotin @("preview", "release") -or
            $state.runtime.version -cnotmatch '^\d+\.\d+\.\d+(-alpha\.[1-9]\d*)?$' -or
            $state.runtime.source_revision -cnotmatch '^[0-9a-f]{40}$') {
            throw "desktop_native_runtime_unavailable"
        }
        # This probe never sends a bearer token, even on a reused port.
        $deadline = New-Object System.Threading.CancellationTokenSource([TimeSpan]::FromSeconds(3))
        try {
            $response = $http.GetAsync("$base/api/research-edition/health", $deadline.Token).GetAwaiter().GetResult()
            try {
                if (!$response.IsSuccessStatusCode) { throw "desktop_native_runtime_unavailable" }
                $health = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult() | ConvertFrom-Json
            } finally { $response.Dispose() }
        } finally { $deadline.Dispose() }
        if ($health.status -cne "ready" -or $health.edition -cne "research" -or
            $health.runtime.backend -cne $state.runtime.backend -or
            $health.runtime.channel -cne $state.runtime.channel -or
            $health.runtime.version -cne $state.runtime.version -or
            $health.runtime.source_revision -cne $state.runtime.source_revision) {
            throw "desktop_native_runtime_mismatch"
        }
        $catalog = $health.mcp_catalog
    }
    return @{ Base = $base; Runtime = $state.runtime; Catalog = $catalog }
}

function Assert-McpCredentialCurrent {
    $current = Get-Content -LiteralPath $credentialPath -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json
    if (!$current -or $current.client_id -cne $credential.client_id -or $current.sealed -cne $credential.sealed) {
        throw "desktop_mcp_credential_changed"
    }
}

try {
    $credentialPath = if ($Client.StartsWith("generic-", [StringComparison]::Ordinal)) {
        if ($PrintToken) { throw "Use the local MCP command for this client." }
        Join-Path $InstallRoot ("generic-clients/client-" + $Client.Substring(8) + ".json")
    } else { Join-Path $InstallRoot "$Client.json" }
    $credential = Get-Content -LiteralPath $credentialPath -Raw | ConvertFrom-Json
    Add-Type -AssemblyName System.Security
    $bytes = [Security.Cryptography.ProtectedData]::Unprotect(
        [Convert]::FromBase64String($credential.sealed), $null, [Security.Cryptography.DataProtectionScope]::CurrentUser)
    $token = [Text.Encoding]::UTF8.GetString($bytes)
} catch {
    if ($Status) {
        [Console]::WriteLine('{"connection":"unchecked","authorization":"credential_unavailable"}')
    } else {
        [Console]::Error.WriteLine("FinDashboard credential unavailable. Run finboard setup again.")
    }
    exit 1
}

try {
    Add-Type -AssemblyName System.Net.Http
    $handler = New-Object System.Net.Http.HttpClientHandler
    $handler.AllowAutoRedirect = $false
    $handler.UseProxy = $false
    $http = New-Object System.Net.Http.HttpClient($handler)
    $http.Timeout = [TimeSpan]::FromSeconds(360)
    $http.DefaultRequestHeaders.Add("Accept", "application/json, text/event-stream")
    $http.DefaultRequestHeaders.Add("MCP-Protocol-Version", "2025-06-18")
    if ($PrintToken) {
        $null = Get-McpEndpoint
        [Console]::Out.Write($token)
        exit 0
    }
    [Console]::InputEncoding = New-Object Text.UTF8Encoding($false)
    [Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
    if ($Status) {
        Assert-McpCredentialCurrent
        $endpoint = Get-McpEndpoint
        $message = New-Object System.Net.Http.HttpRequestMessage(
            [System.Net.Http.HttpMethod]::Get, "$($endpoint.Base)/api/research-edition/mcp-status")
        $deadline = New-Object System.Threading.CancellationTokenSource([TimeSpan]::FromSeconds(5))
        try {
            $message.Headers.Add("Authorization", "Bearer $token")
            $response = $http.SendAsync($message, $deadline.Token).GetAwaiter().GetResult()
            try {
                if ($response.IsSuccessStatusCode -or [int]$response.StatusCode -eq 401) {
                    [Console]::WriteLine($response.Content.ReadAsStringAsync().GetAwaiter().GetResult())
                    if (!$response.IsSuccessStatusCode) { exit 1 }
                    exit 0
                }
                [Console]::WriteLine((@{
                    connection = "reachable"; authorization = "unchecked"; code = "mcp_status_unavailable"
                    runtime = $endpoint.Runtime; catalog = $endpoint.Catalog
                } | ConvertTo-Json -Depth 10 -Compress))
                exit 1
            } finally { $response.Dispose() }
        } finally { $deadline.Dispose(); $message.Dispose() }
    }
    $catalogVersion = $null
    while ($null -ne ($line = [Console]::ReadLine())) {
        $request = $line | ConvertFrom-Json
        try {
            Assert-McpCredentialCurrent
            $endpoint = Get-McpEndpoint
            $message = New-Object System.Net.Http.HttpRequestMessage(
                [System.Net.Http.HttpMethod]::Post, "$($endpoint.Base)/mcp")
            try {
                $message.Headers.Add("Authorization", "Bearer $token")
                $message.Content = New-Object System.Net.Http.StringContent($line, [Text.Encoding]::UTF8, "application/json")
                $response = $http.SendAsync($message).GetAwaiter().GetResult()
                try {
                    if ($response.IsSuccessStatusCode) {
                        $result = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
                        if ($Client -ceq "codex") {
                            $currentVersion = $endpoint.Catalog.version
                            if ($request.method -ceq "initialize" -and $result) {
                                $handshake = $result | ConvertFrom-Json
                                if ($handshake.result) {
                                    # Codex gets the shared workflow through the installed skill.
                                    $handshake.result.PSObject.Properties.Remove("instructions")
                                    if ($currentVersion -and $handshake.result.capabilities.tools) {
                                        $handshake.result.capabilities.tools | Add-Member -Force NoteProperty listChanged $true
                                        $metadata = $handshake.result._meta
                                        if (!$metadata) {
                                            $metadata = [pscustomobject]@{}
                                            $handshake.result | Add-Member -Force NoteProperty _meta $metadata
                                        }
                                        $metadata | Add-Member -Force NoteProperty 'finboard/catalog' $endpoint.Catalog
                                        $catalogVersion = $currentVersion
                                    }
                                    $result = $handshake | ConvertTo-Json -Depth 30 -Compress
                                }
                            } elseif ($catalogVersion -and $currentVersion -and $catalogVersion -cne $currentVersion) {
                                [Console]::WriteLine('{"jsonrpc":"2.0","method":"notifications/tools/list_changed"}')
                                $catalogVersion = $currentVersion
                            }
                        }
                        if ($result) { [Console]::WriteLine($result) }
                        continue
                    }
                    $failure = "MCP HTTP " + [int]$response.StatusCode + ". Connect the client again in the management console."
                } finally { $response.Dispose() }
            } finally { $message.Dispose() }
        } catch {
            $failure = switch -CaseSensitive ($_.Exception.Message) {
                "desktop_mcp_credential_changed" { "MCP connection was removed or replaced. Reopen the client to load its current setup." }
                "desktop_native_runtime_mismatch" { "MCP runtime mismatch. Open the matching FinDashboard Research installation and restart the client." }
                "desktop_native_runtime_unavailable" { "MCP runtime unavailable. Start FinDashboard Research in the management console." }
                default { "MCP service unreachable. Start FinDashboard Research in the management console." }
            }
        }
        if ($null -ne $request.id) {
            $errorReply = @{
                jsonrpc = "2.0"; id = $request.id; error = @{code = -32000; message = $failure}
            } | ConvertTo-Json -Depth 5 -Compress
            [Console]::WriteLine($errorReply)
        }
    }
} catch {
    if ($Status) {
        $code = $_.Exception.Message
        if ($code -cnotin @("desktop_native_runtime_mismatch", "desktop_native_runtime_unavailable", "desktop_mcp_credential_changed")) {
            $code = "mcp_unreachable"
        }
        [Console]::WriteLine((@{connection = "unavailable"; authorization = "unchecked"; code = $code} |
            ConvertTo-Json -Compress))
    } else {
        [Console]::Error.WriteLine("FinDashboard MCP runtime unavailable. Start FinDashboard Research in the management console.")
    }
    exit 1
} finally {
    if ($http) { $http.Dispose() }
}
