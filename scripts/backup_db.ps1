param(
    [string]$ContainerName = "iap-postgres",
    [string]$DbUser = "iap_migrator",
    [string]$Database = "iap_db",
    [string]$OutputDir = "backups"
)

$ErrorActionPreference = "Stop"

New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
$dumpFile = Join-Path $OutputDir "$Database-$timestamp.dump"

Write-Output "Creating custom-format PostgreSQL backup of '$Database' -> $dumpFile ..."
& docker exec $ContainerName pg_dump -U $DbUser -d $Database --format=custom --file=/tmp/iap_backup.dump
if ($LASTEXITCODE -ne 0) {
    throw "pg_dump failed with exit code $LASTEXITCODE"
}

& docker cp "${ContainerName}:/tmp/iap_backup.dump" $dumpFile
if ($LASTEXITCODE -ne 0) {
    throw "docker cp failed with exit code $LASTEXITCODE"
}

& docker exec $ContainerName rm -f /tmp/iap_backup.dump
Write-Output "Backup saved successfully: $dumpFile"
