# Integration Automation Platform

An AI-assisted, human-controlled engineering platform that compares third-party REST/JSON API documentation with an existing PHP codebase. It produces a Service Specification, Capability Map, Gap Matrix and evidence-aware implementation plan. A human approves the plan and separately authorizes isolated Git changes. Validation results and delivery artifacts retain their commit and audit provenance.

The platform backend runs on Python and FastAPI. PHP analysis and validation run in Docker. The default AI provider is the offline mock.

## Update an original Laravel project

In Plan Review, use **Generate a focused plan with an existing PHP test** when you know the exact requirement and PHPUnit method. Review the plan, authorize a separate execution, and validate the isolated changes before preparing the delivery.

Uploading a folder gives the platform a snapshot for analysis. When accepting a delivery, choose the original project folder in a browser that supports writable folder selection, grant write access, and select **Accept and update original project**. The platform checks the selected folder's Composer manifest and affected file hashes before writing files from the accepted commit. Wait for the local update confirmation, then refresh the running Laravel app.

If you explicitly choose **Accept only**, the delivery is recorded and you can select the folder later from the accepted delivery. If an update is interrupted, reopen the delivery in the same browser and grant folder access again if prompted.

This workflow updates existing PHP files. It does not create files, edit migrations, run commands in the project, or update application data. If a file changed locally, resolve the conflict first. If a write is interrupted, reopen the accepted delivery and select the same folder to resume. The browser retains recovery data until the update completes. Use the saved diff for deliveries that fall outside these limits.

## Documentation

- [Architecture](docs/architecture.md)
- [Security Model](docs/security-model.md)
- [Backend API Contracts](docs/api-contracts.md)
- [Decisions & Assumptions Log](docs/decisions.md)
- [Project Progress & Roadmap](docs/PROJECT_PROGRESS.md)

## Project closure and handover

Start with the [handover index](docs/project-closure/README.md) for the verified Phase 8.2 checkpoint and role-specific reading paths.

- [Executive summary](docs/project-closure/01-executive-summary.md), [system architecture](docs/project-closure/02-system-architecture.md), and [project milestones](docs/project-closure/10-project-milestones.md)
- [Complete workflow](docs/project-closure/03-complete-workflow.md), [technical handover](docs/project-closure/04-technical-handover.md), and [installation and operations](docs/project-closure/05-installation-and-operations.md)
- [Demonstration runbook](docs/project-closure/06-demonstration-runbook.md), [verification and benchmarks](docs/project-closure/07-verification-and-benchmarks.md), [security and safety](docs/project-closure/08-security-and-safety.md), and [known limitations](docs/project-closure/09-known-limitations.md)

## Installing from a fresh clone

Start with the [Windows installation and first report walkthrough](docs/fresh-install.md).
It includes a new database, a private login and a reproducible offline case.
Saved workspaces and accounts belong to their original installation.

## Prerequisites

- **Python 3.12** (use `py -3.12` on Windows when another Python version is default)
- **Node.js 22.13+ or 24 LTS and npm** (use `npm.cmd` in Windows PowerShell if script execution policy blocks `npm.ps1`)
- **Git** (verified `2.56.1`)
- **Docker Desktop & Docker Compose** (verified `29.10.1` / `v5.8.1`)

## Local Setup

### 1. Environment Variables & Local PostgreSQL

For a new development instance, first verify that the Compose project name and port are unused. Existing installations should keep their current settings.

```powershell
py -3.12 scripts/init_dev.py --project iapdev --db-port 5432
docker compose up -d --wait postgres
docker compose ps
```

Build the PHP images from the repository root before running PHP analysis or execution validation.

```powershell
docker build -t iap-php-ast-parser:1.4.1 docker/php-ast-parser
docker build -t iap-php-exec-sandbox:1.1.4 docker/php-exec-sandbox
docker build -t iap-php-exec-sandbox:1.1.1 -f docker/php-exec-sandbox/unscoped/Dockerfile docker/php-exec-sandbox
```

### 2. Backend (Python 3.12) & Migrations

```powershell
py -3.12 -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install --upgrade pip
backend\.venv\Scripts\python.exe -m pip install -e "backend[dev]"
```

Run migrations, optional dev-only seed (`APP_ENV=development` only), and backend verification checks from `backend/`:

```powershell
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\python.exe ..\scripts\seed_private.py
.\.venv\Scripts\alembic.exe current
.\.venv\Scripts\ruff.exe check app tests alembic
.\.venv\Scripts\mypy.exe app tests
.\.venv\Scripts\bandit.exe -r app -c pyproject.toml
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\pip-audit.exe --local
```

Start the API server and the worker in separate terminals from `backend/`:

```powershell
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000
.\.venv\Scripts\python.exe -m app.worker
```

### 3. Frontend (React + TypeScript + Vite)

Run from `frontend/` (Vite proxies `/api` to `http://127.0.0.1:8000`):

```powershell
npm.cmd ci
npm.cmd run typecheck
npm.cmd run lint
npm.cmd test
npm.cmd run build
npm.cmd run dev
```

Run Playwright end-to-end tests against an isolated `iap_test_db` backend and `ExecutionWorker`:

```powershell
.\node_modules\.bin\playwright.cmd install chromium
npm.cmd run e2e
```

### 4. Database Backup & Restore Verification

Run from the repository root while `iap-postgres` is running:

```powershell
.\scripts\backup_db.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\verify_db_backup_restore.ps1
```

### 5. Automated CI Checks

GitHub Actions workflow [ci.yml](.github/workflows/ci.yml) runs backend (`ruff`, `mypy`, `bandit`, `pip-audit`, `alembic upgrade head`/`check`, `pytest`) and frontend (`typecheck`, `lint`, `vitest`, `vite build`, `npm audit`, and Playwright E2E) checks against PostgreSQL 16 on pushes and pull requests.
