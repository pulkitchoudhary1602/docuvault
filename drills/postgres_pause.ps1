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
        "All other requests should fail within seconds. But DB_STATEMENT_TIMEOUT_MS is enforced by Postgres itself, which is paused, so requests with an open connection may hang.",
        "When all connections are in use, further requests fail after DB_POOL_TIMEOUT_SECONDS.",
        "health must stay fast even if many requests hang.",
        "After the repair, everything works again without restarting the API."
    )
