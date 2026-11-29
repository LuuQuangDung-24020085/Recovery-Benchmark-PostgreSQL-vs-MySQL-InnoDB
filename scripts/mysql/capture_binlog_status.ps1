[CmdletBinding()]
param(
    [string]$ContainerName = "mysql-db",
    [string]$OutputDirectory = ".\experiments\pitr\mysql"
)

$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$outFile = Join-Path $OutputDirectory "binlog-status-$stamp.txt"

$cmd = 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" -e "SHOW BINARY LOG STATUS; SHOW BINARY LOGS;"'
docker exec $ContainerName sh -c $cmd | Tee-Object -FilePath $outFile
if ($LASTEXITCODE -ne 0) { throw "Could not capture binary-log status." }

Write-Host "Saved binary-log status: $outFile" -ForegroundColor Green
Write-Host "For PITR, record File and Position immediately BEFORE the intentional DELETE transaction."
