<#
.SYNOPSIS
Pauses Redis: it doesn't refuse connections, but never answers. See README.md.
#>
param(
    [string]$BaseUrl = "http://127.0.0.1:8080",
    [int]$FailureSeconds = 90,
    [int]$RecoverySeconds = 120,
    [double]$RequestsPerSecond = 5
)

$ErrorActionPreference = "Stop"
Import-Module (Join-Path $PSScriptRoot "lib/Drill.psm1") -Force

$after = {
    param($Context)
    $during = @($Context.Client.Uploads.ToArray() |
        Where-Object { $_.Time -ge $Context.InjectedAt -and $_.Time -lt $Context.RestoredAt } |
        ForEach-Object { $_.Id })
    Start-Sleep -Seconds 15
    $counts = Get-DocumentStatuses $Context $during
    "Documents uploaded during the failure: $($during.Count). Now $($counts.ready) ready, " +
        "$($counts.processing) processing, $($counts.failed) failed."
}

Invoke-Drill -Name "redis_pause" -Title "Redis hangs" `
    -Service "redis" -Action "pause" `
    -BaseUrl $BaseUrl -FailureSeconds $FailureSeconds -RecoverySeconds $RecoverySeconds `
    -RequestsPerSecond $RequestsPerSecond `
    -After $after `
    -Expected @(
        "health is always 200. ready is 200 but 'degraded', not 503.",
        "Search, list and download links work. Searches have X-Cache BYPASS.",
        "The first requests wait for REDIS_SOCKET_TIMEOUT_SECONDS. After REDIS_BREAKER_FAILURE_THRESHOLD failures in a row, the circuit opens. From then on, they are fast.",
        "After the repair, the circuit closes within about REDIS_BREAKER_OPEN_SECONDS.",
        "Uploads: should be accepted quickly, but the circuit doesn't cover the task queue, and its connections have no read timeout. They may hang.",
        "If uploads hang, each keeps a database connection. Watch whether the other requests become slow too."
    )
