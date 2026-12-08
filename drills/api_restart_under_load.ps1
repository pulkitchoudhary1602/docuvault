<#
.SYNOPSIS
Restarts the API while it's busy. See README.md.
#>
param(
    [string]$BaseUrl = "http://127.0.0.1:8080",
    [int]$RecoverySeconds = 120,
    [double]$RequestsPerSecond = 5
)

$ErrorActionPreference = "Stop"
Import-Module (Join-Path $PSScriptRoot "lib/Drill.psm1") -Force

Invoke-Drill -Name "api_restart_under_load" -Title "The API restarts under load" `
    -Service "api" -Action "restart" `
    -BaseUrl $BaseUrl -FailureSeconds 0 -RecoverySeconds $RecoverySeconds `
    -RequestsPerSecond $RequestsPerSecond `
    -Sockets 3 `
    -Expected @(
        "There is only one API container, so requests fail with 502 until it's back. nginx itself (web) keeps running.",
        "Requests that were running when it stopped are finished.",
        "WebSockets are closed with code 1012 (or 1001), and can connect again afterwards.",
        "nginx finds the API again by itself, within about 10 s."
    )
