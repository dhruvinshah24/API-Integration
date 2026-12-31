# System Architecture

**Primary Source:** `reference/final_report.pdf`  
**Status:** Phase 0 Approved Architecture (Milestones 1.1–1.6 Implemented)

Labels used throughout this document:
- **[From Report]** — Directly required by `final_report.pdf`.
- **[Recommendation]** — Engineering design recommendation.
- **[Approved Decision]** — Explicitly approved during Phase 0 review.

---

## 1. Architectural Style & Topology

Phase 5.1 adds a synchronous preflight and authorization path to the FastAPI service. A case-row lock serializes authorizations, and PostgreSQL stores the approval and snapshot binding. The service materializes the verified ZIP in a per-run storage directory. Job scheduling and a Git-backed editing workspace are reserved for later milestones. See [Phase 5.1](phase-5-controlled-execution.md#milestone-51--execution-preflight-authorization-and-isolated-snapshots).

- **[From Report]** Modular FastAPI monolith (`backend/app`) paired with a separate execution worker process (`backend/app/worker`), a React + TypeScript dashboard (`frontend/`), PostgreSQL database, and protected local file storage.
- **[From Report]** No Kubernetes, microservices, Redis, LangGraph, or vector databases in v1. Use PostgreSQL full-text search (`TSVECTOR`) for documentation section lookup.
- **[Approved Decision]** The separate execution worker polls PostgreSQL using `SELECT ... FOR UPDATE SKIP LOCKED` with job leasing, heartbeats, bounded retries, abandoned-job recovery, and idempotency keys.

```text
+-----------------------------------------------------------------------------+
|  React + TypeScript Dashboard (Vite + TanStack Query)                       |
|  Auth | Cases | Docs & Spec | Code Map | Gaps | Plan Review | Exec & Report |
+--------------------------------------+--------------------------------------+
                                       | HTTPS / JSON + JWT + Idempotency-Key
                                       v
+-----------------------------------------------------------------------------+
|  FastAPI Backend (Modular Monolith - Python 3.12)                           |
|  - Auth & Workspace RBAC       - Integration Case & Workflow State Machine  |
|  - Doc Ingestion & ServiceSpec - AST Repo Analyser (samples/ in MVP)        |
|  - Gap & Planning Engine       - Policy Gatekeeper & Audit Service          |
|  - LLM Provider Adapter (MockLLMClient initially)                           |
+-------------------+---------------------------------+-----------------------+
                    |                                 |
        State, Jobs |                                 | Content-addressed
        & Audit     v                                 v artifacts (SHA-256)
      +--------------------------+       +------------------------------------+
      | PostgreSQL               |       | Protected File Storage             |
      | - Cases, Versions        |       | - Raw Docs & Parsed Sections       |
      | - Approvals, Audit Log   |       | - Read-Only Repo Snapshots         |
      | - Jobs (SKIP LOCKED)     |       | - Structured Patches & Test Logs   |
      +-------------+------------+       +-----------------+------------------+
                    ^                                      ^
                    | Poll & Lease Jobs                    | Worktrees & Artifacts
                    | (Heartbeats + Recovery)              |
+-------------------+--------------------------------------+------------------+
|  Trusted Execution Worker Process                                           |
|  - Job Poller & Lease Manager                                               |
|  - Git Worktree Manager (branches off analysed commit)                      |
|  - Structured Patch Engine & Boundary Validator                             |
|  - Sandbox Orchestrator -------> [ Restricted Docker Sandbox Container ]    |
|    (outside sandbox)             (non-root, mem/CPU cap, NO docker.sock)    |
+-----------------------------------------------------------------------------+
```

---

## 2. Core Modules & Responsibilities

| Module | Responsibility | Origin |
| :--- | :--- | :--- |
| `api/v1` | HTTP routing, Pydantic validation, JWT + RBAC enforcement, `Idempotency-Key` handling. | **[From Report]** / **[Approved Decision]** |
| `core` | Environment config, structured JSON logging with correlation IDs, password hashing, JWT utilities. | **[Approved Decision]** |
| `db` | SQLAlchemy 2.x async/sync models, Alembic migrations, repository/DAO helpers. | **[From Report]** |
| `services/workflow` | Explicit Python state machine, legal transition guards, stale-plan invalidation, job enqueue/lease/recovery logic. | **[From Report]** / **[Approved Decision]** |
| `services/ingestion` | Safe HTTPS fetcher (SSRF/size/timeout guards), file intake, OpenAPI/Postman/PDF/HTML/Markdown parsers, section FTS indexing. | **[From Report]** |
| `services/spec` | Deterministic multi-source normalization & enrichment into versioned `ServiceSpec` (`OpenAPI > Postman > Markdown > HTML > PDF`) with `documented`/`inferred`/`unknown` tags and explicit `ConflictRecord` tracking (compatible with future bounded-AI enrichment). | **[From Report]** |
| `services/analysis` | Restricted `nikic/php-parser` (`php:8.3-cli-alpine`) AST runner with streaming output caps, static `composer.json` compatibility resolution, secret-redacting `GenericPhpAdapter`, and evidence-backed `CapabilityMap` generation. | **[From Report]** / **[Approved Decision]** |
| `services/planning` | Rule-based `GapMatrix` matcher + AI planning agent producing validated ordered task graphs. | **[From Report]** |
| `services/policy` | Human-only approval enforcement, `(doc_hash, commit_sha, plan_version)` binding, execution preflight & acceptance ledger (`PlanApprovalService`, Phase 5 `ExecutionPreflightService` / `ExecutionReviewService`). | **[From Report]** / **[Approved Decision]** |
| `services/ai` | Configurable `LLMClient` adapter. Uses `MockLLMClient` until external LLM provider is company-approved. | **[Approved Decision]** |
| `services/storage` | Content-addressed local artifact storage with strict root-jail & symlink-escape checks. | **[From Report]** / **[Approved Decision]** |
| `services/audit` | Append-only audit event writer and Stage 10 Delivery Report assembler. | **[From Report]** / **[Approved Decision]** |
| `worker` | Separate process polling `jobs`, managing Git worktrees, applying validated structured search/replace patches, orchestrating restricted Docker test containers, and running <=3 bounded repairs. | **[From Report]** / **[Approved Decision]** |

---

## 3. 10-Stage Data Flow **[From Report]**

1. **Stage 1 — Integration Request Intake:** Creates `IntegrationCase` (goal, constraints, doc refs, repo ref); pauses if required inputs are missing.
2. **Stage 2 — Documentation Ingestion:** Stores raw docs in protected storage (`SHA-256`) and sectioned text with source pointers (`page`, `heading`, `schema_path`) in PostgreSQL.
3. **Stage 3 — Service Specification:** Produces versioned `ServiceSpec` JSON combining OpenAPI, Postman, Markdown, HTML, and PDF facts (`required_headers`, `rate_limits`, `pagination`, `error_formats`, `constraints`, `conflicts`, `unknown_fields`) where every fact links to source evidence without fabricating missing behaviour.
4. **Stage 4 — Existing Codebase Analysis:** Validates uploaded ZIPs, public GitHub ZIPs, and local folder snapshots through the same repository ingestion service. The worker excludes `.env*`, keys, and vendor files, scans read-only source via an ephemeral `--network=none` `nikic/php-parser` container, and produces a versioned `CapabilityMap` with redacted `file:line` evidence and coverage limitations. `reconcile_case_readiness` advances `spec_ready -> repo_analysed` once both `ServiceSpec` and `CapabilityMap` exist.

   For folder uploads, the browser provides paths relative to the selected directory. The server validates the workspace and streams the multipart data into a unique staging directory under its storage root. It builds a deterministic ZIP with sorted entries, retains only the paths of excluded files, and publishes through the same content-addressed archive store. Folder uploads record `origin_kind=folder_upload`, the selected root name, the archive SHA-256, and the per-file SHA-256 manifest. ZIP and GitHub uploads also record per-file digests for new snapshots. Existing records retain their original manifests.
5. **Stage 5 — Integration Gap Analysis:** Compares `ServiceSpec` vs `CapabilityMap` -> `GapMatrix` (`already supported`, `partially supported`, `missing`, `conflicting`, `unknown`).
6. **Stage 6 — AI Integration Planning:** Generates validated `IntegrationPlan` task graph with affected files, dependencies, evidence refs, risks, and test plan.
7. **Stage 7 — Human Review & Approval:** Developer approves/rejects/edits/comments per task. Decisions bind to `(doc_hash, commit_sha, plan_version)`.
8. **Stage 8 — Controlled Implementation (`docs/phase-5-controlled-execution.md`, `ADR-022`):** Separate explicit execution request passes cryptographic preflight (`execution_binding_digest`), materializes an immutable ZIP baseline snapshot into an isolated local Git worktree (`workspaces/<ws_id>/executions/<run_id>/worktree`), runs deterministic `ReuseAnalysisService` per step, applies strict structured JSON search/replace patches (`StructuredFilePatch`) bound to `affected_files` and `before_sha256`, and commits per-step checkpoints without touching uploaded source archives or platform files.
9. **Stage 9 — Testing & Controlled Repair (`docs/phase-5-controlled-execution.md`):** Dedicated `--network=none` `iap-php-exec-sandbox` container (separate from read-only `iap-php-ast-parser`) executes scope audit, `php -l`, static analysis, offline mock PHPUnit suites, and security diff scans without running Composer scripts (max 2 bounded repair attempts per step; scope expansion halts safely).
10. **Stage 10 — Delivery & Audit (`docs/phase-5-controlled-execution.md`):** Persists complete `git diff`, file-change matrix, validation summaries, scrubbed logs, and `execution_decisions` (`accepted`/`rejected`) immutable ledger. No auto-merge or production deploy.

---

## 4. Proposed Directory Structure **[Recommendation]**

```text
integration-automation-platform/
├── reference/final_report.pdf
├── docs/
│   ├── architecture.md
│   ├── security-model.md
│   ├── api-contracts.md
│   ├── decisions.md
│   └── PROJECT_PROGRESS.md
├── samples/                          # Controlled synthetic target repos & mock APIs
├── backend/
│   ├── pyproject.toml
│   ├── alembic.ini
│   ├── alembic/versions/
│   ├── app/
│   │   ├── main.py
│   │   ├── core/
│   │   ├── db/
│   │   ├── schemas/
│   │   ├── api/v1/
│   │   ├── services/
│   │   └── worker/
│   └── tests/
├── frontend/
│   ├── package.json
│   ├── tsconfig.json
│   ├── vite.config.ts
│   └── src/
├── docker/
│   ├── php-ast-parser/                # Pinned PHP 8.3 + nikic/php-parser AST scanner
│   └── postgres/init/01_init_roles_and_dbs.sh
├── docker-compose.yml
├── .env.example
└── .gitattributes
```

---

## 5. Database Foundation (Implemented in Milestone 1.2)

- **PostgreSQL 16 (`docker-compose.yml`):** Development-only `postgres:16-alpine` service bound exclusively to `127.0.0.1:5432` with named volume `postgres_data`, `pg_isready` health check, and memory limits (`384m` max / `128m` reserved) tuned for the local 1.92 GiB Docker Engine.
- **Dual Database Roles:**
  - `iap_migrator` (owner role, `MIGRATION_DATABASE_URL`): Used exclusively by Alembic to create/alter schemas and apply `GRANT`/`REVOKE` rules.
  - `iap_app` (restricted runtime role, `DATABASE_URL`): Used by FastAPI and the worker. Has `SELECT, INSERT, UPDATE, DELETE` on mutable Phase 1 tables (`users`, `workspaces`, `workspace_members`, `integration_cases`, `jobs`, `idempotency_keys`), **`SELECT, INSERT` ONLY on `audit_events`**, `SELECT` only on `alembic_version`, and no DDL (`CREATE`/`DROP`) rights.
- **SQLAlchemy 2.x + `psycopg[binary]` (`backend/app/db/`):** Sync engine with `pool_pre_ping=True`, `sessionmaker` (`expire_on_commit=False`), `get_db()` cleanup generator, and 7 foundational ORM models discovered by `alembic/env.py`.
- **Isolated Testing:** `iap_test_db` is provisioned alongside `iap_db` so migration `downgrade`/`upgrade` and permission tests never touch development data.

---

## 6. Workflow State Machine, Jobs, Idempotency & Audit (Implemented in Milestone 1.5)

- **Workflow State Machine (`services/workflow/`):** Explicit `WorkflowState` graph mapping 14 states across stages `1..10` (`intake`, `needs_clarification`, `docs_ingested`, `spec_ready`, `repo_analysed`, `gaps_identified`, `plan_ready`, `awaiting_approval`, `approved`, `stale`, `executing`, `completed`, `failed`, `cancelled`). Transitions lock the case row (`SELECT ... FOR UPDATE`), verify optional `expected_state` / `expected_doc_hash` / `expected_commit_sha`, enforce `ALLOWED_TRANSITIONS`, and commit an `AuditEvent` atomically.
- **Job Lifecycle (`services/jobs/`):** Manages `queued -> running -> succeeded|failed|queued` transitions, `attempts`/`max_attempts` bounds, safe `queued`-only cancellation, and workspace-scoped queries. Actual background polling/execution runs in Milestone 1.6.
- **Atomic Idempotency (`services/idempotency/`):** Computes canonical SHA-256 `request_hash` scoped to `(user_id, endpoint, idempotency_key)`. Same payload replays the stored `202` response (`X-Idempotency-Replayed: true`); differing payload emits `idempotency.conflict` and returns `409 Conflict`. Concurrent duplicates racing on `uq_idempotency_user_endpoint_key` roll back the uncommitted `Job` cleanly and replay the winner's committed response.
- **Append-Only Audit Service (`services/audit/`) & Auth Auditing (`services/auth/`):** Exposes `INSERT` and `SELECT` operations only, attaches `correlation_id`, scrubs sensitive keys/patterns, and atomically persists `auth.login.succeeded`, `auth.login.failed`, `case.*`, `job.*`, and `idempotency.conflict` events alongside structured JSON logs (`SecretRedactionFilter` + `JsonLogFormatter`).

---

## 7. Separate Execution Worker & Recovery (Implemented in Milestone 1.6)

- **Entrypoint (`python -m app.worker`):** Independent process (`app/worker/runner.py`, `__main__.py`) using the restricted `iap_app` DB role and lightweight connection pool (`worker_db_pool_size=2`).
- **Atomic Claiming (`app/worker/lease_service.py`):** Claims queued jobs (`attempts < max_attempts`) with PostgreSQL `SELECT ... FOR UPDATE SKIP LOCKED`, increments `attempts`, sets `lease_owner` + `lease_expires_at` + `heartbeat_at`, emits `job.claimed`, and commits immediately so no DB row locks are held during execution.
- **Heartbeat & Stale-Ownership Guard:** Background heartbeat thread renews `lease_expires_at` via atomic `UPDATE ... WHERE id = :id AND status = 'running' AND lease_owner = :worker_id AND lease_expires_at > now()`. Completion (`complete_job_success`) and failure handling check the exact same active-lease condition so stale workers are rejected.
- **Abandoned-Job Recovery:** `recover_expired_leases` scans `status = 'running' AND lease_expires_at <= now()` with `FOR UPDATE SKIP LOCKED`, re-queuing if `attempts < max_attempts` or failing if exhausted, recording `job.recovered`.
- **Handler Registry (`app/worker/registry.py`, `handlers/dummy.py`):** Registers only harmless deterministic `dummy_noop` in Milestone 1.6 (no shell, filesystem, network, or AI code execution).
- **Graceful Shutdown:** Handles `SIGINT`/`SIGTERM`, stops claiming new jobs, aborts sleeping/running steps via `JobExecutionContext`, releases unfinished jobs back to `queued`, and emits `worker.stopped`.

---

## 8. React Dashboard & Client Architecture (Implemented in Milestone 1.7)

- **SPA Stack (`frontend/`):** React 18, TypeScript (strict mode), React Router v6, TanStack Query v5, and Lucide icons, served by Vite with a `/api` proxy to `http://127.0.0.1:8000`.
- **In-Memory Auth & Protected Routing (`src/auth/`):** Access tokens are held exclusively in React memory (never `localStorage`), attached via `Authorization: Bearer <token>` in `src/api/client.ts`. Full page reloads require signing in again until refresh-token cookies are introduced in a later phase.
- **Workspace Isolation (`X-Workspace-Id`):** Every workspace-scoped API call injects `X-Workspace-Id`. Switching workspaces clears workspace-scoped TanStack Query caches (`integrations`, `integration`, `workflow`, `jobs`, `audit`, `overview`); logging out clears the entire query cache.
- **Role-Aware UI (`admin`, `developer`, `viewer`):** Mutating controls (create/edit integration, workflow transitions, enqueue/cancel/retry job) are hidden or disabled for `viewer` roles while the backend remains the authoritative RBAC boundary.
- **Idempotency & Smart Polling (`src/features/jobs/`, `src/pages/JobsPage.tsx`):** Job submissions generate a UUID `Idempotency-Key` and reuse the exact same key when retrying a failed submission; changing job inputs rotates the key. TanStack Query polls at `1500ms` only while `queued` or `running` jobs are present and stops when terminal.
- **Secret Masking (`src/components/common/SafeJsonBlock.tsx`):** Recursively masks secret-like keys (`token`, `secret`, `password`, `api_key`, `authorization`, `key`) before rendering JSON payloads in case, job, and audit views.
