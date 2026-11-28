[CmdletBinding()]
param(
    [string]$ContainerName = "mysql-db"
)

$ErrorActionPreference = "Stop"

Write-Host "== Container status ==" -ForegroundColor Cyan
docker ps --filter "name=^/$ContainerName$"
if ($LASTEXITCODE -ne 0) { throw "Docker is not available or the container query failed." }

Write-Host "`n== MySQL readiness ==" -ForegroundColor Cyan
$ping = 'mysqladmin ping -h 127.0.0.1 -uroot -p"$MYSQL_ROOT_PASSWORD" --silent'
docker exec $ContainerName sh -c $ping
if ($LASTEXITCODE -ne 0) { throw "MySQL is not ready. Inspect: docker logs $ContainerName" }

Write-Host "`n== Version, engines and binary log ==" -ForegroundColor Cyan
$summary = 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" -e "SELECT VERSION(); SHOW ENGINES; SHOW BINARY LOG STATUS;"'
docker exec $ContainerName sh -c $summary
if ($LASTEXITCODE -ne 0) { throw "Could not query MySQL. Check credentials and server logs." }

Write-Host "`n== Required recovery variables ==" -ForegroundColor Cyan
$vars = 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" -e "SHOW VARIABLES" | grep -E "^(log_bin|binlog_format|binlog_row_image|binlog_expire_logs_seconds|innodb_flush_log_at_trx_commit|sync_binlog|innodb_doublewrite)[[:space:]]"'
docker exec $ContainerName sh -c $vars
if ($LASTEXITCODE -ne 0) { throw "Could not read MySQL recovery variables." }

Write-Host "`nPASS: MySQL responded. Confirm that log_bin=ON, ROW, FULL, 1, 1 and InnoDB doublewrite=ON in the output." -ForegroundColor Green
