# What all the drills have in common. See ../README.md.

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$Project = "docuvault-stack"
$Services = "postgres", "redis", "rustfs", "api", "worker", "beat", "web"
$ProbeNames = "health", "ready", "search", "list", "upload", "download_link", "download_file"
$ResultsFolder = Join-Path (Split-Path $PSScriptRoot) "results"
$PeopleCount = 6  # with fewer, the searches would be over the rate limit

if (-not ("DocuVaultDrills.Client" -as [type])) {
    $code = Join-Path $PSScriptRoot "Client.cs"
    if ($PSVersionTable.PSEdition -eq "Core") { Add-Type -Path $code }
    else { Add-Type -Path $code -ReferencedAssemblies "System", "System.Core", "System.Net.Http" }
}

# --- Docker ---

# Starts Docker as a process of its own, because that still works after Ctrl+C.
function Invoke-Docker {
    param([string]$Arguments, [switch]$IgnoreErrors, [switch]$WithErrorOutput, [int]$TimeoutSeconds = 120)

    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = "docker"
    $info.Arguments = $Arguments
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true  # Ctrl+C doesn't reach it
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $process = [System.Diagnostics.Process]::Start($info)
    $output = $process.StandardOutput.ReadToEndAsync()
    $errors = $process.StandardError.ReadToEndAsync()
    if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
        $process.Kill()
        if ($IgnoreErrors) { return "" }
        throw "Docker took too long: docker $Arguments"
    }
    if ($process.ExitCode -ne 0 -and -not $IgnoreErrors) {
        throw "Docker failed: docker $Arguments`n$($errors.Result)"
    }
    if ($WithErrorOutput) { return ($output.Result + $errors.Result).Trim() }
    return $output.Result.Trim()
}

function Get-ContainerId([string]$Service) {
    $ids = Invoke-Docker ("ps -a --no-trunc --filter label=com.docker.compose.project=$Project " +
        "--filter label=com.docker.compose.service=$Service --format {{.ID}}")
    $ids = @($ids -split "\s+" | Where-Object { $_ })
    if ($ids.Count -ne 1) {
        throw "Expected one container of $Service in the project $Project, but found $($ids.Count)."
    }
    return $ids[0]
}

function Get-ContainerState([string]$Id) {
    return Invoke-Docker "inspect --format {{.State.Status}} $Id"
}

# Makes the container run, whatever has happened to it.
function Restore-Container([string]$Id) {
    $state = Get-ContainerState $Id
    if ($state -eq "paused") { $null = Invoke-Docker "unpause $Id" }
    elseif ($state -ne "running") { $null = Invoke-Docker "start $Id" }
}

# The number of tasks of all kinds that wait for a worker. The password is in the container's environment.
function Get-QueueLength($Context) {
    $redis = $Context.Containers.redis
    return Invoke-Docker "exec $redis redis-cli -n 0 LLEN celery" -IgnoreErrors -TimeoutSeconds 10
}

# Asks the database. $Sql must not contain double quotes.
function Invoke-Sql($Context, [string]$Sql) {
    $postgres = $Context.Containers.postgres
    # The container's shell fills in the variables.
    $command = 'psql -At -U $POSTGRES_USER -d $POSTGRES_DB -c \"$DRILL_SQL\"'
    return Invoke-Docker "exec -e `"DRILL_SQL=$Sql`" $postgres sh -c `"$command`"" -TimeoutSeconds 30
}

function Join-Ids([string[]]$Ids) {
    foreach ($id in $Ids) {
        if ($id -notmatch "^[0-9a-f-]{36}$") { throw "Not a document id" }
    }
    return ($Ids | ForEach-Object { "'$_'" }) -join ","
}

# How many documents there are in each status, like @{ ready = 3 }
function Get-DocumentStatuses($Context, [string[]]$Ids) {
    $counts = @{ processing = 0; ready = 0; failed = 0 }
    if (-not $Ids) { return $counts }
    $rows = Invoke-Sql $Context "SELECT status, count(*) FROM documents WHERE id IN ($(Join-Ids $Ids)) GROUP BY status"
    foreach ($row in @($rows -split "\r?\n" | Where-Object { $_ })) {
        $status, $count = $row -split "\|"
        $counts[$status] = [int]$count
    }
    return $counts
}

# Waits until none of the documents is processing. Returns the seconds since $Since, or $null.
function Wait-ForDocuments($Context, [string[]]$Ids, [datetime]$Since, [int]$TimeoutSeconds) {
    $end = (Get-Date).AddSeconds($TimeoutSeconds)
    $last = ""
    while ($true) {
        $counts = Get-DocumentStatuses $Context $Ids
        $text = "Documents: $($counts.ready) ready, $($counts.processing) processing, $($counts.failed) failed"
        if ($text -ne $last) { Add-Event $Context $text }
        $last = $text
        if ($counts.processing -eq 0) { return ((Get-Date) - $Since).TotalSeconds }
        if ((Get-Date) -gt $end) { return $null }
        Start-Sleep -Seconds 3
    }
}

# How often a text occurs in a container's logs between two times
function Measure-LogLines([string]$Id, [string]$Text, [datetime]$From, [datetime]$To) {
    $since = ([DateTimeOffset]$From).ToUnixTimeSeconds()
    $until = ([DateTimeOffset]$To).ToUnixTimeSeconds()
    $log = Invoke-Docker "logs --since $since --until $until $Id" -WithErrorOutput
    return [regex]::Matches($log, [regex]::Escape($Text)).Count
}

# --- Safety ---

function Assert-LocalStack([string]$BaseUrl) {
    $uri = [uri]$BaseUrl
    if ($uri.Scheme -ne "http" -or $uri.Host -notin "localhost", "127.0.0.1") {
        throw "Drills only run against localhost, not $BaseUrl."
    }
    if ($env:DOCKER_HOST -and $env:DOCKER_HOST -notmatch "^(npipe|unix):") {
        throw "DOCKER_HOST is set to another computer."
    }
    if (-not $env:DOCKER_HOST) {
        $address = Invoke-Docker "context inspect --format {{.Endpoints.docker.Host}}"
        if ($address -notmatch "^(npipe|unix):") { throw "Docker's context is another computer." }
    }

    $containers = @{}
    foreach ($service in $Services) {
        $id = Get-ContainerId $service
        $state = Invoke-Docker "inspect --format `"{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}`" $id"
        if ($state -ne "running healthy") { throw "$service must be healthy first, but it's: $state" }
        $containers[$service] = $id
    }
    $ports = Invoke-Docker "port $($containers.web) 8080/tcp"
    if ($ports -notmatch "(?m):$($uri.Port)\s*$") {
        throw "$BaseUrl isn't the container 'web' of the project $Project."
    }
    return $containers
}

function Confirm-Drill([string]$Title, [string]$Harm) {
    Write-Host ""
    Write-Host "Drill: $Title" -ForegroundColor Yellow
    Write-Host "It affects the containers of '$Project' on this computer: $Harm"
    Write-Host "It also creates some users and documents, which stay there."
    if ((Read-Host "Type yes to start") -cne "yes") { throw "Not confirmed, nothing was changed." }
}

# --- Users for the load ---

function New-Secret {
    $bytes = New-Object byte[] 16
    $random = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $random.GetBytes($bytes)
    $random.Dispose()
    return -join ($bytes | ForEach-Object { $_.ToString("x2") })
}

# Repeats the request while it's over the rate limit.
function Invoke-Limited([string]$What, [int]$Expected, [scriptblock]$Send) {
    for ($attempt = 0; $attempt -lt 10; $attempt++) {
        $reply = & $Send
        if ($reply.Status -eq $Expected) { return $reply.Body | ConvertFrom-Json }
        if ($reply.Status -ne 429) { throw "$What failed: status $($reply.Status) $($reply.Error)" }
        Write-Host "$What`: over the rate limit, waiting $($reply.RetryAfter + 1) s"
        Start-Sleep -Seconds ($reply.RetryAfter + 1)
    }
    throw "$What failed: still over the rate limit"
}

function Add-People($Context) {
    $client = $Context.Client
    $people = for ($i = 0; $i -lt $PeopleCount; $i++) {
        $email = "drill-$((New-Secret).Substring(0, 12))@example.com"
        $password = New-Secret
        $json = @{ email = $email; password = $password } | ConvertTo-Json -Compress
        $form = "username=$([uri]::EscapeDataString($email))&password=$password"
        $null = Invoke-Limited "Registering" 201 { $client.Post("/auth/register", "application/json", $json) }
        $login = Invoke-Limited "Logging in" 200 { $client.Post("/auth/login", "application/x-www-form-urlencoded", $form) }
        $person = New-Object DocuVaultDrills.Person
        $person.Token = $login.access_token
        $document = Invoke-Limited "Uploading" 201 {
            $client.UploadText($person.Token, "drill.txt", "The lighthouse stands on a mountain of silver.")
        }
        $person.DocumentId = $document.id
        $person
    }
    $client.People = [DocuVaultDrills.Person[]]$people
    $ids = @($people | ForEach-Object { $_.DocumentId })
    if ($null -eq (Wait-ForDocuments $Context $ids (Get-Date) 120)) {
        throw "The worker doesn't process documents."
    }
}

# --- The drill ---

function Add-Event($Context, [string]$Text) {
    $Context.Events.Add([pscustomobject]@{ Time = Get-Date; Text = $Text })
    Write-Host "$((Get-Date).ToString('HH:mm:ss'))  $Text"
}

# Probes every few seconds until the time is over, or until $Until returns something true.
function Watch-App($Context, [int]$Seconds, [scriptblock]$Until = { $false }) {
    $end = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $end) {
        $next = (Get-Date).AddSeconds(5)
        $Context.Round++
        $Context.Client.Probe($Context.Round)
        if ($Context.Observe) {
            $text = & $Context.Observe $Context
            if ($text) { Add-Event $Context $text }
        }
        while ((Get-Date) -lt $next) {
            if (& $Until) { return }
            Start-Sleep -Milliseconds 200
        }
    }
}

# The first round of probes after $Since in which everything worked, or $null
function Find-GoodRound($Context, [datetime]$Since) {
    $rounds = @($Context.Client.Samples.ToArray() |
        Where-Object { $_.Source -eq "probe" -and $_.Start -ge $Since } |
        Group-Object Round |
        Sort-Object { [int]$_.Name })
    foreach ($round in $rounds) {
        $isGood = @($round.Group).Count -eq $ProbeNames.Count
        foreach ($sample in $round.Group) {
            if ($sample.Status -lt 200 -or $sample.Status -ge 300) { $isGood = $false }
            if ($sample.Name -eq "ready" -and $sample.Detail -notmatch "^ok") { $isGood = $false }
            if ($sample.Name -eq "search" -and $sample.Detail -eq "BYPASS") { $isGood = $false }
        }
        if ($isGood) { return ($round.Group | Sort-Object Start | Select-Object -First 1).Start }
    }
    return $null
}

<#
.SYNOPSIS
Breaks something, watches, repairs it, and writes a report.

.PARAMETER Action
stop, pause, kill or restart
.PARAMETER Before
Is run before the failure. All of these get $Context.
.PARAMETER Observe
Is run every few seconds. What it returns is added to the report.
.PARAMETER After
Is run when the app has recovered. Returns lines for the report.
#>
function Invoke-Drill {
    param(
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][string]$Title,
        [Parameter(Mandatory)][string]$Service,
        [Parameter(Mandatory)][ValidateSet("stop", "pause", "kill", "restart")][string]$Action,
        [Parameter(Mandatory)][string[]]$Expected,
        [Parameter(Mandatory)][string]$BaseUrl,
        [Parameter(Mandatory)][int]$FailureSeconds,
        [Parameter(Mandatory)][int]$RecoverySeconds,
        [double]$RequestsPerSecond = 5,
        [int]$Sockets = 0,
        [scriptblock]$Before,
        [scriptblock]$Observe,
        [scriptblock]$After
    )

    $BaseUrl = $BaseUrl.TrimEnd("/")
    $containers = Assert-LocalStack $BaseUrl
    $target = $containers[$Service]
    Confirm-Drill $Title "$Action '$Service'"

    $context = [pscustomobject]@{
        Containers  = $containers
        # Shorter than nginx's timeout of 60 s, so a hanging request is a timeout here.
        Client      = New-Object DocuVaultDrills.Client($BaseUrl, 20)
        Settings    = Get-AppSettings $containers.api
        Events      = New-Object "System.Collections.Generic.List[object]"
        Round       = 0
        Observe     = $null
        Data        = @{}  # for Before, Observe and After
        InjectedAt  = $null
        RestoredAt  = $null
        RecoveredAt = $null
        Notes       = @()
    }
    $started = Get-Date
    $outcome = "interrupted"
    $isRestored = $true
    try {
        Add-Event $context "Preparing users and documents"
        Add-People $context
        $context.Client.StartLoad($RequestsPerSecond)
        for ($i = 1; $i -le $Sockets; $i++) { $context.Client.StartSocket($i) }
        Add-Event $context "Load started: $RequestsPerSecond requests per second"
        Watch-App $context 20
        if ($Before) { & $Before $context }

        $context.Observe = $Observe
        $isRestored = $false  # from now on, "finally" has something to do
        $context.InjectedAt = Get-Date
        Add-Event $context "FAILURE: $Action $Service"
        if ($Action -eq "stop") { $null = Invoke-Docker "stop -t 30 $target" }
        else { $null = Invoke-Docker "$Action $target" }
        Add-Event $context "Docker is done"
        if ($Action -ne "restart") { Watch-App $context $FailureSeconds }

        $context.RestoredAt = Get-Date
        if ($Action -ne "restart") { Add-Event $context "Repairing $Service" }
        Restore-Container $target
        $isRestored = $true

        $since = $context.RestoredAt
        Watch-App $context $RecoverySeconds { $null -ne (Find-GoodRound $context $since) }
        $context.Observe = $null
        $context.RecoveredAt = Find-GoodRound $context $since
        if ($context.RecoveredAt) { Add-Event $context "Everything works again" }
        else { Add-Event $context "NOT everything works after $RecoverySeconds seconds" }
        Watch-App $context 15

        $context.Client.StopLoad()
        if ($After) { $context.Notes = @(& $After $context) }
        $context.Client.WaitForAnswers(25)
        $outcome = if ($context.RecoveredAt) { "recovered" } else { "did not recover in time" }
    } finally {
        # Also after Ctrl+C. Repairing comes first.
        $restoreError = $null
        if (-not $isRestored) {
            try { Restore-Container $target } catch { $restoreError = $_.Exception.Message }
        }
        $context.Client.StopLoad()
        if ($restoreError) {
            Write-Host "COULD NOT REPAIR ${Service}: $restoreError" -ForegroundColor Red
            Write-Host "Try: docker unpause $target; docker start $target" -ForegroundColor Red
        } elseif (-not $isRestored) {
            Write-Host "Interrupted. $Service is running again." -ForegroundColor Yellow
        }
        try {
            $file = Write-Report $context $Name $Title $Service $Action $Expected $started $outcome
            Write-Host "Report: $file" -ForegroundColor Cyan
        } catch {
            Write-Host "Could not write the report: $($_.Exception.Message)" -ForegroundColor Red
        }
    }
}

# Only settings that are no secrets
function Get-AppSettings([string]$Api) {
    $names = "REDIS_SOCKET_TIMEOUT_SECONDS", "REDIS_BREAKER_FAILURE_THRESHOLD", "REDIS_BREAKER_OPEN_SECONDS",
        "DB_POOL_TIMEOUT_SECONDS", "DB_CONNECT_TIMEOUT_SECONDS", "DB_PING_TIMEOUT_SECONDS",
        "DB_STATEMENT_TIMEOUT_MS", "MAX_CONCURRENT_REQUESTS", "REQUEST_QUEUE_TIMEOUT_SECONDS",
        "CELERY_BROKER_TIMEOUT_SECONDS", "S3_CONNECT_TIMEOUT_SECONDS",
        "S3_READ_TIMEOUT_SECONDS", "SWEEPER_INTERVAL_SECONDS", "DOCUMENT_STUCK_SECONDS",
        "DOCUMENT_QUEUE_WAIT_SECONDS"
    $list = ($names | ForEach-Object { "'$_'" }) -join ","
    $python = "from app.core.config import settings; [print(n, getattr(settings, n)) for n in [$list]]"
    $result = [ordered]@{}
    foreach ($line in (Invoke-Docker "exec $Api python -c `"$python`"") -split "\r?\n") {
        $name, $value = $line -split " ", 2
        $result[$name] = [double]::Parse($value, [cultureinfo]::InvariantCulture)
    }
    return $result
}

# --- The report ---

function Format-Number([double]$Value, [string]$Format = "0") {
    return $Value.ToString($Format, [cultureinfo]::InvariantCulture)
}

function Get-Percentile([double[]]$Sorted, [double]$Share) {
    return $Sorted[[math]::Max(0, [math]::Ceiling($Sorted.Count * $Share) - 1)]
}

function Get-StatusText($Sample) {
    if ($Sample.Status -eq 0) { return $Sample.Detail }
    return "$($Sample.Status)"
}

function Get-Phase($Context, [datetime]$Time) {
    if (-not $Context.InjectedAt -or $Time -lt $Context.InjectedAt) { return "1 before" }
    if (-not $Context.RestoredAt -or $Time -lt $Context.RestoredAt) { return "2 failure" }
    return "3 repaired"
}

function Write-Report($Context, $Name, $Title, $Service, $Action, $Expected, [datetime]$Started, $Outcome) {
    $samples = @($Context.Client.Samples.ToArray() | Sort-Object Start)
    $lines = New-Object "System.Collections.Generic.List[string]"
    $add = { param([string]$text = "") $lines.Add($text) }

    & $add "# $Title"
    & $add
    & $add "- Drill: ``$Name`` ($Action ``$Service``)"
    & $add "- Started: $($Started.ToString('yyyy-MM-dd HH:mm:ss'))"
    & $add "- Outcome: **$Outcome**"
    if ($Context.RecoveredAt) {
        $from = if ($Action -eq "restart") { $Context.InjectedAt } else { $Context.RestoredAt }
        $seconds = Format-Number ($Context.RecoveredAt - $from).TotalSeconds "0.0"
        $what = if ($Action -eq "restart") { "from the start of the restart" } else { "from the repair" }
        & $add "- Time to recovery: **$seconds s** $what until everything worked (checked every 5 s)"
    }
    if ($Context.InjectedAt) {
        $bad = @($samples | Where-Object { $_.Start -ge $Context.InjectedAt -and ($_.Status -eq 0 -or $_.Status -ge 500) })
        if ($bad.Count) {
            $first = Format-Number ($bad[0].Start - $Context.InjectedAt).TotalSeconds "0.0"
            $last = Format-Number ($bad[-1].Start - $Context.InjectedAt).TotalSeconds "0.0"
            & $add "- Failed requests (5xx or no answer): $($bad.Count), sent $first s to $last s after the failure"
        } else {
            & $add "- Failed requests (5xx or no answer): none"
        }
    }

    & $add
    & $add "## Expected"
    & $add
    foreach ($line in $Expected) { & $add "- $line" }

    if ($Context.Notes) {
        & $add
        & $add "## Also measured"
        & $add
        foreach ($line in $Context.Notes) { & $add "- $line" }
    }

    & $add
    & $add "## Requests"
    & $add
    & $add "Load and probes. ``timeout`` means no answer within 20 s."
    & $add
    & $add "| Phase | Request | Number | Results | p50 ms | p95 ms | Max ms |"
    & $add "| --- | --- | --- | --- | --- | --- | --- |"
    $groups = $samples | Group-Object { "$(Get-Phase $Context $_.Start)|$($_.Name)" } | Sort-Object Name
    foreach ($group in $groups) {
        $phase, $request = $group.Name -split "\|"
        $results = ($group.Group | Group-Object { Get-StatusText $_ } | Sort-Object Name |
            ForEach-Object { "$($_.Name): $($_.Count)" }) -join ", "
        $times = [double[]]@($group.Group | ForEach-Object { $_.Ms } | Sort-Object)
        & $add ("| $($phase.Substring(2)) | $request | $($group.Count) | $results " +
            "| $(Format-Number (Get-Percentile $times 0.5)) | $(Format-Number (Get-Percentile $times 0.95)) " +
            "| $(Format-Number $times[-1]) |")
    }

    & $add
    & $add "## Events"
    & $add
    & $add "| Time | Event |"
    & $add "| --- | --- |"
    foreach ($entry in @($Context.Events.ToArray() + $Context.Client.SocketEvents.ToArray() | Sort-Object Time)) {
        & $add "| $($entry.Time.ToString('HH:mm:ss')) | $($entry.Text) |"
    }

    & $add
    & $add "## Probes"
    & $add
    & $add "| Time | Phase | $($ProbeNames -join ' | ') |"
    & $add "| --- | --- |$(' --- |' * $ProbeNames.Count)"
    foreach ($round in @($samples | Where-Object { $_.Source -eq "probe" } | Group-Object Round | Sort-Object { [int]$_.Name })) {
        $cells = foreach ($probe in $ProbeNames) {
            $sample = $round.Group | Where-Object { $_.Name -eq $probe } | Select-Object -First 1
            if (-not $sample) { "-"; continue }
            $text = "$(Get-StatusText $sample), $(Format-Number $sample.Ms) ms"
            if ($sample.Status -ne 0 -and $sample.Detail -and $probe -ne "health") { $text += " ($($sample.Detail))" }
            $text
        }
        $time = $round.Group[0].Start
        & $add "| $($time.ToString('HH:mm:ss')) | $((Get-Phase $Context $time).Substring(2)) | $($cells -join ' | ') |"
    }

    & $add
    & $add "## Settings"
    & $add
    # Not $name: that's the same variable as $Name.
    foreach ($setting in $Context.Settings.Keys) { & $add "- ``$setting``: $(Format-Number $Context.Settings[$setting] '0.###')" }

    $null = [System.IO.Directory]::CreateDirectory($ResultsFolder)
    $file = Join-Path $ResultsFolder "$Name-$($Started.ToString('yyyyMMdd-HHmmss')).md"
    [System.IO.File]::WriteAllText($file, ($lines -join "`n") + "`n")
    return $file
}

Export-ModuleMember -Function Invoke-Drill, Add-Event, Get-QueueLength, Get-DocumentStatuses,
    Wait-ForDocuments, Measure-LogLines, Invoke-Sql, Invoke-Limited, Join-Ids
