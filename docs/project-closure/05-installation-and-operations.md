# Installation and operations

These procedures apply to the [closure checkpoint](README.md). Use Windows with Docker Desktop or a Linux Docker Engine with Compose. Linux-native filesystems are preferable for reproducing the PHP bind-mount tests. The verified release candidate used Debian 12, Python 3.12.16, PostgreSQL 16.16, Docker 29.10.1 and PHP 8.3.37. [Environment and evidence](07-verification-and-benchmarks.md)

## Prerequisites and fresh clone

Install Git, Python 3.12, Docker with Compose and Node.js with npm. The CI configuration specifies Node 22. The final local frontend checks ran on Node 26.14.0. PHP and Composer are supplied by the Docker image builds. Host PHP, Composer, or psql are optional when you use the containers for those tasks.

Clone your authorized repository remote into a new folder. Verify the checkpoint with `git rev-parse HEAD` before comparing results. From the repository root, use:

```powershell
Copy-Item .env.example .env
py -3.12 -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install -e "backend[dev]"
Set-Location frontend
npm.cmd ci
```

On Linux, use `cp .env.example .env` on a fresh clone, `python3.12 -m venv backend/.venv`, `backend/.venv/bin/python -m pip install -e 'backend[dev]'` and `npm ci` from `frontend/`. Leave existing environment files in place on previously configured checkouts.

## Configuration

Copy the structure of [.env.example](../../.env.example) and fill it with local settings. The values below are examples of purpose. Use locally generated credentials and keep `.env` outside Git. The settings loader reads the repository root and current directory environment files, with process environment variables taking precedence. [Settings source](../../backend/app/core/config.py)

| Names | Purpose |
| --- | --- |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_PORT`, `APP_DB_USER`, `APP_DB_PASSWORD`, `TEST_DB_NAME` | Compose initializes the owner and limited application role in a fresh volume. Keep the application role distinct. The template selects `iap_db` and `iap_test_db`. |
| `DATABASE_URL`, `MIGRATION_DATABASE_URL` | Runtime and schema-owner PostgreSQL URLs. Use `postgresql+psycopg://ROLE:LOCAL_PASSWORD@127.0.0.1:5432/DATABASE` with the appropriately scoped role. |
| `TEST_DATABASE_URL`, `TEST_MIGRATION_DATABASE_URL` | Explicit disposable application and migration DSNs ending in `/iap_test_db`. Test fixtures can migrate and clear the test schema. Verify host and database through both URLs before running them. |
| `APP_ENV`, `JWT_SECRET_KEY`, `CORS_ORIGINS` | Select the environment, keep the signing key local, and allow only your frontend origin. Staging and production require a strong non-default signing key. |
| `STORAGE_ROOT`, `PHP_AST_IMAGE`, `REPO_PARSE_TIMEOUT_SECONDS`, `PHP_VALIDATION_TIMEOUT_SECONDS` | Runtime storage, parser image and bounded timeouts. Use a consistent absolute storage root for API and worker across terminals. |
| `AI_PROVIDER`, `AI_MODEL`, `AI_ENDPOINT_URL`, `AI_ALLOWED_ENDPOINT_HOSTS`, `AI_API_KEY` | Keep the default `mock` for reproducible local work. For `httpx_openai_compatible`, configure a compatible endpoint, model and locally managed credential. `AI_ALLOWED_ENDPOINT_HOSTS` adds an optional explicit host restriction. |
| `AI_REVIEW_MAX_CALLS`, `AI_REVIEW_TOKEN_BUDGET`, `WORKER_POLL_INTERVAL_SECONDS`, `EXECUTION_WORKSPACE_RETENTION_SECONDS` | Optional review and worker tuning. Confirm retention deadlines before starting a worker against existing data. |
| `E2E_FRONTEND_PORT`, `E2E_BACKEND_PORT`, `E2E_PUBLIC_GITHUB`, `NORTHSTAR_LARAVEL_DEMO` | Optional browser-test ports and opt-ins. Provide a disposable Northstar Laravel demo root containing `laravel-app/` for the folder scenario. |

## Initialize database and images

From the repository root, run:

```sh
docker compose up -d postgres
docker compose ps
docker build -t iap-php-ast-parser:1.2.8 docker/php-ast-parser
docker build -t iap-php-exec-sandbox:1.1.4 docker/php-exec-sandbox
```

The PostgreSQL service uses `postgres:16-alpine`. [Compose configuration](../../docker-compose.yml) and the [initialization script](../../docker/postgres/init/01_init_roles_and_dbs.sh) create the test database and application grants on an empty volume. Compose binds PostgreSQL to loopback. The repository Compose service has a fixed local container name. Use a separate instance or host when another project already owns that name or port.

Default validation also requires sandbox `1.1.1`. Its image source is in the repository at `fe95a9c`. Build it from a separate archive of that revision. The following Bash commands work from the checkout root with a fresh temporary directory:

```bash
sandbox_context=$(mktemp -d)
git archive --format=tar -o "$sandbox_context/sandbox.tar" fe95a9c docker/php-exec-sandbox
tar -xf "$sandbox_context/sandbox.tar" -C "$sandbox_context"
docker build -t iap-php-exec-sandbox:1.1.1 "$sandbox_context/docker/php-exec-sandbox"
```

In PowerShell, create a new directory under `$env:TEMP`, use it as the same archive and extraction destination with `git archive` and `tar.exe`, then build its `docker/php-exec-sandbox` subdirectory. Both sandbox tags are selected by the [validation runner](../../backend/app/services/php_validation_sandbox.py).

Activate the backend environment and work from `backend/`. On Windows use `.\.venv\Scripts\Activate.ps1` if shell policy allows or call `.\.venv\Scripts\python.exe` directly. On Linux use `source .venv/bin/activate`.

```sh
python -m alembic upgrade head
python -m alembic current
python -m alembic check
```

Expected revision is [a8425db71c29](../../backend/alembic/versions/a8425db71c29_repository_folder_upload.py). Optional seed for a fresh disposable development database is `python -m app.db.seed`. Set `DEV_SEED_PASSWORD` to a locally chosen value before seeding. For existing databases, verify the migration target, create a backup and rehearse restoration to a separate instance before upgrading. Use the repository [backup script](../../scripts/backup_db.ps1) and [restore verification script](../../scripts/verify_db_backup_restore.ps1) with the local PostgreSQL topology documented in the [root README](../../README.md).

## Start and check the services

Run these in separate terminals from `backend/` with the same environment and storage:

```sh
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

```sh
python -m app.worker
```

From `frontend/`, run `npm run dev` or `npm.cmd run dev` on Windows. Vite defaults to `http://127.0.0.1:5173` and proxies API requests to port 8000. Check `http://127.0.0.1:8000/api/v1/health` for HTTP 200 and `database: ok`. Confirm that the worker logs its registered handlers and that queued jobs advance in the UI. [Worker startup](../../backend/app/worker/__main__.py) · [Vite proxy](../../frontend/vite.config.ts)

## Verification commands

From `backend/` with the virtual environment active:

```sh
python -m pytest tests/unit
python -m pytest tests/integration
python -m pytest -v
python -m pytest tests/integration/test_phase5_3_sandbox.py
ruff check app tests alembic
mypy app
bandit -r app -c pyproject.toml
docker run --rm --network none --read-only --entrypoint php iap-php-ast-parser:1.2.8 -l /app/bin/parse_repo.php
```

Database integration tests need the disposable PostgreSQL instance and Docker tests need the required images and a filesystem visible to the daemon. Broader `mypy app tests` and Bandit have recorded baseline findings. For the verified run and the benchmark replay commands, see [Verification and benchmarks](07-verification-and-benchmarks.md).

From `frontend/`, run `npm test`, `npm run typecheck`, `npm run lint` and `npm run build`. Install Chromium with `npx playwright install chromium`. The checked-in Playwright config launches the isolated test backend using a Windows virtual-environment path and starts Vite. On Linux adapt the launch command in a disposable local config or use separately started test services. The [E2E server](../../backend/tests/e2e_server.py) migrates and clears its test database.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Docker or mount timeout | Check `docker version`, the running Linux engine, and whether the daemon can read the exact source path. On Windows confirm sharing and try a small fixture. For reproducibility use a Linux-native filesystem, with temporary fixtures readable by the PHP container UID. |
| Database unreachable or Alembic drift | Check Compose health, both role connections and their target names. Compare `alembic current`, `alembic heads` and `alembic check` before changing schema. Confirm process environment overrides. |
| Parser or sandbox unavailable | Check exact image tags and the Docker connection. Distinguish timeout and unsupported dependency profiles from lint or test failures. Use the documented offline profile and retain container restrictions. |
| Upload rejected | Check source format, per-file and total sizes, archive paths and folder path components. Review the UI error and [configured bounds](../../backend/app/core/config.py). |
| Jobs stay queued | Confirm the worker and API share the same database and storage root. Inspect job state and the latest failure before retrying. |
| Frontend reports API unavailable | Check API health directly, the Vite proxy target and the configured origin. Confirm the selected workspace after login. |
| Missing workspace or artifacts | Check execution status and retention. Workspace cleanup and saved delivery review have separate lifecycles. Use the saved artifacts when the working snapshot has expired. |
