[CmdletBinding()]
param(
    [string]$ContainerName = "mysql-db",
    [string]$DatabaseName = "benchbase",
    [string]$OutputDirectory = ".\backups\mysql"
)

$ErrorActionPreference = "Stop"

if ($DatabaseName -notmatch '^[A-Za-z0-9_]+$') {
    throw "DatabaseName must contain only letters, numbers and underscores."
}

$resolvedOutput = [System.IO.Path]::GetFullPath($OutputDirectory)
New-Item -ItemType Directory -Force -Path $resolvedOutput | Out-Null

$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$fileName = "smallbank-full-$stamp.sql"
$containerFile = "/tmp/$fileName"
$hostFile = Join-Path $resolvedOutput $fileName

# Execute mysqldump inside the container so PowerShell does not re-encode stdout.
# --flush-logs rotates the binlog; --source-data=2 records the exact starting coordinate.
$dumpCommand = "mysqldump -uroot -p`"`$MYSQL_ROOT_PASSWORD`" --single-transaction --flush-logs --source-data=2 --routines --triggers --events --hex-blob --databases $DatabaseName > $containerFile"
docker exec $ContainerName sh -c $dumpCommand
if ($LASTEXITCODE -ne 0) { throw "mysqldump failed. No backup should be treated as valid." }

docker cp "${ContainerName}:$containerFile" $hostFile
if ($LASTEXITCODE -ne 0) { throw "Could not copy the dump from the container to the host." }

$info = Get-Item $hostFile
if ($info.Length -lt 100) { throw "Backup file is unexpectedly small; inspect it before use." }

$coordinate = Select-String -Path $hostFile -Pattern "SOURCE_LOG_FILE='([^']+)'\s*,\s*SOURCE_LOG_POS=(\d+)" -AllMatches |
    Select-Object -First 1

$metadataFile = Join-Path $resolvedOutput "backup-$stamp-metadata.txt"
@(
    "created_local=$((Get-Date).ToString('o'))"
    "container=$ContainerName"
    "database=$DatabaseName"
    "backup_file=$fileName"
    "backup_bytes=$($info.Length)"
    if ($coordinate -and $coordinate.Matches.Count -gt 0) {
        "source_log_file=$($coordinate.Matches[0].Groups[1].Value)"
        "source_log_pos=$($coordinate.Matches[0].Groups[2].Value)"
    } else {
        "source_log_file=NOT_PARSED_CHECK_DUMP_HEADER"
        "source_log_pos=NOT_PARSED_CHECK_DUMP_HEADER"
    }
) | Set-Content -Path $metadataFile -Encoding UTF8

docker exec $ContainerName rm -f $containerFile | Out-Null

Write-Host "Backup created: $hostFile" -ForegroundColor Green
Write-Host "Metadata:       $metadataFile"
if ($coordinate) {
    Write-Host "Binary-log coordinate was parsed from the dump header." -ForegroundColor Green
} else {
    Write-Warning "Could not parse SOURCE_LOG_FILE/SOURCE_LOG_POS automatically. Inspect the dump header manually."
}
