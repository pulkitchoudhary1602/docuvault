<#
.SYNOPSIS
Stops RustFS. See README.md.
#>
param(
    [string]$BaseUrl = "http://127.0.0.1:8080",
    [int]$FailureSeconds = 60,
    [int]$RecoverySeconds = 120,
    [double]$RequestsPerSecond = 5
)

$ErrorActionPreference = "Stop"
Import-Module (Join-Path $PSScriptRoot "lib/Drill.psm1") -Force

Invoke-Drill -Name "storage_stop" -Title "Storage is down" `
    -Service "rustfs" -Action "stop" `
    -BaseUrl $BaseUrl -FailureSeconds $FailureSeconds -RecoverySeconds $RecoverySeconds `
    -RequestsPerSecond $RequestsPerSecond `
    -Expected @(
        "health is always 200. ready is 503 ('unavailable').",
        "Search and list work.",
        "Uploads fail with 503, and leave no document behind.",
        "Downloads: the link is still created (200), because that needs no storage. The file itself (download_file) can't be reached.",
        "After the repair, everything works again."
    )
