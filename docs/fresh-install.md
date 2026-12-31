# First installation on Windows

Use this guide for a **new clone**. It replaces the prepared workstation steps in the handbook. You need Git, Python 3.12, Node.js 22.13+ or 24 LTS with npm, and Docker Desktop running Linux containers with Compose v2 or newer. Allow internet access to download dependencies and build the images. Planning uses the mock provider. No paid key, personal upload, saved account, or existing database is needed.

## 1. Start in PowerShell

```powershell
git clone https://github.com/dhruvinshah24/API-Integration.git
Set-Location API-Integration
py -3.12 --version
node --version
npm.cmd --version
docker version
docker compose version
docker ps -a --format "{{.Names}}  {{.Ports}}"
docker volume ls
```

Start in a new terminal with no inherited project credentials or database settings. Check for conflicts without printing any values.

```powershell
Get-ChildItem Env: | Where-Object Name -Match '^(COMPOSE_|POSTGRES_|IAP_|AI_|PHP_AST_|STORAGE_ROOT|JWT_|(TEST_)?(MIGRATION_)?DATABASE_URL)' | Select-Object Name
```

If a name is listed, use a clean shell or a separate account before continuing. Use a free project name, such as `iapdev`, and an unused database port. If `iapdev-postgres` or `iapdev_postgres_data` already exists, choose a different **new** project name. Ports 8000 and 5173 should be free. Stop and investigate any failed command before continuing.

## 2. Set up local services

```powershell
py -3.12 scripts/init_dev.py --project iapdev --db-port 55487
docker compose config --quiet
docker compose up -d --wait postgres
docker compose ps
docker build -t iap-php-ast-parser:1.4.1 docker/php-ast-parser
docker build -t iap-php-exec-sandbox:1.1.4 docker/php-exec-sandbox
docker build -t iap-php-exec-sandbox:1.1.1 -f docker/php-exec-sandbox/unscoped/Dockerfile docker/php-exec-sandbox
```

The helper creates a private `.env` with random database passwords, a signing key, matching database URLs, absolute paths and mock planning. It refuses to replace an existing file. Keep it private. PostgreSQL should show **healthy**. Docker Desktop may ask to share the project's init or temporary analysis directory. Review the exact path before granting access. Both validation tags are required. Policy v5 uses 1.1.4 for scoped tests. The unscoped validator uses its original 1.1.1 build. The image tags are shared across installations on this Docker engine. Check them before building on a shared host.

## 3. Install and create your own login

```powershell
py -3.12 -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install --upgrade pip
backend\.venv\Scripts\python.exe -m pip install -e "backend[dev]"
backend\.venv\Scripts\python.exe -m pip check
Push-Location frontend
npm.cmd ci
Pop-Location
Push-Location backend
.\.venv\Scripts\alembic.exe upgrade head
.\.venv\Scripts\alembic.exe current
.\.venv\Scripts\python.exe ..\scripts\seed_private.py
Pop-Location
```

Use a new private password of at least 16 characters when prompted. This local demonstration seeds developer, viewer and administrator accounts with the same password. Keep the services on loopback. Do not use this setup for shared hosting. The seed helper refuses to change existing users. Sign in with **dev@local.dev** and your chosen password.

## 4. Run three terminals

Start each terminal at the cloned repository root. Leave each running.

**Terminal A — web API**

```powershell
Set-Location backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

**Terminal B — background worker**

```powershell
Set-Location backend
.\.venv\Scripts\python.exe -m app.worker
```

**Terminal C — browser app**

```powershell
Set-Location frontend
npm.cmd run dev
```

Open [API health](http://127.0.0.1:8000/api/v1/health), then [health through the frontend](http://127.0.0.1:5173/api/v1/health). Both should report OK. Open [Sign in](http://127.0.0.1:5173/login). Use **Development Workspace**. The original author's saved cases and the separate Credit Desk example are local to that workstation.

## 5. Generate your first two reports

1. Choose **New Integration**. Enter **DemoPay orders** and the goal **Connect a PHP application to a provider API.** Create the case.
2. In **Documentation & Spec**, select `demo/first-report/demopay.json`, upload it and run documentation analysis. Wait for success under Jobs.
3. In **PHP Repo & Code Map**, select **Select local folder**, choose only `demo/first-report/client`, upload and run PHP AST analysis. Wait for the worker to finish.
4. In **Gap Analysis**, run the comparison and download the Word report. Find `POST /v1/orders`. The sample client sends a customer ID and the specification calls for Bearer authentication.
5. In **Plan Review**, choose **Generate Integration Plan**. Wait for completion and download the implementation plan. Check the evidence and unresolved items. Stop before approval or execution. This fixture is a small PHP client for static analysis, with no live payment service.

The demo produces two Word downloads, `gap-analysis-v1.docx` and `implementation-plan-v1.docx`. The PDF reader extracts text and ruled tables directly with pdfminer.six. Scanned pages still need OCR or manual review. Check complex tables against their sources.

## 6. Stop and restart

Use Ctrl+C in each terminal once jobs finish. From the repository root run `docker compose stop postgres`. Leave the volume and .env in place. Next time use `docker compose start postgres` and repeat step 4 only.

If jobs stay queued, check the worker terminal. For parser errors check Docker access and image tags. A full browser refresh can require a new sign-in. For a password error after a second setup attempt, verify the project and volume identity. Never delete a volume to fix a login.

## Optional regression checks

Use a fresh Python virtual environment for releases. Updating an older environment in place can retain removed transitive dependencies such as Pillow. Run the following commands from the repository root. Only on a disposable test environment, verify both test URLs point to this installation's local `iap_test_db`. Tests reset that database. Stop the servers first and run the suites one at a time. Never target a shared instance.

```powershell
Push-Location backend
.\.venv\Scripts\ruff.exe check app tests alembic
.\.venv\Scripts\mypy.exe app tests
.\.venv\Scripts\bandit.exe -r app -c pyproject.toml
.\.venv\Scripts\pip-audit.exe --local
.\.venv\Scripts\python.exe -m pytest
Pop-Location
Push-Location frontend
npm.cmd audit
npm.cmd run typecheck
npm.cmd run lint
npm.cmd test
npm.cmd run build
npx.cmd playwright install chromium
npm.cmd run e2e
Pop-Location
```

Some browser scenarios require additional external fixtures or network access. The first-report exercise above uses only the bundled files.
