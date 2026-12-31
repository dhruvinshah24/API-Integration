# Project Progress & Milestone Roadmap

**Current phase** — Phase 5.3 hardened PHP sandbox validation implemented on `feature/phase-2-doc-ingestion`.

**Engineering Loop:** Understand → Plan → Implement → Test → Review → Improve → Document → Complete

---

## Phase Overview

| Phase | Name | Status |
| :--- | :--- | :--- |
| **Phase 0** | Audit, Scope & Architecture Planning | **Completed** (Approved) |
| **Phase 1 (1.1–1.8)** | Platform Foundation | **Completed** (`phase-1-complete` at `71e2173`) |
| **Phase 2 (2.1–2.5 + UI)** | Documentation Pipeline, Unified ServiceSpec & Multi-Doc UI | **Completed** (`69e5cd8` — OpenAPI, PDF, Postman, MD/HTML/URL, Multi-Source Enrichment & Partial-Success UI) |
| **Phase 3 (3.1–3.4 + Audit)** | PHP Repository Ingestion, AST Capability Map & Adapters | **Completed** (`4b4df69` — ZIP/DB, Docker AST + Generic, Hardening, Laravel/Symfony Adapters & Module 3 Audit) |
| **Phase 4** | AI Integration Planning | Completed through Northstar checkpoint `17e8f43` |
| **Phase 5** | Controlled Implementation and Execution | Phases 5.1 through 5.3 implemented. Delivery and acceptance remain pending. |
| **Phase 6** | Controlled PHP Implementation & Testing | Pending |
| **Phase 7** | Hardening & Evaluation | Pending |

## Phase 5.1 verification

Execution authorization binds an approved plan version to its stored repository archive and records initialization outcomes. A ready authorization creates a UUID-scoped extracted snapshot under storage. The focused suite passed 11 tests, including recovery after a lost commit acknowledgement. The full backend rerun had 208 passes and one Docker PHP parser timeout, which repeated on an isolated retry. Ruff, mypy, Bandit, and Alembic schema checks passed. The development database remains at `ab30c5e97104`.

## Phase 5.2 structured patch processing

Approved steps now publish bounded structured patches as local Git commits under their execution run. The workflow verifies the approval binding, checks reuse evidence against current symbols, and preserves the original archive and extracted source. The Git history records completed steps and supports exact replay. Phase 5.3 remains responsible for sandbox validation.

Verification passed 161 backend unit and Phase 5.1/5.2 integration tests in the isolated `iap_test_db_phase52` database. The integration workflow covered dependency order, atomic batch rejection, replay, and source preservation. Ruff, mypy, Bandit’s medium/high scan, and Alembic schema parity passed.

## Phase 5.3 sandbox validation

Applied steps can be validated against their approved scope in a separate pinned Docker PHP sandbox. Validation combines a scope audit, security diff scan, PHP lint, PHPStan, and offline PHPUnit where tests are present. Results are tied to the exact Git commit and failed revisions permit up to two scoped repairs. Phase 5.3 adds no database migration and leaves the PHP AST parser intact.

Verification passed 167 backend unit and Phase 5.1–5.3 integration tests with the isolated `iap_test_db_phase53` database. Docker-backed tests verified read-only input, writable scratch space, lint and static failures, offline PHPUnit, premature termination detection, timeout handling, successful validation, exact prerequisite receipts, receipt replay, and the repair cap. Ruff, mypy, Bandit’s medium/high scan, Alembic schema parity, and Git whitespace checks passed.

---

## Detailed Phase 1 Backlog (Milestones 1.1–1.8)

**Phase 1 Guardrails:** Do NOT implement documentation parsing, Python AST analysis, AI planning, or generated-code execution in Phase 1.

### Milestone 1.1: Project Scaffolding, Environment Setup & Quality Tooling
- **Status:** **Completed** (2026-12-04; awaiting Milestone 1.2 approval)
- **Scope:** Create `backend/`, `frontend/`, `samples/` placeholder structure, `backend/pyproject.toml` (Python 3.12, pinned dependencies), `.env.example`, `.gitignore`, `ruff`, `mypy`, `bandit`, `pytest`, frontend Vite/TS/Vitest setup, and basic `README.md`.
- **Acceptance Criteria:**
  - [x] `backend/` installs cleanly in a Python 3.12 virtual environment (`Python 3.12.10` via `py -3.12`).
  - [x] `frontend/` builds (`npm.cmd run build`) and passes typecheck (`tsc --noEmit`).
  - [x] Linter (`ruff`, `eslint`), type checker (`mypy`), security linter (`bandit`, `pip-audit`), and smoke tests (`pytest`, `vitest`) execute and pass with 0 errors.
- **Verification Results:**
  - Backend: `ruff check app tests` (pass), `mypy app tests` (13 files, 0 issues), `bandit -r app -c pyproject.toml` (0 issues), `pytest` (7 passed), `pip-audit --local` (0 vulnerabilities).
  - Frontend: `npm.cmd run typecheck` (pass), `npm.cmd run lint` (pass), `npm.cmd test` (1 passed), `npm.cmd run build` (built `dist/`).
- **Review Notes & Limitations:**
  - Added CSV + JSON parsing (`NoDecode`) for `CORS_ORIGINS` in `backend/app/core/config.py` so `.env.example` parses directly without error.
  - Upgraded `pytest` to `9.2.0` after `pip-audit` flagged `8.4.2`, and aligned `vite` (`6.4.6`) + `vitest` (`3.2.7`) to resolve a nested Vite 5/6 TypeScript conflict.
  - `git` and `docker` were not yet available on PATH during 1.1; both are required before Milestone 1.2 PostgreSQL Compose & repo work.
  - `npm audit` reported 12 advisories inside frontend dev/build transitive tooling; monitor/address as needed without loosening checks.

### Milestone 1.2: PostgreSQL, SQLAlchemy & Alembic Foundation
- **Status:** **Completed** (2026-12-04; awaiting Milestone 1.3 approval)
- **Scope:** Local PostgreSQL 16 (`docker-compose.yml` bound to `127.0.0.1:5432`, tuned for ~1.92 GiB Docker RAM), SQLAlchemy 2.1.9 + `psycopg[binary]` 3.3.9 engine/session management, 7 Phase 1 tables (`users`, `workspaces`, `workspace_members`, `integration_cases`, `jobs`, `idempotency_keys`, `audit_events`), Alembic 1.20.1 migration `c9474c896d53`, and dual-role (`iap_migrator` vs `iap_app`) append-only DB permissions on `audit_events`.
- **Acceptance Criteria:**
  - [x] `alembic upgrade head` and `alembic downgrade base` succeed cleanly on isolated `iap_test_db`, and `alembic upgrade head` + `alembic check` succeed on `iap_db`.
  - [x] App DB role (`iap_app`) can `INSERT`/`SELECT` on `audit_events` and fails on `UPDATE`/`DELETE`/`TRUNCATE` and DDL (`CREATE`/`DROP`), while retaining CRUD on mutable tables.
- **Setup & Migration Commands:**
  - Start DB: `docker compose up -d` (after `Copy-Item .env.example .env`)
  - Migrate dev DB: `cd backend; .\.venv\Scripts\alembic.exe upgrade head`
  - Check status/drift: `.\.venv\Scripts\alembic.exe current` and `.\.venv\Scripts\alembic.exe check`
- **Verification Results:**
  - `pytest -v`: **15 passed** (10 unit tests + 5 integration tests on isolated `iap_test_db`), 0 warnings.
  - `ruff check app tests alembic`: **Passed** (0 errors).
  - `mypy app tests`: **Passed** (23 source files, 0 errors).
  - `bandit -r app -c pyproject.toml`: **Passed** (531 lines scanned, 0 issues).
  - `pip-audit --local`: **Passed** (0 known vulnerabilities).
- **Preflight & Review Notes:**
  - Git repository initialized (`main`, Milestone 1.1 baseline commit `66e78f7`).
  - `npm audit` inspected cleanly (0 prod runtime advisories; 12 dev-only advisories in `eslint`, `typescript-eslint`, `vitest`/`tinypool` documented in `docs/decisions.md` ADR-011 without `--force`).

### Milestone 1.3: FastAPI Health Checks & Integration Case CRUD APIs
- **Status:** **Completed** (2026-12-04; proceeding to Milestone 1.4)
- **Scope:** FastAPI app factory with lifespan engine disposal, structured JSON logging with correlation IDs and sensitive-key redaction, domain exception handlers, `GET /api/v1/health` (live PostgreSQL check returning `200`/`503`), `IntegrationCase` CRUD (`POST/GET /api/v1/integrations`, `GET/PATCH /api/v1/integrations/{id}`) with repository/service transaction boundaries, pagination, restricted-field rejection, and temporary dev/test-only actor guard (`X-Dev-User-Id` / `X-Dev-Workspace-Id`, disabled outside `development`/`test`).
- **Verification Results:** `pytest -v` (**23 passed**), `ruff check` (0 errors), `mypy` (36 files, 0 errors), `bandit` (1,143 lines, 0 issues), `pip-audit` (0 vulnerabilities).

### Milestone 1.4: Authentication & Workspace RBAC
- **Status:** **Completed** (2026-12-04; awaiting Milestone 1.5 approval)
- **Scope:** Replaced Milestone 1.3 temporary dev actor guard with Argon2id password hashing (`argon2-cffi==25.1.0`), HS256 JWT issuance/verification (`pyjwt==2.15.1`), `POST /api/v1/auth/login`, `GET /api/v1/auth/me`, `GET /api/v1/workspaces`, `X-Workspace-Id` / single-workspace RBAC (`admin`, `developer`, `viewer`), and `python -m app.db.seed` strictly gated to `APP_ENV=development`.
- **Verification Results:**
  - `pytest -v`: **30 passed** (19 unit + 11 isolated `iap_test_db` integration tests covering auth, expired/tampered JWTs, RBAC matrix, cross-workspace isolation, and seed guards).
  - `ruff check app tests alembic`: **Passed** (0 errors).
  - `mypy app tests`: **Passed** (45 source files, 0 errors).
  - `bandit -r app -c pyproject.toml`: **Passed** (1,508 lines scanned, 0 issues).
  - `pip-audit --local`: **Passed** (0 known vulnerabilities).
  - CLI seed guard check (`APP_ENV=test python -m app.db.seed`): refused execution with exit code 1.
- **Outstanding Items & Known Limitations (As of Milestone 1.4):**
  - **API Audit Persistence:** `audit_events` table and append-only DB permissions are enforced, and structured JSON logs capture auth/case events; API route persistence of `AuditEvent` rows is scheduled for Milestones 1.5–1.8.
  - **TestClient Warning:** `fastapi.testclient` emits 1 upstream `StarletteDeprecationWarning` (`httpx` vs `httpx2`) from Starlette `1.10.0`.
  - **Frontend `npm` Dev Advisories:** 12 advisories remain strictly in frontend `devDependencies` (`eslint`, `typescript-eslint`, `vitest`/`tinypool`) with 0 production runtime advisories (tracked in `docs/decisions.md` `ADR-011`).

### Milestone 1.5: Workflow State Machine, Job Records & Idempotency
- **Status:** **Completed** (2026-12-04; awaiting Milestone 1.6 approval)
- **Scope:** Explicit `WorkflowState` state machine & `WorkflowService` (`SELECT ... FOR UPDATE`, optimistic stale guards), `JobService` (idempotent creation, listing/filtering, safe `queued`-only cancel, bounded `retry_job`, lifecycle transitions), `IdempotencyService` (SHA-256 canonical request hash, atomic DB constraint + concurrent rollback/replay, `409` conflict), `AuditService` (`INSERT`/`SELECT` only, atomic persistence of `case.*`, `job.*`, `idempotency.conflict`), Alembic migration `c19cf1213e6b`, and `/workflow`, `/jobs`, `/audit` endpoints.
- **Verification Results:**
  - `alembic current`: `c19cf1213e6b (head)`; `alembic check`: `No new upgrade operations detected.`
  - `pytest -v`: **40 passed** (26 unit + 14 isolated `iap_test_db` integration tests including 6-thread concurrent idempotency and 4-thread concurrent transition tests).
  - `ruff check app tests alembic`: **Passed** (0 errors).
  - `mypy app tests`: **Passed** (61 source files, 0 errors).
  - `bandit -r app -c pyproject.toml`: **Passed** (2,716 lines scanned, 0 issues).
  - `pip-audit --local`: **Passed** (0 known vulnerabilities).
- **Remaining Limitations:** Separate background worker polling (`SKIP LOCKED`) and harmless dummy job execution are deferred to Milestone 1.6; login/case-auth audit persistence and React UI wiring belong to Milestones 1.7–1.8.

### Milestone 1.6: Separate Worker with Harmless Dummy Jobs & Recovery Tests
- **Status:** **Completed** (2026-12-04; awaiting Milestone 1.7 approval)
- **Scope:** Standalone worker (`python -m app.worker`), `FOR UPDATE SKIP LOCKED` atomic job claiming, `JobHandlerRegistry` with deterministic `dummy_noop` handler, background heartbeat & active-lease ownership validation, `recover_expired_leases` sweeper, bounded retries (`attempts < max_attempts` vs permanent failure), graceful `SIGINT`/`SIGTERM` shutdown, and worker/job audit events (`worker.started`, `worker.stopped`, `job.claimed`, `job.heartbeat`, `job.succeeded`, `job.failed`, `job.recovered`, `job.retry_scheduled`).
- **Verification Results:**
  - `alembic current`: `c19cf1213e6b (head)`; `alembic check`: `No new upgrade operations detected.`
  - `pytest -v`: **51 passed** (32 unit + 19 isolated `iap_test_db` integration tests covering `SKIP LOCKED` concurrency, heartbeat renewal, stale-worker rejection, crash recovery, bounded retry exhaustion, and graceful shutdown).
  - `ruff check app tests alembic`: **Passed** (0 errors).
  - `mypy app tests`: **Passed** (69 source files, 0 errors).
  - `bandit -r app -c pyproject.toml`: **Passed** (3,590 lines scanned, 0 issues).
  - `pip-audit --local`: **Passed** (0 known vulnerabilities).
- **Remaining Limitations:** Worker execution is at-least-once across crash boundaries (not exactly-once without idempotent external handlers); actual Docker sandbox & AI code execution belong to Phase 6; React UI dashboard wiring belongs to Milestone 1.7.

### Milestone 1.7: React Dashboard Connected to the Backend
- **Status:** **Completed** (2026-12-04; awaiting Milestone 1.8 approval)
- **Scope:** Light-theme developer dashboard (`frontend/`) wired to real FastAPI endpoints: in-memory JWT auth & `ProtectedRoute`, `AppLayout` with workspace switcher (`X-Workspace-Id` + TanStack Query cache clearing), API health badge, `OverviewPage`, `IntegrationsListPage` (search/status filter/pagination), `NewIntegrationPage`, `IntegrationDetailPage` (`Overview`, `Workflow`, `Jobs`, `Audit` tabs), `JobsPage`, and `AuditPage`. Includes `Idempotency-Key` reuse across failed submission retries, smart polling (`1500ms` while active jobs exist), `viewer` read-only UI states, `SafeJsonBlock` secret masking, and desktop/mobile responsive layout fixes verified via live screenshots.
- **Verification Results:**
  - `npm.cmd run typecheck`: **Passed** (`tsc --noEmit`, 0 errors).
  - `npm.cmd run lint`: **Passed** (`eslint .`, **0 errors, 0 warnings** after configuring `allowExportNames: ["useAuth"]`).
  - `npm.cmd test`: **Passed** (**4 files, 14 tests** covering `ApiError` status mapping, in-memory auth & workspace cache clearing, integrations list/create, workflow transitions, `Idempotency-Key` reuse, and audit secret masking).
  - `npm.cmd run build`: **Passed** (`vite build` production bundle).
  - `npm.cmd run e2e`: **Passed** (Playwright Chromium end-to-end test against real FastAPI + isolated `iap_test_db` + `ExecutionWorker`).
  - Backend suite (`ruff`, `mypy` 70 files, `bandit` 3,590 lines, `pytest` 51 tests, `pip-audit`, `alembic check`) & `iap-postgres`: **Passed / Healthy**.
- **Remaining Limitations:**
  - In-memory JWT storage clears on full browser page reload (intentional XSS mitigation; refresh-token cookies deferred).
  - `npm audit` reports pre-existing dev-only advisories (`eslint`, `typescript-eslint`, `vitest`/`tinypool`) and 2 `react-router` advisories (`GHSA-wrjc-x8rr-h8h6`, `GHSA-337j-9hxr-rhxg`, `GHSA-7m2v-44vx-v55w`, `GHSA-x8j4-g9rr-8j87`) in `react-router-dom@6.30.6` requiring a `7.x` breaking upgrade; SSR/data-router `redirect()`/`deserializeErrors()` are unused in this SPA, and `--force` was intentionally not run.
  - Full Phase 1 audit completeness (e.g., auth/login `audit_events` rows) and final quality review belong to Milestone 1.8.

### Milestone 1.7.1: Dashboard Improvements and React Router Security Remediation
- **Status:** **Completed** (2026-12-04; committed on `fix/milestone-1-7-polish`)
- **Scope:**
  - **React Router Security Upgrade:** Upgraded `react-router-dom` and `react-router` from `6.30.6` to `7.18.7` (preserving React `18.3.1` and Vite SPA routing) and added `sanitizeInternalRedirect` in `LoginPage.tsx` plus routing/history tests (`routing.test.tsx`).
  - **Guided + Advanced JSON Constraints Editor:** Built `ConstraintsEditor.tsx` for `NewIntegrationPage.tsx` supporting add/edit/remove typed key-value pairs (`string`, `number`, `boolean`, `json`), duplicate-key prevention, live validation, and lossless mode switching with raw JSON (`{}` valid, malformed input never silently discarded).
  - **Structured JSON Result Viewer:** Upgraded `SafeJsonBlock.tsx` across `JobsTab`, `JobsPage`, `IntegrationDetailPage`, and `AuditTab` with collapsible objects/arrays, copy-JSON button, readable empty state, safe long-string truncation/expansion without HTML execution, internal scrolling, and distinct error vs. result styling.
  - **Responsive & Accessibility Audit:** Verified all 9 screens at desktop (`1440×900`), tablet (`768×1024`), and mobile (`390×844`) with zero horizontal overflow, verified mobile sidebar open/close behavior, and added explicit `:focus-visible` outlines and `.sr-only` labels.
  - **Dev Dependency Security Remediation & Localhost Hardening:** Upgraded `eslint` & `@eslint/js` (`9.16.0 -> 9.39.5`, resolving `@eslint/plugin-kit@0.2.8 -> 0.4.1`), `typescript-eslint` (`8.18.0 -> 8.74.0`, resolving `minimatch@9.0.9 -> 11.0.10`), and `vitest` (`3.2.7 -> 5.1.2`, resolving `@vitest/mocker@3.2.7 -> 5.1.2` and removing vulnerable `tinypool@1.1.1`) while preserving `react@18.3.1` and `vite@6.4.6`. Explicitly bound Vite dev server to `127.0.0.1` (`vite.config.ts`) with Browser Mode and Vitest UI disabled.
- **Verification Results:**
  - `npm.cmd audit --omit=dev`: **0 vulnerabilities** (React Router advisories resolved).
  - `npm.cmd audit`: **0 vulnerabilities** (all 12 dev-only advisories resolved without `--force`).
  - `npm.cmd run typecheck` (`0 errors`), `npm.cmd run lint` (`0 errors, 0 warnings`), `npm.cmd test` (**7 files, 23 tests passed**), `npm.cmd run build` (passed), `npm.cmd run e2e` (**2/2 Playwright suites passed**: `dashboard.spec.ts` + `responsive.spec.ts` across all 27 viewport/screen checks).
  - Backend regression: `pytest` (**51 passed**), `ruff` (`0 errors`), `mypy` (`70 files, 0 errors`), `bandit` (`0 issues`), `pip-audit` (`0 vulnerabilities`), `alembic check` (`No new upgrade operations detected.`).

### Milestone 1.8: Audit Logging, Automated Tests, Documentation & Quality Review
- **Status:** **Completed** (2026-12-04; **Phase 1 Complete & Sign-Off Ready** on `fix/milestone-1-7-polish`)
- **Scope:**
  - Completed Phase 1 audit event emission across authentication (`auth.login.succeeded`, `auth.login.failed` for wrong password/unknown email/inactive account in `AuthService`), authorization denials (`auth.access.denied` for non-member workspace requests & insufficient RBAC roles in `deps.py`), case CRUD (`case.created`, `case.updated`), workflow transitions (`case.state_transitioned`), idempotency conflicts (`idempotency.conflict`), job lifecycle (`job.created`, `job.cancelled`, `job.retried`), and worker execution (`worker.started`, `worker.stopped`, `job.claimed`, `job.heartbeat`, `job.succeeded`, `job.failed`, `job.recovered`, `job.retry_scheduled`). Workspace membership/permission mutations remain outside current Phase 1 API contracts (`GET /api/v1/workspaces` only).
  - Strengthened structured logging secret redaction with `SecretRedactionFilter` and recursive `redact_value` / `redact_string` across log messages, formatting arguments, nested dicts/lists, `exc_message`, `exc_traceback`, and `stack_info`.
  - Polished Phase 1 UI with the 10-stage `WorkflowPipelineStepper`, live Overview status/queue distribution bars with smart polling, and `AuditTab` category/search filtering with one-click Correlation ID copy.
  - Added unit tests for `SecretRedactionFilter` including exception messages/tracebacks (`test_logging_and_schemas.py`) and end-to-end Phase 1 audit completeness & immutability integration tests against `iap_test_db` (`test_audit_completeness.py`).
  - Updated all `docs/` (`architecture.md`, `security-model.md`, `decisions.md`, `PROJECT_PROGRESS.md`) and `README.md` with zero Phase 2–6 scope creep.
- **Verification Results:**
  - Backend: `pytest -v` (**54 passed**, **0 warnings**, 0 failed/skipped after installing `httpx2==2.17.2`), `ruff check` (`0` errors), `mypy` (`71` files checked, `0` errors), `bandit` (`3,706` lines, `0` issues), `pip-audit --local` (`0` vulnerabilities), `alembic current` (`c19cf1213e6b`), `alembic check` (`No new upgrade operations detected.`).
  - Database: `iap-postgres` healthy; `iap_app` retains `INSERT, SELECT` only on `audit_events` (`UPDATE`/`DELETE` blocked); backup/restore verified via `scripts/verify_db_backup_restore.ps1`.
  - CI & Tooling: Added `.github/workflows/ci.yml` for automated backend + frontend + Playwright CI checks; verified `README.md` setup commands.
  - Frontend: `npm.cmd run typecheck` (`0` errors), `npm.cmd run lint` (`0` errors, `0` warnings), `npm.cmd test` (**7 files, 23 tests passed**), `npm.cmd run build` (passed), `npm.cmd run e2e` (**2/2 Playwright suites passed**), `npm.cmd audit --omit=dev` (`0` vulnerabilities), `npm.cmd audit` (`0` vulnerabilities).
- **Phase 1 Known Limitations:**
  - In-memory frontend JWT storage clears on full browser page reload (refresh-token cookies deferred).
  - Workspace membership/role management endpoints are outside current Phase 1 API contracts.
  - Worker lease recovery provides at-least-once semantics across process crashes (future Phase 6 handlers must remain idempotent or worktree-isolated).
  - No Phase 2–6 features (doc ingestion, AST analysis, AI planning, sandboxed code execution) are enabled in Phase 1.

---

## Phase 2 Progress (Multi-Format Documentation & ServiceSpec)

**Product Direction Note:** While the platform backend remains Python 3.12 + FastAPI, Phase 3+ target application analysis targets **PHP codebases** (generic PHP + Composer first, isolated `nikic/php-parser` helper container) rather than Python/FastAPI repos.

### Milestone 2.1: Secure Storage, OpenAPI 3.x Parsing & ServiceSpec Foundation
- **Status:** **Completed** (`feature/phase-2-doc-ingestion`; backend-first vertical slice verified; awaiting Milestone 2.2 PDF approval)
- **Scope:**
  - **Protected Content-Addressed Storage (`app/services/storage/`):** `StorageService` with canonical root-jail confinement (`Path.resolve().is_relative_to()`), symlink/traversal rejection, filename sanitization, streamed upload byte bounds (`max_doc_upload_bytes`), and `SHA-256` deduplication under `workspaces/<ws_id>/docs/<sha256>`.
  - **Database Schema (`3de59b06de12_phase_2_documentation_foundation`):** Added `documentation_sources`, `documentation_sections` (with PostgreSQL `TSVECTOR` + GIN FTS index), and versioned `service_specifications` with least-privilege `iap_app` grants.
  - **Safe OpenAPI 3.x Parser & `ServiceSpec` Normalizer (`app/services/ingestion/`, `app/services/spec/`, `app/schemas/documentation.py`):** Supports JSON and YAML via bounded-alias `yaml.safe_load`, internal `#/...` `$ref` resolution with cycle guards, explicit rejection of external/file/HTTP `$ref` targets, Swagger 2.0 rejection, and strict Pydantic `ServiceSpec` models carrying `EvidenceRef` schema paths and `documented | inferred | unknown` confidence tags.
  - **API & Worker Integration (`app/api/v1/documentation.py`, `app/worker/handlers/analyse_docs.py`):** Added `POST/GET /api/v1/integrations/{case_id}/documentation` (with `?q=` PostgreSQL full-text search), `POST /api/v1/integrations/{case_id}/analyse-docs` (`202 Accepted` + `Idempotency-Key`, `JobType.ANALYSE_DOCS`), and `GET /api/v1/integrations/{case_id}/service-spec`, wired to `ExecutionWorker`, workflow transitions (`docs_ingested -> spec_ready`), and `audit_events` (`doc.uploaded`, `doc.upload_deduplicated`, `doc.parsed`, `doc.parse_failed`, `spec.generated`).
  - **Dependencies:** Pinned `python-multipart==0.0.31`, `PyYAML==6.0.4`, and dev `types-PyYAML==6.0.12.20250915` in `backend/pyproject.toml`.
- **Verification Results:**
  - `pytest -v`: **68 passed** (all Phase 1 unit/integration tests + `test_storage_service.py`, `test_openapi_parser.py`, `test_db_session.py`, and real PostgreSQL/Worker integration suite `test_documentation_ingestion.py`).
  - `ruff check app tests alembic`: **Passed** (`0` errors).
  - `mypy app tests`: **Passed** (`85` source files, `0` errors).
  - `bandit -r app -c pyproject.toml`: **Passed** (`5,422` lines scanned, `0` issues).
  - `pip-audit --local`: **Passed** (`0` vulnerabilities).
  - `alembic check` (`iap_test_db`, head `3de59b06de12`): **Passed** (`No new upgrade operations detected.`).
- **Remaining Phase 2 Milestones (Deferred Until Approved):**
  - **Milestone 2.3:** Postman Collection v2.0/v2.1 parsing (no pre-request/test JS script execution).
  - **Milestone 2.4:** Markdown, HTML, and SSRF-guarded public HTTPS URL fetching.

### Milestone 2.2: PDF Documentation Ingestion (`pdfplumber`)
- **Status:** **Completed** (`feature/phase-2-doc-ingestion`; awaiting Milestone 2.3 Postman approval)
- **Milestone 2.1 Review Fix (`d31cad5`):**
  - Fixed redundant double `_resolve_internal_refs` traversal in `app/services/ingestion/openapi_parser.py`, separated `$ref` recursion depth (`ref_depth`) from structural nesting depth (`depth`), preserved resolved target types inside `$circular_ref` cycle markers, and added RFC 6901 percent-decoding (`unquote`) for JSON pointers.
- **Library & Licensing Decision (ADR-016):**
  - Selected **`pdfplumber==0.11.11` (MIT)** over `PyMuPDF` (AGPLv3/commercial) and `pypdf` (BSD-3-Clause) to keep licensing permissive for proprietary environments while gaining word-coordinate/font-size heading heuristics and table extraction. Verified Python 3.12 transitive dependencies (`pdfminer.six==20260107`, `cryptography==51.0.1`, `pillow==13.0.0`, `pypdfium2==5.15.2`) cleanly via `pip-audit --local`.
- **Scope:**
  - **Content-Validated Upload & Storage:** Added format-aware streamed upload bounds (`max_doc_upload_bytes` 5 MiB for OpenAPI vs `max_pdf_upload_bytes` 15 MiB for PDF), `%PDF-` magic-byte header validation (rejecting extension/MIME spoofing, zero-byte files, and non-PDF disguised payloads at HTTP upload), SHA-256 deduplication, and zero HTTP-handler PDF parsing.
  - **Database Schema (`2308c4d368a1_phase_2_2_pdf_constraints`):** Expanded `documentation_sources` check constraints to permit `source_type='pdf'` and `parse_status='needs_ocr_or_manual_review'`; extended `EvidenceRef` (`page_number`, `heading`) and `ServiceSpec` (`documentation_references`).
  - **Async Worker Page Extraction (`app/services/ingestion/pdf_parser.py`, `app/worker/handlers/analyse_docs.py`):** Page-by-page extraction inside `ExecutionWorker` preserving 1-based `page_number`, source pointer metadata, font-size heading detection, Markdown pipe tables, monospace code-block fencing, and PostgreSQL `TSVECTOR` FTS indexing.
  - **Safety Limits & Honest PDF Handling:** Enforces max pages (`max_pdf_pages=250`), per-page/total character bounds (`50,000` / `1,000,000`), parse timeout (`30.0s`), encrypted/malformed PDF rejection, low-text/scanned PDF detection (`needs_ocr_or_manual_review` with explicit warnings), and honest `docs_ingested` workflow status when PDF-only cases have no OpenAPI spec (zero fabricated endpoints or unapproved LLM calls; attaches PDF references & warnings alongside OpenAPI `ServiceSpec` when combined).
- **Verification Results:**
  - `pytest -v`: **75 passed** (all Phase 1 + Milestone 2.1 tests plus `test_pdf_parser.py` and real PostgreSQL/Worker integration suite `test_pdf_ingestion.py`, plus `alembic downgrade base` -> `upgrade head` in `test_database_foundation.py`).
  - `ruff check app tests alembic`: **Passed** (`0` errors).
  - `mypy app tests`: **Passed** (`88` source files, `0` errors).
  - `bandit -r app -c pyproject.toml`: **Passed** (`5,895` lines scanned, `0` issues).
  - `pip-audit --local`: **Passed** (`0` known vulnerabilities).
  - `alembic upgrade head` & `alembic check` (`iap_test_db`, head `2308c4d368a1`): **Passed** (`No new upgrade operations detected.`).

### Milestone 2.3: Postman Collection v2.0 & v2.1 Ingestion
- **Status:** **Completed** (`feature/phase-2-doc-ingestion`; awaiting Milestone 2.4 approval)
- **Scope:**
  - **Database & Schema Extension (`7b9c4e12a0f1_phase_2_3_postman_source_type`):** Added `'postman_collection'` to `documentation_sources.source_type` (`DocSourceType`) and bumped `doc_parser_version` to `"docs-1.2"` alongside bounded `max_postman_folder_depth` (`16`) and `max_postman_items` (`2000`) settings.
  - **Deterministic Collection Parser (`app/services/ingestion/postman_parser.py`):** Supports Postman Collection v2.0 and v2.1 JSON (explicitly rejecting unsupported schema versions such as v1.0, malformed requests, invalid JSON, oversized collections, and excessive folder nesting), extracting collection info/descriptions, nested folder trees, HTTP methods, string/structured URLs, `:param` / `url.variable` path parameters, query params, headers, `bearer` / `apikey` / `basic` / `oauth2` / `noauth` inheritance, `raw` JSON/text + `urlencoded` + `formdata` bodies, response examples/error codes, and `{{var}}` references (flagging unresolved placeholders).
  - **Secret Redaction & Untrusted Script Safety:** Never executes `prerequest` or `test` JavaScript snippets and never makes outbound network requests during parsing; scrubs raw API keys, bearer tokens, passwords, cookies, URL userinfo, inline body/query/response secrets into `[REDACTED]` across `ServiceSpec`, `DocumentationSection`, `warnings_json`, error messages, `AuditEvent`, and application logs (preserving pure `{{var}}` references where applicable).
  - **Shared Pipeline & `ServiceSpec` Integration:** Reuses `StorageService` SHA-256 deduplication, `ExecutionWorker`, `AnalyseDocsHandler`, `JobService` idempotency, workspace RBAC, and PostgreSQL FTS (`TSVECTOR`). Normalizes Postman endpoints into `ServiceSpec` with hierarchical item pointers (`item[0].item[2].request`), merges Postman evidence onto matching OpenAPI endpoints when multiple formats coexist, and transitions `docs_ingested -> spec_ready` cleanly.
  - **Frontend Note:** Kept minimal/unchanged per Phase 2 backend-first plan (no existing doc upload pages modified or redesigned).
- **Verification Results:**
  - `pytest -v`: **82 passed** (all Phase 1 + Milestones 2.1–2.2 tests plus `test_postman_parser.py` and real PostgreSQL/Worker integration suite `test_postman_ingestion.py`, plus `alembic downgrade base` -> `upgrade head`).
  - `ruff check app tests alembic`: **Passed** (`0` errors).
  - `mypy app tests`: **Passed** (`91` source files, `0` issues).
  - `bandit -r app -c pyproject.toml`: **Passed** (`7,140` lines scanned, `0` issues).
  - `pip-audit --local`: **Passed** (`0` known vulnerabilities).
  - `alembic upgrade head` & `alembic check` (`iap_test_db`, head `7b9c4e12a0f1`): **Passed** (`No new upgrade operations detected.`).
- **Remaining Phase 2 / Milestone 2.4 Requirements (Documented Scope):**
  - Completed in Milestone 2.4 below (`markdown`, `html`, and SSRF-safe URL fetch). Unified multi-source `ServiceSpec` enrichment remains next before Phase 3.

### Milestone 2.4: Markdown, HTML & Safe Documentation URL Ingestion
- **Status:** **Completed** (`feature/phase-2-doc-ingestion`; awaiting review)
- **Library & Architecture Decision (ADR-017):**
  - Pinned `beautifulsoup4==4.15.0` (MIT) using Python's built-in `html.parser` cleanly (`pip-audit` 0 vulnerabilities). Built `_PinnedDnsSyncBackend` + `PinnedHttpsTransport` so outbound documentation URL fetches connect directly to pre-validated public IPs with TLS SNI preserved (defeating DNS rebinding without proxy/env bypasses).
- **Scope:**
  - **Database & Schema Extension (`9c2e8a4f1b0d_phase_2_4_markdown_html_url`):** Expanded `source_type` to permit `'markdown'` and `'html'`, expanded `origin_kind` to permit `'url_fetch'`, added nullable `origin_url` (`String(2048)`), added `DocumentationUrlRequest`, and bumped `doc_parser_version` to `"docs-1.3"`.
  - **Line-Indexed Markdown Parser (`app/services/ingestion/markdown_parser.py`):** Extracts heading hierarchy (ignoring `#` inside code fences), exact 1-based line ranges (`lines:start-end`), paragraphs, non-executable fenced code blocks, JSON example counts, HTTP request snippets, pipe tables, endpoint/auth hints, and inline secret redaction.
  - **Sanitized HTML Parser (`app/services/ingestion/html_parser.py`):** Strips `<script>`, `<style>`, `<iframe>`, `<object>`, `<embed>`, `<svg>`, `<form>`, and HTML comments before extracting heading hierarchy, paragraphs, lists, tables, code examples, `#anchor` element IDs, and endpoint/auth hints cleanly.
  - **SSRF-Safe Documentation URL Fetcher (`app/services/ingestion/url_fetcher.py` & `POST /integrations/{case_id}/documentation/url`):** Enforces HTTPS-only, rejects embedded credentials, localhost/internal suffixes, private/loopback/link-local/multicast/reserved/metadata/CGNAT IPv4+IPv6 addresses (`127.0.0.1`, `::1`, `169.254.169.254`, `::ffff:*`), pins validated IPs inside `httpcore.SyncBackend`, disables automatic redirects (`max_redirects=3` with per-hop re-validation), disables `trust_env`/proxies/credential forwarding, enforces connect/read timeouts & streaming byte bounds, validates `Content-Type` (rejecting binary/executable/media responses), detects actual doc format, and persists into content-addressed `StorageService` with SHA-256 deduplication and `doc.url_fetched` / `doc.upload_deduplicated` audit events.
  - **Honest Pipeline Integration & Secret Redaction Strengthening (`app/core/logging.py`, `app/worker/handlers/analyse_docs.py`):** Extended `redact_string` to mask quoted JSON secrets (`"api_key": "..."`) while preserving auth scheme labels (`Bearer [REDACTED]`). Indexed Markdown/HTML sections into PostgreSQL FTS and attached line/anchor `EvidenceRef` entries when paired with OpenAPI/Postman; Markdown/HTML/PDF-only cases remain honestly in `docs_ingested` without fabricating `ServiceSpec` endpoints or calling external LLMs.
  - **Frontend Note:** Kept unchanged (backend-first; zero `dangerouslySetInnerHTML`).
- **Verification Results:**
  - `pytest -v`: **93 passed** (including `test_markdown_parser.py`, `test_html_parser.py`, `test_url_fetcher.py`, real PostgreSQL/Worker `test_markdown_html_url_ingestion.py`, and `alembic downgrade base` -> `upgrade head`).
  - `ruff check app tests alembic`: **Passed** (`0` errors).
  - `mypy app tests`: **Passed** (`98` source files, `0` issues).
  - `bandit -r app -c pyproject.toml`: **Passed** (`8,404` lines scanned, `0` issues).
  - `pip-audit --local`: **Passed** (`0` known vulnerabilities).
  - `alembic upgrade head` & `alembic check` (`iap_test_db`, head `9c2e8a4f1b0d`): **Passed** (`No new upgrade operations detected.`).
- **Remaining Phase 2 Enrichment & Limitations:**
  - Unified multi-source `ServiceSpec` enrichment implemented in Milestone 2.5 below cleanly without external LLM calls.

### Milestone 2.5: Unified Multi-Source `ServiceSpec` Enrichment
- **Status:** **Completed** (`feature/phase-2-doc-ingestion`; awaiting review before Phase 3 PHP repository ingestion)
- **Architecture Decision (ADR-018):**
  - Implemented deterministic multi-source enrichment (`app/services/spec/enrichment.py`) and precedence-ordered merging with non-destructive conflict reporting (`app/services/spec/normalizer.py`). Zero external LLM calls; leaves `StructuredApiParseResult` compatible with future bounded-AI enrichment.
- **Unified `ServiceSpec` Schema Additions (`app/schemas/documentation.py`):**
  - Extended `EvidenceRef` with `line_start`, `line_end`, `anchor`, `origin_kind`, `origin_url`, `extraction_method`, and `confidence`.
  - Added `RateLimitSpec`, `PaginationSpec`, `ErrorFormatSpec`, `ApiConstraintSpec`, `ConflictRecord`, `required_headers`, `unknown_fields`, and `source_summary` to `ServiceSpec` while maintaining `schema_version="1.0"` JSONB backward compatibility.
- **Deterministic Extraction & Merge Rules:**
  - **Precedence Tiers:** `OpenAPI 3.x (0) > Postman v2.0/v2.1 (1) > Markdown (2) > HTML (3) > PDF (4)`.
  - **Conservative Extraction:** Promotes explicit `METHOD /path` definitions (headings, HTTP/`curl` code blocks, endpoint tables), auth schemes (`BearerAuth`, `ApiKeyAuth_*`, `BasicAuth`, `OAuth2Auth`), labelled base URLs, numeric rate limits (`X requests per window`), cursor/page/offset pagination conventions, required headers, error payload schemas/codes, and operational constraints (`webhook_signature`, `idempotency`, `transport_security`). Ambiguous casual prose remains indexed in PostgreSQL FTS `documentation_sections` instead of creating unverified specs.
  - **Conflict Preservation:** Disagreements across sources (rate limits, auth schemes, per-endpoint auth, pagination styles, concrete cross-source base URLs) are retained in competing fields and logged explicitly in `ServiceSpec.conflicts` with evidence from all sides.
  - **Incomplete Doc Guardrails:** PDF-only cases stay in `docs_ingested` (`service_spec_generated: False`); auth-only HTML enriches `auth_schemes` with `endpoints=[]` and lists `"endpoints"` in `unknown_fields`; OpenAPI/Postman + PDF/MD/HTML bundles merge matching endpoints without duplication while keeping OpenAPI schemas authoritative.
- **Verification Results:**
  - `pytest -v`: **99 passed** (all Phase 1 + Milestones 2.1–2.4 tests plus [test_unified_enrichment.py](../backend/tests/unit/test_unified_enrichment.py) and real PostgreSQL/Worker integration [test_unified_enrichment.py](../backend/tests/integration/test_unified_enrichment.py), plus `alembic downgrade base` -> `upgrade head`).
  - `ruff check app tests alembic`: **Passed** (`0` errors).
  - `mypy app tests`: **Passed** (`101` source files, `0` issues).
  - `bandit -r app -c pyproject.toml`: **Passed** (`9,896` lines scanned, `0` issues).
  - `pip-audit --local`: **Passed** (`0` known vulnerabilities).
  - `alembic upgrade head` & `alembic check` (`iap_test_db`, head `9c2e8a4f1b0d`): **Passed** (`No new upgrade operations detected.`).
- **Known Limitations:**
  - Extraction across PDF, Markdown, and HTML relies on deterministic syntactic/structural rules (`pdf_text_pattern`, `markdown_heading_pattern`, `html_dom_pattern`); natural-language prose without explicit HTTP/auth/quota markers stays searchable in PostgreSQL FTS rather than synthesized into structured facts (until future approved AI enrichment).
  - Scanned/image-only PDFs still flag `needs_ocr_or_manual_review` (no OCR engine bundled).

### Documentation Intelligence Frontend & Partial-Success Hardening (Post-M3.2 Fix)
- **Status:** **Completed** (`feature/phase-2-doc-ingestion`)
- **Backend Partial-Success Fix (`backend/app/worker/handlers/analyse_docs.py`):**
  - Isolated `ValidationDomainError` per source inside `AnalyseDocsHandler.execute()` so valid sibling documents extract, index, and merge into `ServiceSpec` even when another source fails (`parse_status="failed"`, `parse_error_json`, `doc.parse_failed`, warning added to `ServiceSpec.extraction_warnings`); only marks the job `failed` permanently when zero usable parsed sources remain.
- **Clean Multi-Document React UI (`frontend/src/features/documentation/`):**
  - **`DocumentationTab.tsx`:** Resilient per-file multi-document upload (preflight validation failure on one file preserves valid siblings cleanly), friendly format/status badges (`Uploaded`, `Processing`, `Processed`, `Needs Review`, `Failed`), and reliable async polling completion refresh (`trackedJobIdRef` + `handledTerminalKeyRef` catching fast completions).
  - **`ServiceSpecViewer.tsx` & `EvidenceTrail.tsx`:** Displays **Unified Service Specification** as the primary clean view (API Overview & Base URLs, Authentication & Required Headers, filterable expandable Endpoints with Parameters / Request Body fields / Response fields, Rate Limits / Pagination / Operational Constraints, Error Formats, Conflicts cards comparing selected precedence value vs alternatives, Missing/Unknown Fields, Extraction Warnings), hiding raw technical JSON behind an optional collapsed toggle.
  - **`SourceExtractionList.tsx`:** Secondary collapsible per-document extraction cards showing exact extracted headings, page/line/anchor/schema pointers, and endpoint hints, with auto-expansion & highlight when clicking source evidence chips from `ServiceSpecViewer` and non-fabricated honest notice for PDF-only cases.
- **Verification Results:**
  - Backend: `ruff check app tests alembic` (**0 errors**), `mypy app tests` (**121 files, 0 issues**), `bandit -r app -c pyproject.toml` (**13,736 LOC, 0 issues**), `pytest -v` (**127 passed**, including `test_worker_partial_success_preserves_valid_sources_when_one_source_fails`).
  - Frontend: `eslint .` (**0 errors, 0 warnings**), `tsc --noEmit && vite build` (**clean build**), `vitest run` (**9 test files, 28 passed**, including `documentation_workflow.test.tsx`).
  - PostgreSQL E2E Scenarios A–F (`iap_test_db` + `DemoPay` sample inputs): **all 6 scenarios verified passing**.

---

## Phase 3 Progress (PHP Repository Intelligence — Approved)

**Technical Plan:** [`docs/phase-3-php-repo-plan.md`](phase-3-php-repo-plan.md) (`ADR-019` approved).

- **Milestone 3.1 (Completed):** Hardened PHP ZIP ingestion (`repository_sources` + `capability_maps` migration `a1f4c820e9b3` with `iap_app` role grants, POSIX/Windows traversal, drive-letter, duplicate/case collision, symlink/reparse/special-file, encrypted entry, and streamed decompression bomb guards, `.env`/secret/`vendor` exclusion, SHA-256 deduplication, `POST/GET /integrations/{case_id}/repository`, and audit events). Verified clean (`113 passed`, `ruff` 0 issues, `mypy` 109 files 0 issues, `bandit` 10,742 LOC / 0 issues, `pip-audit` 0 vulnerabilities, `alembic check` clean).
- **Milestone 3.2 (Completed):** Pinned ephemeral `php:8.3-cli-alpine` + `nikic/php-parser` (`5.10.0`, BSD-3-Clause) AST container (`iap-php-ast-parser:1.0.0`, `--network=none --read-only --user 65532:65532 --cap-drop=ALL --security-opt=no-new-privileges:true --pids-limit=32 --memory=256m --cpus=0.5`, read-only snapshot bind mount, no Docker socket), streaming bounded `Popen` stdout/stderr enforcement with immediate container termination/cleanup, static `composer.json` PHP target-version compatibility fallback, AST/evidence secret redaction, `GenericPhpAdapter`, strict `CapabilityMap` schemas, `AnalyseRepoHandler`, shared `reconcile_case_readiness` (docs-first and repo-first sequences under `SELECT ... FOR UPDATE`), `POST/GET /integrations/{case_id}/analyse-repo` & `capability-map`, and 10 synthetic `samples/php/` repositories. Verified clean (`126 passed`, `ruff` 0 issues, `mypy` 121 files 0 issues, `bandit` 13,705 LOC / 0 issues, `pip-audit` 0 vulnerabilities, `alembic check` clean).
- **Milestone 3.3 (Completed):** Implemented extended generic PHP static analysis quality and hardening ([`docs/phase-3-3-generic-php-quality-plan.md`](phase-3-3-generic-php-quality-plan.md), sub-milestones 3.3A–3.3E):
  - **AST & Redaction Hardening (`docker/php-ast-parser/bin/parse_repo.php`, `redaction.py`, `capability_map.py`):** Added multi-namespace block reset, closure symbol tracking (`Closure`/`ArrowFunction`), route prefix stack (`group()`/`prefix()`), `ConstFetch` summary & `curl_setopt_array` key-value extraction, multi-arg `isset`, `(string)` cast unwrapping, nested array key chains, named PHP 8 attributes, `Exit_`/`Include_`/`Eval_`, UTF-8 BOM stripping, non-trivial body checks, and `return` budget deduplication; closed secret leakage paths for `hash_hmac` arg 3, `mysqli_connect` arg 3, `CURLOPT_USERPWD`/`CURLOPT_XOAUTH2_BEARER`, and inline `X-API-Key`/`X-Auth-Token` headers across parser stdout and `CapabilityMap`.
  - **Cross-File Symbol Resolution & Anti-False-Positive Guards (`symbol_table.py`, `generic_php.py`):** Added repository-wide `SymbolResolver` (`use` aliases, `[Controller::class, 'method']`, `__invoke`, interface/trait/ancestor propagation, `"calls"` relationships, docblock types), eliminated decoy false positives (`$approvalService->get()`, `$redisClient->get()`, `$request->query()` inside PDO files, `empty($rows)`, `$_SERVER['HTTP_*']`, stub `return null;` classes, file-wide auth crypto bleed), and added route `map(['GET','POST'])`, PHP 8 attribute routes, `preg_match` normalized paths, PSR-18 HTTP clients, Guzzle `base_uri`, SQL `JOIN`/local vars/`columns_or_fields`, `error_payload_keys`, PSR-7 `withStatus()`, and route-to-handler enrichment.
  - **Config & PHP Version Compatibility (`config_inspector.py`, `composer_inspector.py`, `analyse_repo.py`):** Added bounded static YAML/JSON/DTD-free XML/`.htaccess` route/config extraction (`yaml.safe_load`, XXE DOCTYPE/ENTITY rejection) and single-major PHP interval (`>=7.1 <7.4`, `>=8.0 <8.3`) + `.php-version` resolution.
  - **Verification (`iap-php-ast-parser:1.0.0` rebuilt & `samples/php/11..18` added):** `pytest -v` (**132 passed**), `ruff check` (**0 errors**), `mypy` (**125 files, 0 issues**), `bandit` (**15,111 LOC, 0 issues**), `pip-audit --local` (**0 vulnerabilities**), `alembic check` (**No new upgrade operations detected**).
- **Milestone 3.4 (Completed):** Evidence-based `LaravelAdapter`, `SymfonyAdapter`, and `FrameworkAdapterRegistry` (`select_framework_adapter` wired into `AnalyseRepoHandler`):
  - **Parser & Inspector Extensions (`parse_repo.php`, `capability_map.py`, `config_inspector.py`):** Added property attributes & redacted scalar/array defaults (skipping `$hidden`/sensitive names), `AstReturnStatement` bounded array key/kv summaries, multi-hop static facade chains (`Route::prefix()->middleware()->controller()->group()`), redaction of Laravel `Http::withToken`/`withBasicAuth` and Symfony `auth_bearer`/`auth_basic` across container stdout, `redaction.py`, and `logging.py`, and Symfony `security.yaml` (`firewalls` / `access_control`) + `services.yaml` DI extraction.
  - **`LaravelAdapter` (`adapters/laravel.py`):** Expands `Route::apiResource`, `Route::resource`, `Route::match`, `Route::controller()->group()`, and route/group middleware (`auth:sanctum`, `can:...`, `signed`); scopes controller `$this->middleware(...)->only/except(...)`; parses `FormRequest::rules()` + inline `$request->validate()` / `Validator::make()` onto route `request_params`; extracts Eloquent `$table`/`$fillable` and relationships (`empty` models remain `partially_implemented`); extracts ServiceProvider `bind`/`singleton`/`scoped`, `Http::` calls (`laravel_http`), `response()->json()`/`abort()`, and `config()`/`env()` references.
  - **`SymfonyAdapter` (`adapters/symfony.py`):** Handles class-level `#[Route]` invokable controllers, route deduplication across attributes & YAML/XML, `#[IsGranted]`/authenticator/`denyAccessUnlessGranted`/`security.yaml` `access_control` guards, `#[Assert\*]` + `#[MapRequestPayload]` validation propagation, Doctrine `#[ORM\Entity]`/`#[ORM\Table]`/`#[ORM\Column]`/associations/`ServiceEntityRepository`, `services.yaml` DI bindings, `HttpClientInterface` (`symfony_http_client`), and `Response::HTTP_*` / `HttpException` mapping.
  - **Verification (`iap-php-ast-parser:1.0.0` rebuilt & `samples/php/20..22` added):** `pytest -v` (**141 passed**, including `test_phase3_4_frameworks.py` & Docker/PostgreSQL/Worker `test_phase3_4_frameworks_docker.py`), `ruff check` (**0 errors**), `mypy` (**130 files, 0 issues**), `bandit -ll` (**0 issues**), `pip-audit --local` (**0 vulnerabilities**), `alembic check` (**No new upgrade operations detected**).
- **Module 3 Engineering Audit & Phase 2 UI Finalization (`4b4df69` & `69e5cd8`):** Hardened ZIP exclusion of PHP class names vs. secret configs, aligned `.phtml`/`.inc` analyzability, removed duplicate legacy `Basic` regex redaction in `parse_repo.php`, added `only`/`except` filtering for Laravel resource routes, added Cross-Module Pipeline Readiness UI (`IntegrationDetailPage`) and repository diagnostics (`RepositoryTab`), and finalized multi-document `DocumentationTab` cache/pagination/conflict/evidence tracing (`144` backend pytest tests & `30` frontend Vitest tests passing).

---

## Phase 4 Progress (AI Integration Planning — Completed)

- **Design Document (`docs/phase-4-ai-integration-planning.md`, `ADR-021`):** Completed full technical design covering deterministic `GapMatrix` multi-signal matching (`already_implemented`, `partially_implemented`, `missing`, `conflicting_implementation`, `requires_investigation`, `undetermined`), bounded read-only AI planning behind `AIProvider` (`MockAIProvider` default + opt-in `httpx` JSON-schema adapter), pre-prompt secret redaction and `<untrusted_source_data>` delimiters, immutable `plan_approvals` bound to `(doc_bundle_hash, snapshot_hash, gap_matrix_version, plan_version)` with automatic `stale` invalidation, and Milestones **4.1–4.5**.
- **Milestone 4.1 (Completed — `c95ffe6`):** Implemented deterministic `GapMatrix` schemas (`app/schemas/planning.py`), `gap_matrices` PostgreSQL model & Alembic migration `d4b7f130c2e8` (`iap_app` role grants), canonical requirement extractor (`requirement_extractor.py`), conservative multi-signal `GapMatcher` (`gap_matcher.py`), strict provenance validator (`provenance_validator.py`), worker handler `AnalyseGapsHandler` (`JobType.ANALYSE_GAPS = "analyse_gaps"`), stale `GapMatrix` invalidation hooks across `reconcile_case_readiness`, `DocumentationService`, and `RepositoryService`, and RBAC/idempotent APIs (`POST /integrations/{case_id}/gap-analysis`, `GET /integrations/{case_id}/gaps` with pagination/status filter).
- **Milestone 4.2 (Completed — `f80bf0d`):** Implemented foundational provider-independent AI infrastructure and safety controls without enabling full plan generation or code execution:
  - **Configuration & Credentials (`app/core/config.py`):** Added server-only `SecretStr` AI settings (`ai_provider="mock"` offline default, `httpx_openai_compatible` opt-in, HTTPS-only URL checks, blocked internal/localhost/metadata hosts, `ai_allowed_endpoint_hosts`, bounded connect/read timeouts, context/token/byte caps, bounded validation attempts `1..2`, optional token cost rates).
  - **Provider Abstraction & SSRF Protection (`app/services/ai/base.py`, `mock_provider.py`, `httpx_provider.py`):** Added `AIProvider` `Protocol`, typed retryable/permanent exception hierarchy with `.to_job_error()`, deterministic offline `MockAIProvider` (failure simulation modes, scripted responses, no fabricated billing tokens), and `HTTPXStructuredJsonProvider` reusing `validate_https_url_syntax`, `resolve_and_validate_host`, and `PinnedHttpsTransport` (`follow_redirects=False`, `trust_env=False`, `retries=0`, streamed byte cap, strict `application/json` validation, redacted errors).
  - **Prompt Registry, Secure Context & Strict Validation (`app/services/ai/prompts.py`, `context_builder.py`, `validator.py`, `app/schemas/ai.py`):** Registered versioned `integration_plan_draft` (`v1.0.0`), implemented pre-prompt double secret redaction, `<untrusted_source_data>` delimiter escaping, priority gap sorting, tiered deterministic truncation (`AIContextOverflowError`), strict `extra="forbid"` `IntegrationPlanDraft` (15 sections), and provenance validation blocking tampered `deterministic_status`, fabricated `requirement_id` / `doc_source_id` / file paths, and raw secret patterns.
  - **Observability, Bounded Repair & Persistence (`app/db/models/planning.py`, `alembic/versions/e8c3a519f702_phase_4_2_ai_plan_runs.py`, `app/services/ai/runner.py`):** Added `ai_plan_runs` table with `iap_app` grants (`alembic check` clean), `AIServiceRunner` enforcing at most 1 corrective retry on malformed/invalid structured output, `ai.run.succeeded`/`ai.run.failed` audit events without persisting raw prompts/keys, and unit + PostgreSQL integration tests (`162` backend pytest tests passing).
- **Milestone 4.3 (Completed — `345a94c`):** Implemented versioned `IntegrationPlan` generation, validation, persistence, APIs, and stale invalidation (`166` backend pytest tests passing).
- **Milestone 4.4 (Completed):** Implemented human review lifecycle, cryptographic approval ledger, approval-time concurrency/staleness enforcement, and retrieval enhancements (no automatic execution or Phase 4.5 UI yet):
  - **Immutable Ledger & Migration (`app/db/models/planning.py`, `alembic/versions/g2c4e6a81b3d_phase_4_4_plan_approvals.py`):** Added submission/decision tracking columns on `integration_plans` and created `plan_approvals` with canonical `approval_digest` + `plan_content_hash`, DB check constraint requiring non-empty reasons on `rejected`/`changes_requested`, least-privilege `SELECT, INSERT` grants for `iap_app`, and PostgreSQL `BEFORE UPDATE OR DELETE` trigger (`prevent_plan_approvals_mutation`) blocking row mutations even for privileged DB roles.
  - **Review & Approval Policy Service (`app/services/policy/approval_service.py`):** Implemented `PlanApprovalService`, `compute_plan_content_hash`, and `compute_approval_digest` enforcing `ready_for_review` / `changes_requested` -> `awaiting_approval` -> `approved` | `rejected` | `changes_requested`, `SELECT ... FOR UPDATE` on `IntegrationCase` & `IntegrationPlan`, post-lock idempotency replay, step-comment target validation, and approval-time freshness/fingerprint re-verification invalidating stale plans cleanly before `409 Conflict`.
  - **Stale Invalidation, APIs & Audit (`app/services/workflow/readiness.py`, `app/worker/handlers/analyse_gaps.py`, `app/worker/handlers/generate_plan.py`, `app/api/v1/planning.py`):** Added `POST /plans/{version}/submit`, `POST /plans/{version}/decisions`, `GET /plans/{version}/decisions`, and enhanced `GET /plans` / `/plans/current` / `/plans/{version}` with review metadata, `is_stale`, `approval_applicable_to_current_inputs`, and immutable `approvals` history, emitting `plan.submitted`, `plan.resubmitted`, `plan.approved`, `plan.rejected`, `plan.changes_requested`, `plan.approval_failed`, and `plan.approval_invalidated`. Verified (`171` backend pytest tests passing, `ruff`, `mypy` 159 files, `bandit` 25,324 LOC, `pip-audit`, `alembic check` clean).
- **Milestone 4.5 (Completed):** Implemented Frontend Gap Analysis & Plan Review Experience cleanly consuming Phase 4.1–4.4 APIs without automatic code generation or execution:
  - **Contracts & Planning API Client (`frontend/src/types/api.ts`, `frontend/src/api/planning.ts`, `frontend/src/components/ui/StatusBadge.tsx`, `frontend/src/features/planning/planningUtils.ts`):** Added `JobType` entries (`analyse_gaps`, `generate_plan`), typed `GapMatrixResponse`, all 15-section `IntegrationPlanDraft`, `IntegrationPlanSummary`, `IntegrationPlanResponse`, `PlanApprovalResponse`, `PlanDecisionListResponse`, status badge mappings, and workspace-scoped idempotent REST wrappers.
  - **Gap Analysis Experience (`frontend/src/features/planning/GapMatrixTab.tsx`):** Added `POST /gap-analysis` trigger with prerequisite readiness gates and active-job polling, 6-metric summary KPI cards, stale warning banners, search + status/category/confidence filtering with pagination, coverage limitations / unresolved conflict disclosure, classification rule rationale, and side-by-side Documentation Evidence (with validated jumps to `DocumentationTab`) and PHP Code Evidence.
  - **Plan Review & Approval Ledger (`frontend/src/features/planning/PlanReviewTab.tsx`, `frontend/src/pages/IntegrationDetailPage.tsx`, `frontend/src/features/documentation/DocumentationTab.tsx`):** Added `POST /plans` generation trigger, version selector (`GET /plans`, `/plans/current`, `/plans/{version}`), explicit historical/stale protections, all 15 `IntegrationPlanDraft` sections with epistemic classification tags, DAG dependency steps, Open Questions callout, advisory complexity disclaimer, explicit confirmation + mandatory reason/step-comment human review controls bound to `expected_plan_content_hash` and `Idempotency-Key`, self-approval indicators, read-only `viewer` enforcement, chronological immutable `PlanApproval` ledger display, Overview `Pipeline Readiness Summary` Stage 5–7 updates, and `?tab=documentation&sourceId=` source highlighting. Verified (`tsc --noEmit`, `eslint . --max-warnings=0`, `vitest run` **10 files / 37 tests passed** including `planning_workflow.test.tsx`, `vite build` clean). Next: **Phase 5 — Code Generation Engine & Sandboxed Execution** (gated strictly behind explicit human approval).

---

## Pre-Phase-5 Hardening & Product Experience Refinement Plan

- **Pre-Phase-5 Security & Contract Hardening (`a118e76`, `1ac3f75`):** Blocked manual `POST /workflow/transitions` jumps into `executing` and `completed` with `409 Conflict` + `case.transition_blocked` audit events (`app/services/workflow/service.py`), aligned frontend `RequirementCategory` and `GapEvidenceRef` TypeScript contracts verbatim with backend schemas, delivered reproducible synthetic demo fixtures & 12-item manual acceptance kit (`demo/manual-e2e/`), and recorded a verified live Chromium E2E walkthrough (`artifacts/demo/phase4-full-workflow-demo.webm`, `173` backend pytest tests & `38` frontend Vitest tests passing).
- **Product Experience Refinement Plan (`docs/product-experience-refinement.md` — Gate A Design Approved `4f1417b`, Gate B M1–M7 Implementing):** Completed screen-by-screen UI/backend audit and milestone implementation plan (**M1–M7**) to transform the UI from technical/JSON-heavy screens into an insight-first engineering assistant with progressive disclosure, explicit backend-backed source-precedence explanations, PHP `ComponentRelationship` flow visualization, reuse-vs-new decision grouping, and clear separation between human plan approval and future Phase 5 execution authorization.
  - **M1 Completed (Shared Design System & Progressive Disclosure — `c1ad08d`):** Added reusable `SummarySection`, `TechnicalDetails`, `EvidenceDrawer`, `ConfidenceIndicator`, `ConflictIndicator`, `SourceAttribution`, `LoadingState`, `ErrorState`, `KeyFindings`, `StatusSummary` components (`frontend/src/components/ui/`), keyboard-accessible progressive-disclosure CSS rules (`frontend/src/styles/global.css`), and `design_primitives.test.tsx` (`tsc --noEmit`, `eslint --max-warnings=0`, `11` Vitest files / `43` tests, `vite build` passed).
  - **M2 Completed (Documentation Intelligence & Unified ServiceSpec — `02a6f5d`):** Extended backend `ConflictRecord` / `ServiceSpec` schemas (`schemas/documentation.py`), normalizer (`SOURCE_PRECEDENCE_RULE`, `ConflictAlternativeEntry` attribution, `summarize_parse_result_contributions` per-source factual counts in `normalizer.py` & `analyse_docs.py`), and upgraded `EvidenceTrail`, `SourceExtractionList`, and `ServiceSpecViewer` with grouped `Evidence (N)` drawers, backend-driven precedence provenance, per-source extraction summaries, and collapsed technical raw JSON (`ruff`, `mypy`, `bandit`, `7` doc pytest tests, `tsc`, `eslint --max-warnings=0`, `11` Vitest files / `43` tests, `vite build` passed).
  - **M3 Completed (PHP Repository Intelligence & Application Code Map — `71ca2a7`):** Added `CodeFlowVisualizer` (filterable `CapabilityMap.relationships` flow view), `ReuseCandidateList` (confirmed services, HTTP clients, auth guards, and persistence models with uncertainty notes), structured Validation/Responses/Config/Coverage UI tables replacing all 4 raw `SafeJsonBlock` tabs in `RepositoryTab`, grouped `Evidence (N)` drawers, collapsed `CapabilityMap` raw JSON inside `TechnicalDetails`, and `repository_intelligence.test.tsx` (`tsc`, `eslint --max-warnings=0`, `12` Vitest files / `44` tests, `vite build` passed).
  - **M4 Completed (Decision-First Gap Analysis & Reuse Experience — `2c0c22b`):** Added `gapDecisionAdapter.ts` mapping all 6 deterministic `GapStatus` values into prioritized engineering actions (`Fix / Replace Conflict`, `Investigate / Clarify`, `Create New`, `Extend Existing`, `Reuse Confirmed`), updated `GapMatrixTab.tsx` with decision-summary strip, decision filter chips, priority-ordered requirement grouping, collapsed traceability/engine metadata inside `TechnicalDetails`, and `gap_decision_adapter.test.ts` (`tsc`, `eslint --max-warnings=0`, `13` Vitest files / `47` tests, `vite build` passed).
  - **M5 Completed (Work-Proposal IntegrationPlan Review — `d3ad47c`):** Updated `PlanReviewTab.tsx` with compact `StatusSummary` strip, collapsed traceability/provider fingerprints inside `TechnicalDetails`, explicit `Confirmed in Repository` vs. `Proposed New File` / `Modify` badges, collapsed technical specifications (`8–11`, `12–13`) and raw `plan_json` drawer, and collapsed cryptographic binding hashes on approval cards (`tsc`, `eslint --max-warnings=0`, `13` Vitest files / `47` tests, `vite build` passed).
  - **M6 Completed (Governance & Future Execution Experience — `fddbb80`):** Added `ExecutionGovernanceStepper.tsx` presenting the honest 6-stage lifecycle (`AI Proposal` -> `Human Plan Approval` -> non-interactive `Phase 5 Planned` stages 3–6) with explicit non-execution disclosure, stale/rejected Stage 2 feedback, and `governance_lifecycle.test.tsx` (`tsc`, `eslint --max-warnings=0`, `14` Vitest files / `49` tests, `vite build` passed).
  - **M7 Completed (Executive Overview, Polish & Live Verification):** Upgraded `IntegrationDetailPage.tsx` Overview with factual `Executive Key Findings` cards (`KeyFindings`), crisp goal header, collapsed `Case Settings, Constraints JSON & Edit Fields` inside `TechnicalDetails`, responsive `.kpi-grid`/`.kpi-card` layout (`global.css`), and `executive_overview.test.tsx`; verified full backend (`173` pytest tests, `ruff`, `mypy`, `bandit`, `pip-audit`, `alembic check`), full frontend (`tsc`, `eslint --max-warnings=0`, `15` Vitest files / `50` tests, `vite build`), and live Chromium E2E walkthrough (`artifacts/demo/phase4-refined-workflow-demo.webm`).

---

## Phase 5 Progress (Controlled Implementation & Execution — Technical Design Complete)

- **Architecture & Technical Design (`docs/phase-5-controlled-execution.md`, `ADR-022`):** Completed full Phase 5 execution architecture without starting implementation:
  - **Codebase Audit:** Confirmed existing reusable primitives (`StorageService` root-jailed SHA-256 archives, `zip_security.py`, `DockerPhpAstRunner` bounded streaming sandbox, `ExecutionWorker` `FOR UPDATE SKIP LOCKED` leases, `AIProvider`/`AIServiceRunner`, `PlanApprovalService.check_plan_freshness()`, append-only `AuditService`) and documented gaps (no Git/worktree manager yet because repos are ZIP-ingested with `.git/` stripped; manual `/workflow/transitions` must lock down `executing`/`completed` edges; `PlanApproval` authorizes the plan, not autonomous execution).
  - **5-Stage Architecture & Roadmap (Milestones 5.1–5.5):** Designed Stage 1 Execution Preflight (`execution_binding_digest`), Stage 2 ZIP-snapshot isolated local Git baseline + branch worktrees, Stage 3 deterministic pre-implementation `ReuseAnalysisService` (`extend_existing` / `reuse_utility` / `new_component`) + structured JSON search/replace patch engine (`StructuredFilePatch`), Stage 4 separate hardened `--network=none` `iap-php-exec-sandbox` container (zero Composer scripts, `php -l`, static analysis, offline mock PHPUnit, security diff scan, <=2 bounded repairs), Stage 5 diff/artifact assembly + append-only `execution_decisions` acceptance ledger (`accepted`/`rejected`), with zero auto-merge or deployment.

---

## Post-Phase-1 Improvement Roadmap

### Priority B — Mature Product Hardening (Alongside or After Phase 2)
1. **Better Authentication Sessions:** Secure refresh-token cookies, token rotation, and explicit session revocation beyond in-memory JWTs.
2. **Stronger Authentication Protection:** Login rate limiting, brute-force lockout/backoff, and JWT signing-key rotation (`kid`).
3. **Better Worker Monitoring:** Dedicated worker metrics view (queued count, active workers, failed jobs, average runtime, recovery backlog, retry statistics).
4. **Better Database Reliability:** Scheduled off-volume database backups, automated restoration drills, database health alerts, and connection-pool telemetry.
5. **Expanded Testing:** Automated axe/WCAG accessibility checks, extended concurrency soak tests, performance benchmarks, realistic multi-worker crash simulations, and CI branch-protection gates.
6. **Workspace Administration:** Workspace creation, member invitations, role assignment updates, and member removal endpoints + UI.

### Priority C — Core Integration Scaling Enhancements (Driven by Evaluation Results)
- Additional repository languages beyond Python/FastAPI and additional API spec formats.
- Improved code/documentation retrieval relevance and AI planning accuracy.
- Integration-specific test generation, advanced patch validation, stronger Docker sandbox isolation, provider-specific credential vaults, large-repo performance optimization, and production deployment observability.
