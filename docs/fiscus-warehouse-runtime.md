# Fiscus and Warehouse local runtime verification

Verified on Windows on 23 December 2026. The platform runs on loopback. Warehouse itself remains blocked. Use the [startup and presentation guide](fiscus-warehouse-start.md) to open the authenticated case without sharing a password.

## What the presenter can show

- [Dashboard](http://127.0.0.1:5202/), [saved workspace](http://127.0.0.1:5202/integrations/0057bc31-2493-456c-a3cf-be6d3478fa4c), [Gap Analysis](http://127.0.0.1:5202/integrations/0057bc31-2493-456c-a3cf-be6d3478fa4c?tab=gaps), [Plan Review, simulation and downloads](http://127.0.0.1:5202/integrations/0057bc31-2493-456c-a3cf-be6d3478fa4c?tab=plans), [Jobs](http://127.0.0.1:5202/integrations/0057bc31-2493-456c-a3cf-be6d3478fa4c?tab=jobs) and [API health](http://127.0.0.1:8202/api/v1/health).
- [Offline presentation](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/browser-1798017076521/START-HERE.html), [complete ZIP](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/browser-1798017076521/Design-Reports.zip), [Implementation Plan](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/browser-1798017076521/Implementation-Plan.md), [Gap Analysis](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/browser-1798017076521/Gap-Analysis-Report.md), [crosswalk](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/browser-1798017076521/Requirement-Traceability.csv), [design notes](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/browser-1798017076521/Technical-Report.md), [Word plan](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/browser-1798017076521/Implementation-Plan.docx) and [Word gaps](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/browser-1798017076521/Gap-Analysis-Report.docx).
- Edge evidence covers [integration list](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/browser-1798017076521/01-list.png), [uploads](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/browser-1798017076521/02-overview.png), [specification](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/browser-1798017076521/03-spec.png), [repository](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/browser-1798017076521/04-repository.png), [gaps](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/browser-1798017076521/05-gaps.png), [design](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/browser-1798017076521/06-design.png), [simulation](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/browser-1798017076521/07-simulation.png), [traceability](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/browser-1798017076521/08-trace.png), [history](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/browser-1798017076521/09-history.png) and [request results](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/browser-1798017076521/verification.json).

## Why the old reports were invisible

The earlier verified harness ran FastAPI TestClient against temporary storage and a PostgreSQL container with a temporary data directory. It exported files and stopped the container. Those successful job records, source links and report identifiers never populated the long-running development website. The dashboard reads workspace-scoped database records. It does not scan the artifacts directory. A ZIP alone cannot recreate valid ownership, upload metadata or planning provenance.

The original design-only fallback also returned metadata on a successful generation job without creating an approvable IntegrationPlan. The executable planner correctly stopped. The overview looked for a normal plan, the review tab displayed a banner with two downloads, and the case lacked a complete inline design. Reloading lost the tab parameter during sign-in. These were separate visibility issues. No database reset, approval bypass or fabricated executable plan was needed.

## What changed

The profile uses the existing development application, PostgreSQL role initialization, Alembic head a8425db71c29 and worker queue. A separate loopback database, storage directory and mock worker protect the existing 5200 environment and its provider settings. No existing container was replaced. No Redis service is required. No new schema was added.

The worker saves the proposed design, digest, gap linkage and report inventory on its own job. The authenticated design and download routes verify workspace, case, successful generation, fresh inputs, matching matrix ID, fingerprint and recomputed design digest. The exporter uses fixed filenames, escapes presentation text and guards spreadsheet cells. The bytes are rendered on demand from the verified run. The website does not serve arbitrary filesystem paths. Download the ZIP for an archival copy. A later change to the source inputs can invalidate current-design retrieval.

The dashboard summarizes validated design jobs. Overview separates uploads, parsing and extraction from analysis. The gap view labels design investigations. Plan Review shows components, dependencies, questions, test intentions and filterable evidence, with zero authorized edits. The known case tab is restored after sign-in. Session tokens remain memory-only.

### Changed files for this work

- Backend data and API · `backend/app/api/v1/integrations.py`, `backend/app/schemas/integration_case.py`, `backend/app/api/v1/planning.py`, `backend/app/worker/handlers/generate_plan.py`.
- Contract and reporting · `backend/app/services/ingestion/postman_parser.py`, `backend/app/services/planning/laravel_design.py`, `backend/app/services/planning/design_package.py`, `backend/app/services/planning/reports.py`, `backend/tests/unit/test_laravel_design.py`.
- Frontend under `frontend/src/` · `types/api.ts`, `pages/OverviewPage.tsx`, `pages/IntegrationsListPage.tsx`, `pages/IntegrationDetailPage.tsx`, `pages/LoginPage.tsx`, `features/planning/GapMatrixTab.tsx`, `features/planning/PlanReviewTab.tsx`, `features/planning/DesignPanel.tsx`, `features/planning/design.css`, `features/planning/ReportDownload.tsx`, `features/planning/statementSimulation.ts`, `test/planning_workflow.test.tsx`, `test/statementSimulation.test.ts`.
- Local tooling · `scripts/local-design.ps1`, `scripts/local-design.py`, `scripts/local-design.cjs`. Guides · `docs/fiscus-warehouse-start.md` and this report. Browser evidence is in a new `artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/` directory. Use the linked final run. Earlier browser directories are intermediate evidence.

## Source and run audit

The [prior design](../artifacts/fiscus-warehouse-implementation-plan/platform-design-20261223-r1/verified/Implementation-Plan.md) was checked against its archived source outputs. It had 16 investigations, five proposals, three design sections, 18 proposed checks and no authorized changes. It is separate from the new persisted job.

| Pinned input or result | Value |
|---|---|
| Repository | `%USERPROFILE%\Downloads\Fiscus-Warehouse-Plan-Test\Warehouse-Laravel-Source-Slice-For-Analysis (1).zip` |
| Repository SHA-256 | `1f61cbadadf4ea2e48ae62288b1a1f676dc779f5f0c652cead08a28647656086` |
| Sanitized Postman source | `artifacts/fiscus-warehouse-implementation-plan/20261223-1798007382814/Fiscus-Warehouse-Integration-SANITIZED.postman_collection.json` |
| File SHA-256 | `acc5cb388fba3fcdfbe9d54358dd8f6d1ccc1e2159eb3828329dc7e088b6d656` |
| Bundle SHA-256 | `f7af65475c0842172a5a3729ee48578e38a70b7acc220c2b1885fa604e279605` |
| Generation job | `c096405c-1243-4c3e-b0bd-6ff6215fa96d` |
| Design SHA-256 | `88ef788eed30961684b243d6ea4eddea9021ad63706553a187fef96a1dd9031c` |
| Versions | ServiceSpec 1, CapabilityMap 1, Gap Matrix 1, gap-rules-1.16, laravel-design-v2 |
| Result | 16 missing in supplied source, 16 investigation dispositions, five proposals, three ordered sections, 18 proposed acceptance checks, zero executable steps |

The old and fresh sets of 16 requirement IDs match. Both inputs were uploaded through the website. The archive contained 19 files, 18 included, one excluded, 17 PHP files analysed and zero eligible PHP files skipped. Parser image 1.3.8 reports PHP 8.3.37. Composer declares PHP ^8.3 and Laravel ^12.0 with App mapped to app/. This establishes a dependency constraint only.

### Contract review

- Login is a prerequisite. The request does not inherit Bearer auth. Email and password are present in the sample without explicit requiredness flags. Use protected configuration. The success example has top-level authToken. The documented validity is up to four hours. The invalid-credentials example returns 500 while the status table specifies 401. Confirm provider behavior. Do not equate the two or retry blindly.
- POST /case requires Bearer authorization. Both requests show JSON Content-Type and Accept without explicit mandatory flags. The case wrapper follows the example. The table requires files and format_type. Each file needs name and either resource or url. The demo uses an inline PDF only. A file password is optional for unprotected files. Confirm the byte definition of the documented 10 MB total request limit and account for encoding overhead.
- Optional fields include start_date, end_date, external_id, account_owner_name and callback_url. Callbacks are excluded. The table marks relatedparties optional while the request uses related_parties. Hold the mapping until confirmed. drawing_power is conditional on type being CCOD. The separate format_type values SALARIED and MSME do not identify that discriminator.
- The case success example exposes a top-level id. Confirm this as the durable identifier. Do not use client_case_id or a nested account ID as a substitute. Handle validation failures without echoing raw errors. Confirm ownership, safe persistence, reconciliation after lost replies and the retry contract before writing code.
- The proposed client, request, service, controller and feature test each have an observed directory and namespace peer. Existing Depot transport is convention evidence only. A supplier model cannot prove authorization. Verify actual equivalents, protected routes, owner keys and test bootstrap in full source before creating files. No changes to Depot, polling, remote report retrieval, GST, Account Aggregator, JSON case creation or webhooks were made.

## Verification record

| Status | Actual result |
|---|---|
| Passed | 396 backend unit and planner handoff tests. One dependency deprecation warning. Separately 15 provider isolation and dispatch integration checks. |
| Passed | Ruff, Mypy on 164 source files, frontend type checking and ESLint. Production build succeeded with a chunk over 500 kB warning. |
| Passed | 103 frontend tests in 21 files including 13 local simulation tests. A prior concurrent run timed out starting test workers. Full rerun used two workers. |
| Passed | Four real queue jobs succeeded. One document, repository, ServiceSpec, CapabilityMap and Gap Matrix persisted. Two review events were recorded. The executable AI run recorded plan_review_stopped. No IntegrationPlan row, approval or execution was created. |
| Passed | Two service restarts, two worker stop events, matching job IDs and stored result fingerprints. Fresh browser, refresh and sign-in restored the same design. The last browser run recorded 80 successful app requests, no console errors and no external browser requests. Before initial generation, optional lookups returned 404 for outputs that did not yet exist. |
| Passed | All eight downloads verified. Seven ZIP members matched individual downloads by bytes for text and document XML text for Word. All seven contained exactly the 16 distinct requirement IDs. The technical report and Word gap summary gained additional provenance after the first run. |
| Passed | Another case had empty source lists and 404 for the first design, all eight reports and three analysis lookups. Anonymous requests to the design and eight reports returned 401. Unknown report names returned 404. |
| Passed | Synthetic PDF, fake authentication, missing token, malformed input, invalid or oversized PDF, HTTP 400, 401 and 500, timeout, duplicate and malformed reply. The browser also tested success and duplicate prevention. The local functions never open an HTTP connection. |
| Passed | [Historical comparison](../artifacts/fiscus-warehouse-implementation-plan/local-workspace-r2/controls.json) · 190/190 saved classification and disposition pairs unchanged. PRism 35/35, TideLab 46/46, remediation 25/25 and 182/182 evaluation hashes. TideLab initially hit a Docker timeout and passed the isolated rerun. |
| Passed for preservation | Four Vito variants each matched 20 prior rows with six partial and 14 investigation classifications. Older Warehouse classification 30/41, payload 11/16 and v2 exact dispositions 18/23 remained unchanged. These are limitations of the earlier scores. |
| Blocked | Full Warehouse startup, Composer installation, database, login, pages, supplier view and Laravel test suite. |
| Not run | Live Fiscus, paid models, execution, deployment, visual Word pagination and the entire database-backed backend suite. |

The simulation uses an in-memory PDF and synthetic login result, a Bearer placeholder internal to the mock and a fixed synthetic case reference. Only the demo fixture can be submitted. The browser verification denies non-loopback page requests. No credential or statement payload appears in the result. Duplicate protection lasts only for this simulation. It cannot establish provider behavior or persistence in Warehouse.

### Commands and evidence locations

From the checkout root, use the [launcher guide](fiscus-warehouse-start.md). The one-time actions used on a fresh isolated profile were Init, Start and Create. The verification command is repeatable. The profile already exists.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\local-design.ps1 Verify
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\local-design.ps1 Restart
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\local-design.ps1 Verify
docker exec iap-local-design-r2 psql -U iap_migrator -d iap_design -Atc "select job_type,status,id,md5(result_json::text) from jobs order by created_at"
git diff --check
```

Backend commands ran from backend with PYTHONPATH set to that directory, PYTHONUTF8=1, AI_PROVIDER=mock, AI_MODEL=mock-planner-v1, PHP_AST_IMAGE=iap-php-ast-parser:1.3.8, REPO_PARSER_VERSION=php-repo-1.17 and GAP_RULES_VERSION=gap-rules-1.16.

```powershell
$py=".venv/Scripts/python.exe"
& $py -m pytest -o addopts= -q --tb=short tests/unit tests/integration/test_phase82_planner_handoff.py
& $py -m pytest -o addopts= tests/integration/test_provider_isolation.py tests/integration/test_provider_dispatch.py -q --tb=short
& $py -m ruff check app tests alembic
& $py -m mypy app tests/unit/test_laravel_design.py
```

The historical command used a local scratch harness, `& $py "$env:LOCALAPPDATA\IAP-Fiscus-r2\replay.py"`, with copies of the Phase 19 replay scripts in fresh output directories. The isolated retry used `& $py "$env:LOCALAPPDATA\IAP-Fiscus-r2\cases.py" tide TideLab-Demo/TideLab TideLab-Demo/bluecurrent-openapi.json`. Preserve those outputs. For a subsequent replay use another empty scratch directory. Historical comparisons use the pinned inputs under Downloads and the Phase 19 release crosswalk. The harness uses the existing offline Docker volume transport for Windows. It does not edit evaluation files.

From frontend the commands were

```powershell
npm.cmd run typecheck
npm.cmd run lint
npm.cmd test -- --maxWorkers=2
npm.cmd run build -- --outDir "$env:LOCALAPPDATA\IAP-Fiscus-r2\build4"
```

## Warehouse and remaining prerequisites

A targeted search of the project, relevant local project directories, Warehouse-named archives and demo artifacts found only the static slice, benchmarks and reports. No full Warehouse source was identified. The slice lacks artisan, composer.lock, bootstrap/app.php, routes/web.php, public/index.php, complete resources and application configuration. No Warehouse dependencies were installed and no database or Laravel server was created. There is no Warehouse URL. Obtain a trusted complete repository, a separate synthetic development database, provider clarification and human scope approval before implementation. Live credentials would require separate authorization for a future verification.

The original worktree on feature/phase-2-doc-ingestion was already dirty at 60ecc2cbc82f895ae13ca653709e265c0ef97483. The index stayed empty. The read-only comparison of historical data matched 22 case identities and titles, 15 plan identities and versions and the recorded Vito source, analysis, job and model-history fields. This is a scoped preservation check, not a full database comparison. No existing evaluation expectations or historical reports were rewritten.
