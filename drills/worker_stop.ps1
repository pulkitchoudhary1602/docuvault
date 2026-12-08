<#
.SYNOPSIS
Stops the worker. See README.md.
#>
param(
    [string]$BaseUrl = "http://127.0.0.1:8080",
    [int]$FailureSeconds = 60,
    [int]$RecoverySeconds = 120,
    [double]$RequestsPerSecond = 5
)

$ErrorActionPreference = "Stop"
Import-Module (Join-Path $PSScriptRoot "lib/Drill.psm1") -Force

$observe = {
    param($Context)
    "Tasks waiting in the queue (documents, webhooks and sweepers): $(Get-QueueLength $Context)"
}

$after = {
    param($Context)
    $ids = @($Context.Client.Uploads.ToArray() |
        Where-Object { $_.Time -ge $Context.InjectedAt -and $_.Time -lt $Context.RestoredAt } |
        ForEach-Object { $_.Id })
    $seconds = Wait-ForDocuments $Context $ids $Context.RestoredAt 300
    $counts = Get-DocumentStatuses $Context $ids
    "Documents uploaded while no worker was running: $($ids.Count). " +
        "Now $($counts.ready) ready, $($counts.processing) processing, $($counts.failed) failed."
    if ($null -ne $seconds) {
        "The backlog was done at most $([math]::Round($seconds)) s after the repair started."
    } else { "The backlog was NOT done after 300 s." }
}

Invoke-Drill -Name "worker_stop" -Title "No worker is running" `
    -Service "worker" -Action "stop" `
    -BaseUrl $BaseUrl -FailureSeconds $FailureSeconds -RecoverySeconds $RecoverySeconds `
    -RequestsPerSecond $RequestsPerSecond `
    -Observe $observe `
    -After $after `
    -Expected @(
        "All requests work, and ready stays 'ok'.",
        "Uploads are accepted, but stay 'processing'. The queue grows.",
        "After the repair, the queue drains and all documents become 'ready'."
    )
