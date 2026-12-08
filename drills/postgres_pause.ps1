<#
.SYNOPSIS
Pauses Postgres: it doesn't refuse connections, but never answers. See README.md.
#>
param(
    [string]$BaseUrl = "http://127.0.0.1:8080",
    [int]$FailureSeconds = 60,
    [int]$RecoverySeconds = 180,
    [double]$RequestsPerSecond = 5
)

$ErrorActionPreference = "Stop"
Import-Module (Join-Path $PSScriptRoot "lib/Drill.psm1") -Force

Invoke-Drill -Name "postgres_pause" -Title "Postgres hangs" `
    -Service "postgres" -Action "pause" `
    -BaseUrl $BaseUrl -FailureSeconds $FailureSeconds -RecoverySeconds $RecoverySeconds `
    -RequestsPerSecond $RequestsPerSecond `
    -Expected @(
        "health is always 200. ready is 503 ('unavailable').",
        "All other requests fail with 503 within seconds: DB_PING_TIMEOUT_SECONDS and DB_CONNECT_TIMEOUT_SECONDS notice that Postgres doesn't answer. Only queries that were running at that moment may take DB_STATEMENT_TIMEOUT_MS plus 2 s.",
        "When there are too many requests, the others fail after REQUEST_QUEUE_TIMEOUT_SECONDS or DB_POOL_TIMEOUT_SECONDS.",
        "health must stay fast even if many requests hang.",
        "After the repair, everything works again without restarting the API."
    )
