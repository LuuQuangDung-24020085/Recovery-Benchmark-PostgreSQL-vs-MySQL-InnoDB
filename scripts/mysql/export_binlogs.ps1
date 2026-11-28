[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string[]]$FileName,
    [string]$ContainerName = "mysql-db",
    [string]$OutputDirectory = ".\backups\mysql\binlogs"
)

$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null

foreach ($name in $FileName) {
    if ($name -notmatch '^binlog\.\d+$') {
        throw "Refusing unexpected binary-log filename: $name"
    }

    $destination = Join-Path $OutputDirectory $name
    docker cp "${ContainerName}:/var/lib/mysql/$name" $destination
    if ($LASTEXITCODE -ne 0) {
        throw "Could not copy $name. Confirm it appears in SHOW BINARY LOGS."
    }
    Write-Host "Copied $name -> $destination" -ForegroundColor Green
}
