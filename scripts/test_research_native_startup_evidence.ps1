#requires -Version 5.1
$ErrorActionPreference = 'Stop'

$probe = Join-Path $PSScriptRoot 'invoke_research_native_tauri_uia.ps1'
$tokens = $null
$errors = $null
$source = [System.Management.Automation.Language.Parser]::ParseFile($probe, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }

foreach ($name in @('Get-PostgresErrorLines', 'Get-StartupLogEvidence')) {
    $functionAst = $source.Find({
        param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -ceq $name
    }, $true)
    if (!$functionAst) { throw "Missing startup probe function $name." }
    . ([scriptblock]::Create($functionAst.Extent.Text))
}

# Exercise the startup evidence without launching the management UI or PostgreSQL.
$manager = [pscustomobject]@{ HasExited = $true }
$StateDirectory = Join-Path ([IO.Path]::GetTempPath()) ('finboard-startup-evidence-' + [guid]::NewGuid().ToString('N'))
$logDirectory = Join-Path $StateDirectory 'logs'
$runtime = Join-Path $logDirectory 'runtime.log'
[void][IO.Directory]::CreateDirectory($logDirectory)

try {
    $missing = Get-StartupLogEvidence
    if ($missing.pg_refused_admin -isnot [bool] -or $missing.pg_refused_admin) {
        throw 'A missing runtime log must report no administrator-token refusal.'
    }

    [IO.File]::WriteAllLines($runtime, [string[]]@(
        'pg_ctl: could not open process token: error code 5',
        'Execution of PostgreSQL by a user with administrative permissions is not permitted.',
        'The server must be started under an unprivileged user ID.'
    ))
    $failure = Get-StartupLogEvidence
    if ($failure.pg_refused_admin -ne $true -or $failure.pg_ready) {
        throw 'The startup evidence must identify the administrator-token refusal.'
    }
    if (@($failure.postgres_errors).Count -ne 1 -or
        $failure.postgres_errors[0] -cne 'pg_ctl could not open process token: Windows error 5.') {
        throw 'The diagnostic must retain the existing sanitized errors without copying the refusal text.'
    }

    [IO.File]::WriteAllText($runtime, 'LOG: database system is ready to accept connections')
    $ready = Get-StartupLogEvidence
    if ($ready.pg_refused_admin -ne $false -or $ready.pg_ready -ne $true) {
        throw 'A successful PostgreSQL start must not report an administrator-token refusal.'
    }

    Write-Output 'PostgreSQL startup evidence regression passed.'
} finally {
    if ([IO.File]::Exists($runtime)) { [IO.File]::Delete($runtime) }
    [IO.Directory]::Delete($logDirectory)
    [IO.Directory]::Delete($StateDirectory)
}
