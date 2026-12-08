<#
.SYNOPSIS
Stops beat, which starts the sweepers. See README.md.
#>
param(
    [string]$BaseUrl = "http://127.0.0.1:8080",
    [int]$FailureSeconds = 180,
    [int]$RecoverySeconds = 60,
    [double]$RequestsPerSecond = 5
)

$ErrorActionPreference = "Stop"
Import-Module (Join-Path $PSScriptRoot "lib/Drill.psm1") -Force

$after = {
    param($Context)
    $interval = [int]$Context.Settings["SWEEPER_INTERVAL_SECONDS"]
    $worker = $Context.Containers.worker
    $wait = 2 * $interval + 10
    Add-Event $Context "Waiting $wait s for the sweepers"
    Start-Sleep -Seconds $wait
    $down = [math]::Round(($Context.RestoredAt - $Context.InjectedAt).TotalSeconds)
    $up = [math]::Round(((Get-Date) - $Context.RestoredAt).TotalSeconds)
    $during = Measure-LogLines $worker "Document sweeper:" $Context.InjectedAt $Context.RestoredAt
    $since = Measure-LogLines $worker "Document sweeper:" $Context.RestoredAt (Get-Date)
    "The document sweeper should run every $interval s. Runs while beat was down ($down s): $during"
    "Runs after the repair ($up s): $since"
}

Invoke-Drill -Name "beat_stop" -Title "No sweepers are running" `
    -Service "beat" -Action "stop" `
    -BaseUrl $BaseUrl -FailureSeconds $FailureSeconds -RecoverySeconds $RecoverySeconds `
    -RequestsPerSecond $RequestsPerSecond `
    -After $after `
    -Expected @(
        "All requests work, ready stays 'ok', and new documents are processed. Nobody notices.",
        "But the sweepers don't run: lost tasks stay lost, and old audit events and webhook deliveries aren't deleted.",
        "After the repair, the sweepers run again and catch up."
    )
