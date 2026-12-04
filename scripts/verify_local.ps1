# scripts/verify_local.ps1
# Repeatable local runtime verification script for the Elo Matchmaking & Rating System
# Runs against a user-space PostgreSQL 16 cluster (port 5433) and Python 3.12 virtual environment.

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

$env:LC_MESSAGES = "C"
$env:PGCLIENTENCODING = "UTF8"
$env:PYTHONUTF8 = "1"

# Resolve PostgreSQL 16 binaries
$PgCandidates = @(
    "$ProjectRoot\.pgbin\pgsql\bin",
    "C:\Users\kuewa\.gemini\antigravity\scratch\.pgbin16\pgsql\bin",
    "C:\Program Files\PostgreSQL\16\bin"
)
$PgBin = $null
foreach ($candidate in $PgCandidates) {
    if (Test-Path "$candidate\psql.exe") {
        $PgBin = $candidate
        break
    }
}
if (-not $PgBin) {
    $psqlCmd = Get-Command psql.exe -ErrorAction SilentlyContinue
    if ($psqlCmd) {
        $PgBin = Split-Path -Parent $psqlCmd.Source
    } else {
        throw "PostgreSQL 16 binaries not found. Place EDB binaries in .pgbin\pgsql\bin or add psql to PATH."
    }
}

$PgPort = if ($env:PGPORT) { $env:PGPORT } else { "5433" }
$PgHost = if ($env:PGHOST) { $env:PGHOST } else { "127.0.0.1" }
$PgUser = if ($env:PGUSER) { $env:PGUSER } else { "postgres" }
$PgDb   = if ($env:PGDATABASE) { $env:PGDATABASE } else { "elo_matchmaking" }
$PgData = "$ProjectRoot\.pgdata"
$StartedCluster = $false

# 1. Initialize & start local PostgreSQL 16 cluster if not already accepting connections
if (-not (Test-Path "$PgData\PG_VERSION")) {
    Write-Host "[1/6] Initializing user-space PostgreSQL 16 cluster in .pgdata..."
    & "$PgBin\initdb.exe" -D $PgData -U $PgUser -A trust -E UTF8 --no-locale
}

& "$PgBin\pg_isready.exe" -h $PgHost -p $PgPort -U $PgUser | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host "[1/6] Starting PostgreSQL 16 on ${PgHost}:${PgPort}..."
    & "$PgBin\pg_ctl.exe" -D $PgData -l "$PgData\pg.log" -o "-p $PgPort -h $PgHost -c lc_messages=C" -w start
    $StartedCluster = $true
} else {
    Write-Host "[1/6] PostgreSQL 16 is already running on ${PgHost}:${PgPort}."
}

try {
    # 2. Recreate fresh target database
    Write-Host "[2/6] Recreating clean database '$PgDb'..."
    & "$PgBin\psql.exe" -h $PgHost -p $PgPort -U $PgUser -d postgres -v ON_ERROR_STOP=1 `
        -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$PgDb' AND pid <> pg_backend_pid();" `
        -c "DROP DATABASE IF EXISTS $PgDb;" `
        -c "CREATE DATABASE $PgDb;"

    # 3. Execute SQL DDL, seed data, and analytical/operational DML queries
    foreach ($sqlFile in @("sql\01_schema.sql", "sql\02_seed.sql", "sql\03_queries.sql")) {
        Write-Host "[3/6] Executing $sqlFile..."
        & "$PgBin\psql.exe" -h $PgHost -p $PgPort -U $PgUser -d $PgDb -v ON_ERROR_STOP=1 -f "$ProjectRoot\$sqlFile" | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw "SQL execution failed on $sqlFile (exit code $LASTEXITCODE)"
        }
    }

    # 4. Ensure Python 3.12 .venv and dependencies
    $VenvDir = "$ProjectRoot\.venv"
    if (-not (Test-Path "$VenvDir\Scripts\python.exe")) {
        Write-Host "[4/6] Creating Python 3.12 virtual environment (.venv)..."
        $PyExe = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
        if (-not (Test-Path $PyExe)) { $PyExe = "python" }
        & $PyExe -m venv $VenvDir
    }
    Write-Host "[4/6] Installing Python dependencies from requirements.txt..."
    & "$VenvDir\Scripts\pip.exe" install -r "$ProjectRoot\requirements.txt" -q

    # 5. Run pytest suite
    $env:DATABASE_URL = "postgresql://${PgUser}@${PgHost}:${PgPort}/${PgDb}"
    Write-Host "[5/6] Running pytest suite against $env:DATABASE_URL..."
    & "$VenvDir\Scripts\pytest.exe" -v
    if ($LASTEXITCODE -ne 0) {
        throw "pytest failed with exit code $LASTEXITCODE"
    }

    # 6. Run live CLI simulation
    Write-Host "[6/6] Running Elo simulation (python -m app.simulate)..."
    & "$VenvDir\Scripts\python.exe" -m app.simulate
    if ($LASTEXITCODE -ne 0) {
        throw "app.simulate failed with exit code $LASTEXITCODE"
    }

    Write-Host ""
    Write-Host "ALL VERIFICATION CHECKS PASSED." -ForegroundColor Green
}
finally {
    if ($StartedCluster) {
        Write-Host "Stopping self-started PostgreSQL 16 cluster..."
        & "$PgBin\pg_ctl.exe" -D $PgData -m fast stop
    }
}
