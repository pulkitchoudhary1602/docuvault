<#
.SYNOPSIS
Kills the worker while it's processing documents. See README.md.
#>
param(
    [string]$BaseUrl = "http://127.0.0.1:8080",
    [int]$FailureSeconds = 15,
    [int]$RecoverySeconds = 120,
    [ValidateRange(1, 10)][int]$Documents = 6,
    [double]$RequestsPerSecond = 5
)

$ErrorActionPreference = "Stop"
Import-Module (Join-Path $PSScriptRoot "lib/Drill.psm1") -Force

$before = {
    param($Context)
    # As many pages as the app reads (MAX_EXTRACTED_PAGES times TXT_PAGE_CHARS), so it takes a while
    $line = "The lighthouse stands on a mountain of silver, next to the harbor and a garden. "
    $text = $line * [math]::Ceiling(6000000 / $line.Length)
    $person = $Context.Client.People[0]
    $ids = @()
    for ($i = 1; $i -le $Documents; $i++) {
        $document = Invoke-Limited "Uploading" 201 { $Context.Client.UploadText($person.Token, "large-$i.txt", $text) }
        $ids += $document.id
    }
    $Context.Data.Ids = $ids
    Add-Event $Context "Uploaded $Documents large documents"

    $sql = "SELECT count(*) FROM documents WHERE status = 'processing' AND started_at IS NOT NULL AND id IN ($(Join-Ids $ids))"
    $end = (Get-Date).AddSeconds(60)
    while ([int](Invoke-Sql $Context $sql) -eq 0) {
        $counts = Get-DocumentStatuses $Context $ids
        if ($counts.processing -eq 0) { throw "The worker was too fast. Try -Documents 10." }
        if ((Get-Date) -gt $end) { throw "The worker didn't start on any document." }
        Start-Sleep -Milliseconds 100
    }
    $Context.Data.Sql = $sql
}

$observe = {
    param($Context)
    if (-not $Context.Data.ContainsKey("Interrupted") -and -not $Context.RestoredAt) {
        # The worker is dead, so these were started but won't be finished.
        $Context.Data.Interrupted = [int](Invoke-Sql $Context $Context.Data.Sql)
        "Documents that the worker had started: $($Context.Data.Interrupted)"
    }
}

$after = {
    param($Context)
    $stuck = $Context.Settings["DOCUMENT_STUCK_SECONDS"]
    $sweep = $Context.Settings["SWEEPER_INTERVAL_SECONDS"]
    $timeout = [int]($stuck + 2 * $sweep + 300)
    "DOCUMENT_STUCK_SECONDS is $stuck and SWEEPER_INTERVAL_SECONDS is $sweep."
    if (-not $Context.Data["Interrupted"]) {
        "INCONCLUSIVE: the worker had just finished a document when it was killed. Try again."
    } else { "Interrupted documents: $($Context.Data.Interrupted)" }
    Add-Event $Context "Waiting for the sweeper, at most $([math]::Ceiling($timeout / 60)) minutes"
    $seconds = Wait-ForDocuments $Context $Context.Data.Ids $Context.InjectedAt $timeout
    $counts = Get-DocumentStatuses $Context $Context.Data.Ids
    "Documents: $($counts.ready) ready, $($counts.processing) processing, $($counts.failed) failed."
    if ($null -ne $seconds) { "All were done $([math]::Round($seconds)) s after the worker was killed." }
    else { "NOT all were done after $timeout s." }
    $requeued = Invoke-Sql $Context "SELECT count(*) FROM documents WHERE requeue_count > 0 AND id IN ($(Join-Ids $Context.Data.Ids))"
    "Queued again by the sweeper: $requeued"
}

Invoke-Drill -Name "worker_kill_midprocess" -Title "The worker dies in the middle of its work" `
    -Service "worker" -Action "kill" `
    -BaseUrl $BaseUrl -FailureSeconds $FailureSeconds -RecoverySeconds $RecoverySeconds `
    -RequestsPerSecond $RequestsPerSecond `
    -Before $before `
    -Observe $observe `
    -After $after `
    -Expected @(
        "All requests work.",
        "Documents that the worker had started stay 'processing' after the repair.",
        "The sweeper queues them DOCUMENT_STUCK_SECONDS after they were started, plus up to SWEEPER_INTERVAL_SECONDS. With the defaults, that takes 15 to 16 minutes.",
        "Documents still in the queue are processed as soon as the worker is back.",
        "In the end, all documents are 'ready'. None is lost."
    )
