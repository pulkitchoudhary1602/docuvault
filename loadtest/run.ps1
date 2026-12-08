<#
.SYNOPSIS
Runs a load test against docker-compose.stack.yml. See README.md.

.EXAMPLE
.\loadtest\run.ps1 mixed
.\loadtest\run.ps1 search_cached -Vus 10 -Duration 1m -DocsPerUser 5
#>
param(
    [Parameter(Mandatory)]
    [ValidateSet("search_cached", "search_uncached", "list_documents", "upload_and_process", "mixed")]
    [string]$Scenario,
    [int]$Vus,
    [string]$Duration,
    [string]$Ramp,
    [string]$Warmup,
    [int]$Users,
    [int]$DocsPerUser,
    # Any other setting, like @{ MAX_P95_MS = 300 }
    [hashtable]$Settings = @{}
)

$ErrorActionPreference = "Stop"

# --- Is the app running? ---

$services = "postgres", "redis", "rustfs", "api", "worker", "beat", "web"
foreach ($service in $services) {
    $status = docker ps --filter "label=com.docker.compose.project=docuvault-stack" `
        --filter "label=com.docker.compose.service=$service" --format "{{.Status}}"
    if ($LASTEXITCODE -ne 0) { throw "Docker isn't running." }
    if (-not $status) {
        throw "$service isn't running. Start it: docker compose -f docker-compose.stack.yml up -d"
    }
    if ("$status" -notmatch "\(healthy\)") { throw "$service isn't healthy (yet): $status" }
}
try {
    $ready = Invoke-RestMethod "http://127.0.0.1:8080/api/health/ready" -TimeoutSec 10
} catch {
    throw "The app isn't ready: $($_.Exception.Message)"
}
if ($ready.status -ne "ok") { throw "The app isn't ready: $($ready.status)" }

# --- Run the test ---

$results = Join-Path $PSScriptRoot "results"
New-Item -ItemType Directory -Force $results | Out-Null

$variables = @{} + $Settings
if ($Vus) { $variables.VUS = $Vus }
if ($Duration) { $variables.DURATION = $Duration }
if ($Ramp) { $variables.RAMP = $Ramp }
if ($Warmup) { $variables.WARMUP = $Warmup }
if ($Users) { $variables.USERS = $Users }
if ($DocsPerUser) { $variables.DOCS_PER_USER = $DocsPerUser }
$options = @()
foreach ($name in $variables.Keys) { $options += "-e", "$name=$($variables[$name])" }

Write-Host "Watch it in Grafana: http://localhost:3001 > Dashboards > DocuVault Overview" -ForegroundColor Cyan
Write-Host "Creating users and documents comes first, and takes a few minutes."
$start = Get-Date
docker compose -f (Join-Path $PSScriptRoot "docker-compose.loadtest.yml") run --rm @options k6 run "/scripts/$Scenario.js"
$code = $LASTEXITCODE

# --- Show the result ---

Write-Host ""
$summary = Get-ChildItem $results -Filter "$Scenario-*.json" |
    Where-Object { $_.LastWriteTime -ge $start } |
    Sort-Object LastWriteTime |
    Select-Object -Last 1
if ($summary) { Write-Host "Summary: $($summary.FullName)" }
else { Write-Warning "There is no summary." }
if ($code -eq 99) { Write-Warning "Some limits were exceeded, see failed_thresholds in the summary." }
elseif ($code -ne 0) { Write-Warning "k6 failed (code $code)." }
Write-Host "Don't forget to look at the dashboard: http://localhost:3001" -ForegroundColor Cyan
exit $code
