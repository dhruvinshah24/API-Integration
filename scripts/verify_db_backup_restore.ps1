param(
    [string]$ContainerName = "iap-postgres",
    [string]$DbUser = "iap_migrator",
    [string]$SourceDb = "iap_db",
    [string]$VerifyDb = "iap_restore_verify"
)

$ErrorActionPreference = "Stop"

if ($VerifyDb -notmatch '^[a-z][a-z0-9_]*$') {
    throw "Invalid target verification database name: $VerifyDb"
}
if ($VerifyDb -eq $SourceDb -or $VerifyDb -eq "iap_db") {
    throw "VerifyDb must be an isolated scratch database, never the working database."
}

$tmpDumpInContainer = "/tmp/iap_verify_restore.dump"

function Invoke-Psql([string]$DatabaseName, [string]$Sql) {
    $result = & docker exec $ContainerName psql -U $DbUser -d $DatabaseName -t -A -v ON_ERROR_STOP=1 -c $Sql
    if ($LASTEXITCODE -ne 0) {
        throw "psql failed on database '$DatabaseName' with exit code $LASTEXITCODE"
    }
    return ($result | Out-String).Trim()
}

try {
    Write-Output "1. Dumping source database '$SourceDb' inside '$ContainerName'..."
    & docker exec $ContainerName pg_dump -U $DbUser -d $SourceDb --format=custom --file=$tmpDumpInContainer
    if ($LASTEXITCODE -ne 0) {
        throw "pg_dump failed with exit code $LASTEXITCODE"
    }

    Write-Output "2. Recreating isolated verification database '$VerifyDb'..."
    Invoke-Psql "postgres" "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$VerifyDb' AND pid <> pg_backend_pid();" | Out-Null
    Invoke-Psql "postgres" "DROP DATABASE IF EXISTS $VerifyDb;" | Out-Null
    Invoke-Psql "postgres" "CREATE DATABASE $VerifyDb OWNER $DbUser;" | Out-Null
    Invoke-Psql $VerifyDb "REVOKE CREATE ON SCHEMA public FROM PUBLIC; GRANT USAGE ON SCHEMA public TO iap_app;" | Out-Null

    Write-Output "3. Restoring dump into '$VerifyDb' via pg_restore..."
    & docker exec $ContainerName pg_restore -U $DbUser -d $VerifyDb --no-owner --exit-on-error $tmpDumpInContainer
    if ($LASTEXITCODE -ne 0) {
        throw "pg_restore failed with exit code $LASTEXITCODE"
    }

    Write-Output "4. Verifying restored Alembic version, table counts, and audit_events grants..."
    $srcVersion = Invoke-Psql $SourceDb "SELECT version_num FROM alembic_version;"
    $dstVersion = Invoke-Psql $VerifyDb "SELECT version_num FROM alembic_version;"
    if ($srcVersion -ne $dstVersion -or [string]::IsNullOrWhiteSpace($dstVersion)) {
        throw "Alembic version mismatch: source='$srcVersion' restored='$dstVersion'"
    }

    $tables = @("users", "workspaces", "workspace_members", "integration_cases", "jobs", "idempotency_keys", "audit_events")
    foreach ($tbl in $tables) {
        $srcCount = Invoke-Psql $SourceDb "SELECT COUNT(*) FROM $tbl;"
        $dstCount = Invoke-Psql $VerifyDb "SELECT COUNT(*) FROM $tbl;"
        if ($srcCount -ne $dstCount) {
            throw "Row count mismatch on '$tbl': source=$srcCount restored=$dstCount"
        }
        Write-Output "   - $tbl : $dstCount rows verified"
    }

    $auditGrants = Invoke-Psql $VerifyDb "SELECT string_agg(privilege_type, ',' ORDER BY privilege_type) FROM information_schema.role_table_grants WHERE grantee = 'iap_app' AND table_name = 'audit_events';"
    if ($auditGrants -ne "INSERT,SELECT") {
        throw "Unexpected iap_app grants on restored audit_events: '$auditGrants' (expected 'INSERT,SELECT')"
    }

    Write-Output "SUCCESS: Backup & restore verification passed (alembic=$dstVersion, audit_events grants=$auditGrants)."
}
finally {
    Write-Output "5. Cleaning up temporary dump and verification database '$VerifyDb'..."
    & docker exec $ContainerName rm -f $tmpDumpInContainer 2>$null | Out-Null
    & docker exec $ContainerName psql -U $DbUser -d postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS $VerifyDb;" 2>$null | Out-Null
}
