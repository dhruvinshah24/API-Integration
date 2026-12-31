# Local Fiscus and Warehouse walkthrough

Use this Windows profile with the same checkout that created the case. The development website uses real authentication, uploads, PostgreSQL jobs, static analysis and downloads. Planning runs offline. The Fiscus walkthrough in Plan Review uses synthetic data in memory.

## Open the saved case

Run these commands from the platform project root in PowerShell. The first command reuses the dedicated processes when already running. The second opens a separate Edge window and signs in through the normal form. Leave that console open while presenting.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\local-design.ps1 Start
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\local-design.ps1 Browser
```

- Website [Overview](http://127.0.0.1:5202/) and [Integrations](http://127.0.0.1:5202/integrations)
- [Saved case](http://127.0.0.1:5202/integrations/0057bc31-2493-456c-a3cf-be6d3478fa4c) and [Plan Review and all downloads](http://127.0.0.1:5202/integrations/0057bc31-2493-456c-a3cf-be6d3478fa4c?tab=plans)
- [API health](http://127.0.0.1:8202/api/v1/health), [via Vite](http://127.0.0.1:5202/api/v1/health) and [FastAPI docs](http://127.0.0.1:8202/docs)
- [Runtime evidence](fiscus-warehouse-runtime.md)

The session token is intentionally memory-only. A page reload or new browser requires sign-in. Reopen via Browser or sign in as `dev@local.dev` in your own browser. For manual sign-in only, the command below puts the generated local demo password on your Windows clipboard without printing it. Paste only into the local sign-in form and clear your clipboard afterward. Prefer Browser on a shared desktop or with clipboard history enabled. Never share a credential.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\local-design.ps1 CopyLogin
```

## Present in five minutes

1. From Integrations choose **Fiscus · Warehouse Laravel — Statement intake**. Point out the two filenames, parsed status, versions and analysis counts. The separate read boundary check case has no uploaded files.
2. **Documentation & Spec** shows the sanitized Postman source, ServiceSpec, login prerequisite and sole business operation. Point out the invalid-credentials discrepancy and unresolved spelling before proposing changes.
3. **PHP Repo & Code Map** shows the source ZIP, framework constraints, static coverage and CapabilityMap. Depot shows how this project makes HTTP requests. It supplies no proof of Fiscus authentication.
4. In **Gap Analysis**, use the operation filter. New work here means no matching evidence in this slice. Open the evidence for a requirement.
5. Open **Plan Review**. Expand the proposed components and design sequence. Search the traceability list for `POST /auth/login`, a risk, or a requirement ID. All changes remain investigations. No approval or implementation is available for this design.
6. In **Fiscus walkthrough**, choose **Load synthetic PDF** and **Run mock submission**. Show the two mock statuses and simulated reference. Press again to show duplicate protection. Reset the simulation, reload the fixture and choose a failure scenario. The form accepts only the in-memory fixture and makes no provider requests. Reset affects this widget only.
7. Under **Generated reports**, download the ZIP or individual files. Open START-HERE.html from the ZIP for offline presentation. In **Jobs** and **Audit**, show four completed jobs. The executable AI review stopped at the scope gate. This is expected for this design.
8. Refresh Plan Review, sign in again and check that the same planning job and digest return. Avoid re-running analysis during a presentation.

## Runtime and installation

The current profile is already initialized. Do not run Init again. Requirements include Windows PowerShell, Docker Desktop in Linux container mode, the local images `postgres:16-alpine` and `iap-php-ast-parser:1.3.8`, Python 3.12 with the project venv and dev dependencies, Node with the frontend lockfile dependencies and Playwright, and Microsoft Edge. See [project setup](../README.md) for dependency installation. Use a trusted checkout. The script uses the existing project database initialization script, migrations and role grants in a separate dedicated instance to keep unrelated services and queues untouched.

- The process environment sets development mode, AI provider mock, model mock-planner-v1, PHP repository parser 1.17, gap engine 1.1 and gap rules 1.16. No live provider key is required. No changes to the existing .env are needed. Use the launcher in a new process as shown.
- The container `iap-local-design-r2` binds PostgreSQL to loopback port 55439. The database is `iap_design`, the Docker volume is `iap-local-design-data-r2`. The runtime uses the restricted role. Database jobs do not require Redis.
- The demo storage, per-process logs and Windows user-encrypted credentials live under `%LOCALAPPDATA%\IAP-Fiscus-r2`. Preserve this folder and the Docker volume together. Never publish the directory.
- Start brings up this container, FastAPI on 8202, the database worker and the Vite proxy on 5202. The entry points in scripts/local-design.py use create_app and ExecutionWorker. Docker Desktop receives a temporary read-only parser mount through the existing offline analysis transport. The parser inspects source syntax without running the application.
- On a completely fresh profile only, Init creates the new isolated database, roles and seed login. Run Start and then Create to seed the case through Edge with the exact pinned inputs. Create refuses an existing case marker. It requires the sanitized Postman collection under artifacts/fiscus-warehouse-implementation-plan/20261223-1798007382814 and the original ZIP in Downloads/Fiscus-Warehouse-Plan-Test. The two SHA-256 checks are mandatory. Another installation receives different case and job IDs. Select the case by name.

## Shutdown and recovery

Close the presentation browser first. Use Restart to reload only the demo backend and worker. Use Stop when finished to stop those two processes, the demo frontend and the dedicated container. The database and uploads stay on disk.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\local-design.ps1 Restart
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\local-design.ps1 Stop
```

If a URL refuses connections, confirm Docker Desktop is ready, run Start, wait for health and inspect the newest api, web or worker logs in the local directory. On a port conflict, inspect the listener first. Never terminate an unrelated process. The original site on 5200 has its own database. A missing demo there is expected. If reports fail to verify, review the current source versions and Jobs before generating a new design. Do not edit job data. The Verify action repeats the browser and access checks and writes a new evidence directory. It creates an empty access-control case only on its first run.

## Warehouse startup is blocked

Only the source slice is available. There is no safe Laravel startup command or Warehouse URL for this upload. Do not install packages into the slice, run uploaded PHP or add the five proposed classes. To show both applications, first obtain a trusted complete Warehouse checkout with its lockfile, bootstrap, routes, public entry point, local configuration template and frontend resources. Review its own instructions, dependency scripts, queue and service configuration before running anything. Use an isolated empty database and synthetic data with external integrations disabled. Reserve a separate free loopback port. Once verified, start that application independently and keep the platform launcher above running. No Warehouse seed, migration, login or business workflow was attempted here.
