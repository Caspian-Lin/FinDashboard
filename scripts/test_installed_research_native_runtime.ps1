#requires -Version 7.0
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Executable,
    [Parameter(Mandatory = $true)][string]$EvidenceDirectory
)

$ErrorActionPreference = 'Stop'
if (!$IsWindows) { throw 'The installed runtime test requires Windows.' }
$Executable = (Resolve-Path -LiteralPath $Executable).ProviderPath
$target = Split-Path -Parent $Executable
if ((Split-Path -Parent $target) -ine $env:ProgramFiles -or
    (Split-Path -Leaf $target) -cnotmatch '^FinDashboard-Tauri-E2E-[a-f0-9]{32}$' -or
    (Split-Path -Leaf $Executable) -ine 'finboard-research-desktop.exe') {
    throw 'Expected the clean acceptance installation under Program Files.'
}
$evidence = (New-Item -Path $EvidenceDirectory -ItemType Directory -Force).FullName

function Get-RestrictedApplicationRules([string]$Path) {
    (Get-Acl -LiteralPath $Path).GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]) |
        Where-Object { $_.IdentityReference.Value -ceq 'S-1-15-2-2' -and $_.AccessControlType -eq 'Allow' }
}

$edition = Join-Path $target 'edition'
$runtime = Join-Path $edition 'runtime'
$publicPaths = @((Join-Path $runtime 'python'), (Join-Path $runtime 'python/python.exe'),
    (Join-Path $runtime 'python/Lib/site-packages'))
$privatePaths = @(
    (Join-Path $runtime 'app'), (Join-Path $runtime 'app/native_entrypoint.py'),
    (Join-Path $runtime 'app/finboard_app'), (Join-Path $runtime 'app/finboard_app/__init__.py'),
    (Join-Path $runtime 'migrations'), (Join-Path $runtime 'migrations/env.py'),
    (Join-Path $runtime 'postgres'), (Join-Path $runtime 'postgres/bin'),
    (Join-Path $runtime 'postgres/bin/postgres.exe'),
    (Join-Path $runtime 'git'), (Join-Path $runtime 'git/cmd'), (Join-Path $runtime 'git/cmd/git.exe')
)
$publicPaths + $privatePaths | ForEach-Object {
    [pscustomobject]@{ path = $_; acl = (Get-Acl -LiteralPath $_).Sddl }
} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $evidence 'runtime-acls.json') -Encoding utf8
foreach ($path in $publicPaths) {
    $rights = [Security.AccessControl.FileSystemRights]0
    foreach ($rule in (Get-RestrictedApplicationRules $path)) {
        $rights = $rights -bor $rule.FileSystemRights
    }
    $rx = [Security.AccessControl.FileSystemRights]::ReadAndExecute
    $write = [Security.AccessControl.FileSystemRights]::Write
    if (($rights -band $rx) -ne $rx -or ($rights -band $write) -ne 0) {
        throw "Expected a read/execute-only restricted AppContainer ACL: $path"
    }
}
foreach ($path in $privatePaths) {
    if (Get-RestrictedApplicationRules $path) { throw "Unexpected restricted AppContainer grant: $path" }
}
foreach ($path in $publicPaths + $privatePaths) {
    if ((Test-Path -LiteralPath $path -PathType Container) -and !(Get-Acl -LiteralPath $path).AreAccessRulesProtected) {
        throw "Expected protected DACL for installed native directory: $path"
    }
}
$verificationPath = Join-Path $evidence 'runtime-verification.json'
$verificationErrors = Join-Path $evidence 'runtime-verification.stderr.log'
$verifyParameters = @{
    FilePath = $Executable; ArgumentList = '--finboard-verify-native-runtime'
    WindowStyle = 'Hidden'; Wait = $true; PassThru = $true
    RedirectStandardOutput = $verificationPath; RedirectStandardError = $verificationErrors
}
$verify = Start-Process @verifyParameters
if ($verify.ExitCode -ne 0) {
    throw "Installed native runtime verification exited with code $($verify.ExitCode). See $verificationErrors."
}
$verification = Get-Content -LiteralPath $verificationPath -Raw | ConvertFrom-Json
$manifest = Get-Content -LiteralPath (Join-Path $edition 'native-runtime.json') -Raw | ConvertFrom-Json -AsHashtable
if ($verification.status -cne 'ok' -or $verification.files -ne $manifest.files.Count) {
    throw 'Installed native runtime verification reported an unexpected file count or status.'
}
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
Push-Location -LiteralPath $repo
try {
    & python -m scripts.smoke_research_native --resources $edition --evidence-dir $evidence --sandbox-tests
    if ($LASTEXITCODE -ne 0) { throw "Native smoke exited with code $LASTEXITCODE." }
} finally { Pop-Location }
