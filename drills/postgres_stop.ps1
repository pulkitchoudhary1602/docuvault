<#
.SYNOPSIS
Stops Postgres. See README.md.
#>
param(
    [string]$BaseUrl = "http://127.0.0.1:8080",
    [int]$FailureSeconds = 60,
    [int]$RecoverySeconds = 120,
    [double]$RequestsPerSecond = 5
)

$ErrorActionPreference = "Stop"
Import-Module (Join-Path $PSScriptRoot "lib/Drill.psm1") -Force

Invoke-Drill -Name "postgres_stop" -Title "Postgres is down" `
    -Service "postgres" -Action "stop" `
    -BaseUrl $BaseUrl -FailureSeconds $FailureSeconds -RecoverySeconds $RecoverySeconds `
    -RequestsPerSecond $RequestsPerSecond `
    -Expected @(
        "health is always 200. ready is 503 ('unavailable').",
        "All other requests fail with 503 within seconds.",
        "After the repair, everything works again without restarting the API."
    )
