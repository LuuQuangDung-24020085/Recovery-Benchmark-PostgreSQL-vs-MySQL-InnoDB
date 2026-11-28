[CmdletBinding()]
param(
    [string]$ContainerName = "mysql-db",
    [string]$OutputDirectory = ".\experiments\crash-recovery\mysql",
    [int]$TimeoutSeconds = 180,
    [switch]$ConfirmCrash
)

$ErrorActionPreference = "Stop"

if (-not $ConfirmCrash) {
    throw "This script forcibly terminates MySQL. Re-run with -ConfirmCrash only on the disposable lab database, while BenchBase is running in another terminal."
}

New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$start = Get-Date
$startUtc = $start.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
$watch = [System.Diagnostics.Stopwatch]::StartNew()

Write-Host "Fault injection start: $($start.ToString('o'))"
docker kill --signal=KILL $ContainerName
if ($LASTEXITCODE -ne 0) { throw "docker kill failed; no recovery timing was recorded." }

docker start $ContainerName
if ($LASTEXITCODE -ne 0) { throw "docker start failed." }

$ready = $false
$lastProbe = ""
$pingCmd = 'mysqladmin ping -h 127.0.0.1 -uroot -p"$MYSQL_ROOT_PASSWORD" --silent'
$probeCmd = 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" -Nse "SELECT 1"'

while ($watch.Elapsed.TotalSeconds -lt $TimeoutSeconds) {
    docker exec $ContainerName sh -c $pingCmd *> $null
    if ($LASTEXITCODE -eq 0) {
        $lastProbe = docker exec $ContainerName sh -c $probeCmd 2>&1
        if ($LASTEXITCODE -eq 0 -and (($lastProbe -join "").Trim() -eq "1")) {
            $ready = $true
            break
        }
    }
    Start-Sleep -Seconds 1
}

$watch.Stop()
$end = Get-Date
$endUtc = $end.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")

$record = [pscustomobject]@{
    container = $ContainerName
    fault_start_local = $start.ToString("o")
    fault_start_utc = $startUtc
    successful_probe_local = $end.ToString("o")
    successful_probe_utc = $endUtc
    rto_seconds = [math]::Round($watch.Elapsed.TotalSeconds, 3)
    successful_probe = $ready
    probe_result = ($lastProbe -join " ").Trim()
}
$csv = Join-Path $OutputDirectory "crash-$stamp.csv"
$record | Export-Csv -NoTypeInformation -Encoding UTF8 -Path $csv

$logFile = Join-Path $OutputDirectory "docker-log-$stamp.txt"
docker logs --since $startUtc $ContainerName 2>&1 | Set-Content -Path $logFile -Encoding UTF8

Write-Host "Saved result: $csv"
Write-Host "Saved Docker log: $logFile"
if (-not $ready) {
    throw "MySQL did not pass SELECT 1 within $TimeoutSeconds seconds. Inspect Docker log: $logFile"
}
Write-Host "PASS: successful SELECT 1. Measured RTO = $($record.rto_seconds) seconds." -ForegroundColor Green
Write-Warning "This test measures RTO. It does not establish exact RPO or the fate of transactions whose client outcome was UNKNOWN."
