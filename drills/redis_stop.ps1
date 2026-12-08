<#
.SYNOPSIS
Stops Redis. See README.md.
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

Invoke-Drill -Name "redis_stop" -Title "Redis is down" `
    -Service "redis" -Action "stop" `
    -BaseUrl $BaseUrl -FailureSeconds $FailureSeconds -RecoverySeconds $RecoverySeconds `
    -RequestsPerSecond $RequestsPerSecond `
    -After $after `
    -Expected @(
        "health is always 200. ready is 200 but 'degraded', not 503.",
        "Search, list and download links work. Searches have X-Cache BYPASS.",
        "Uploads are accepted (201).",
        "After REDIS_BREAKER_FAILURE_THRESHOLD failures in a row, the circuit opens. From then on, nothing waits for Redis, except uploads (for the task queue).",
        "After the repair, the circuit closes within about REDIS_BREAKER_OPEN_SECONDS.",
        "Documents uploaded meanwhile stay 'processing' until the sweeper finds them, after DOCUMENT_QUEUE_WAIT_SECONDS. The drill doesn't wait for that."
    )
