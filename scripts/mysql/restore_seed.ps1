[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$SeedBackupFile,
    [string]$ContainerName = "mysql-db",
    [string]$DatabaseName = "benchbase",
    [switch]$ConfirmReset
)

$ErrorActionPreference = "Stop"

if (-not $ConfirmReset) {
    throw "This drops and recreates the lab database '$DatabaseName'. Re-run with -ConfirmReset only after confirming this is the disposable benchmark database."
}
if ($DatabaseName -ne "benchbase") {
    throw "This guarded script is intentionally restricted to the BenchBase lab database 'benchbase'."
}
if (-not (Test-Path -LiteralPath $SeedBackupFile)) {
    throw "Seed backup file not found: $SeedBackupFile"
}

$backup = (Resolve-Path -LiteralPath $SeedBackupFile).Path
$containerFile = "/tmp/benchbase-seed-restore.sql"

docker cp $backup "${ContainerName}:$containerFile"
if ($LASTEXITCODE -ne 0) { throw "Could not copy seed backup into the MySQL container." }

$drop = 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" -e "DROP DATABASE IF EXISTS benchbase"'
docker exec $ContainerName sh -c $drop
if ($LASTEXITCODE -ne 0) { throw "Could not drop the lab database. Seed restore stopped." }

$restore = 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" < /tmp/benchbase-seed-restore.sql'
docker exec $ContainerName sh -c $restore
if ($LASTEXITCODE -ne 0) { throw "Seed import failed. Inspect MySQL logs before continuing." }

docker exec $ContainerName rm -f $containerFile | Out-Null
Write-Host "Seed database restored from: $backup" -ForegroundColor Green
Write-Warning "Run the SmallBank integrity verification SQL before starting the next benchmark."
