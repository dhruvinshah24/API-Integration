# Manual End-to-End Demo & Acceptance Testing Guide

This guide allows any reviewer or tester (no coding knowledge required) to reproduce the full Phase 1–4 platform workflow locally using synthetic fixtures and verify every expected outcome.

---

## 1. Local Prerequisites & Startup

Ensure you are working inside the **Phase 2+ repository directory** (`integration-automation-platform-phase2`):

1. **PostgreSQL & Database Migrations:**
   - Start PostgreSQL (`docker compose up -d postgres` if not already running).
   - From `backend/`:
     ```powershell
     .\.venv\Scripts\python.exe -m alembic upgrade head
     .\.venv\Scripts\python.exe -m app.db.seed
     ```
2. **Backend API (`http://127.0.0.1:8000`) & Worker:**
   - Terminal 1 (from `backend/`):
     ```powershell
     .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
     ```
   - Terminal 2 (from `backend/`):
     ```powershell
     .\.venv\Scripts\python.exe -m app.worker
     ```
   - Verify AI mode defaults to offline `mock` (`AI_PROVIDER=mock` in `.env`, no paid API keys required).
3. **Frontend (`http://127.0.0.1:5173`):**
   - Terminal 3 (from `frontend/`):
     ```powershell
     npm.cmd run dev -- --host 127.0.0.1 --port 5173
     ```
4. **Development Accounts:**
   - Seeded workspace: `Development Workspace` (`dev-workspace`)
   - Developer account: `dev@local.dev`
   - Admin account: `admin@local.dev`
   - Viewer (read-only) account: `viewer@local.dev`
   - Use the development password configured in your local `DEV_SEED_PASSWORD` environment variable (or the development default documented in `backend/app/db/seed.py`).

---

## 2. Step-by-Step UI Walkthrough

1. Open `http://127.0.0.1:5173/login` in Chrome and sign in as `dev@local.dev`.
2. Verify **Workspace Overview** shows `API Health: ok` and `Backend & PostgreSQL: ok`.
3. Click **New Integration**, enter:
   - **Title:** `Payments API Integration Demo`
   - **Goal:** `Integrate Acme Payments Gateway API into the Laravel billing service.`
   Click **Create Integration Case**.
4. Open **Documentation & Spec**, select `demo/manual-e2e/payments-api-openapi.yaml`, click **Upload Selected Documentation**, then click **Run Documentation Analysis**. Wait for `Acme Payments Gateway API` to appear.
5. Open **PHP Repo & Code Map**, select `demo/manual-e2e/sample-php-application.zip`, click **Upload PHP ZIP**, then click **Run PHP AST Analysis**. Wait for the `laravel` `CapabilityMap` badge and routes table to render.
6. Open **Gap Analysis**, click **Run Gap Analysis**, and wait for `GapMatrix v1`. Verify KPI totals (`26`, `4`, `8`, `1`, `1`, `12 / 0`) and expand item rationale & side-by-side evidence.
7. Open **Plan Review**, click **Generate Integration Plan**, wait for `IntegrationPlan v1` (`10` steps, `15` sections, `Q-01` open question, `mock / mock-planner-v1`).
8. Click **Submit for Review** -> **Confirm Submit Plan v1** (status becomes `awaiting approval`).
9. Click **Approve Plan** -> enter optional note -> **Confirm approved** -> verify `approved`, `Applicable to current inputs`, `Self-approved (same user)` (if approved by the same submitter), and return to **Overview** to confirm `Plan v1 Approved`.

---

## 3. Formal Manual Acceptance Checklist (12 Tests)

Check `[x]` Pass or Fail as you verify each scenario against [`expected-results.json`](./expected-results.json) and [`expected-results.md`](./expected-results.md).

### Test T-01 — Upload Documentation
- **Preconditions:** Signed in as `dev@local.dev`; new case `Payments API Integration Demo` open at `Stage 1 / 10`.
- **Action:** In **Documentation & Spec**, choose `demo/manual-e2e/payments-api-openapi.yaml` and click **Upload Selected Documentation**.
- **Expected UI Result:** File appears in Uploaded Sources list with filename `payments-api-openapi.yaml`, type `openapi_yaml`, and status `uploaded` (no error banner).
- **Expected Backend State:** `POST /api/v1/integrations/{id}/documentation` returns `201`; SHA-256 blob persisted in local storage root.
- **Result:** `[ ] Pass`  `[ ] Fail`

### Test T-02 — Verify Unified ServiceSpec
- **Preconditions:** Test T-01 completed (`payments-api-openapi.yaml` uploaded).
- **Action:** Click **Run Documentation Analysis** and wait for job completion.
- **Expected UI Result:** ServiceSpec displays title `Acme Payments Gateway API (2026-01)`, base URL `https://api.payments.example.test/v1`, auth scheme `BearerAuth` (`documented`), `2` required headers (`X-Idempotency-Key`, `X-Webhook-Signature`), `5` endpoints, and `3` error formats without raw JSON clutter.
- **Expected Backend State:** `analyse_docs` job `succeeded`; `ServiceSpecification` `v1` saved (`doc_bundle_hash` starts with `2906e93dea42...`); case moves to `spec_ready`.
- **Result:** `[ ] Pass`  `[ ] Fail`

### Test T-03 — Upload PHP Repository
- **Preconditions:** Signed in as `dev@local.dev`; case open.
- **Action:** In **PHP Repo & Code Map**, select `demo/manual-e2e/sample-php-application.zip` and click **Upload PHP ZIP**.
- **Expected UI Result:** Repository archive card shows `sample-php-application.zip` with `8` indexed files and `0` excluded files.
- **Expected Backend State:** `POST /api/v1/integrations/{id}/repository` returns `201`; ZIP validated by `SafeZipInspector` without symlinks or `.git/`.
- **Result:** `[ ] Pass`  `[ ] Fail`

### Test T-04 — Verify Framework Detection & CapabilityMap
- **Preconditions:** Test T-03 completed (`sample-php-application.zip` uploaded) and Test T-02 ServiceSpec exists.
- **Action:** Click **Run PHP AST Analysis** and wait for completion.
- **Expected UI Result:** `CapabilityMap v1` displays framework badge **`laravel`**, `7` analyzed PHP files, `3` routes (`POST /v1/payments`, `GET /v1/payments/{id}`, `POST /v1/webhooks/payments`), `2` controllers, `1` model (`Payment` / `payments`), `1` outbound HTTP client, and `2` auth guards (`auth:sanctum`, `signed`).
- **Expected Backend State:** `analyse_repo` job `succeeded`; ephemeral `--network=none` Docker parser completed cleanly; case advances to `repo_analysed` (`Stage 4 / 10`).
- **Result:** `[ ] Pass`  `[ ] Fail`

### Test T-05 — Run Deterministic GapMatrix
- **Preconditions:** ServiceSpec v1 and CapabilityMap v1 both exist (`Stage 4`).
- **Action:** Open **Gap Analysis**, click **Run Gap Analysis**, and wait for completion.
- **Expected UI Result:** Displays `GapMatrix v1` (`valid`, `laravel`) and exact summary counts: Total `26`, Already Implemented `4`, Partially Implemented `8`, Missing `1`, Conflicting `1`, Needs Investigation / Undetermined `12 / 0`.
- **Expected Backend State:** `analyse_gaps` job `succeeded`; `GapMatrixRecord` `v1` saved (`input_fingerprint` starts with `12982b1bf05f...`); case transitions to `gaps_identified` (`Stage 5 / 10`).
- **Result:** `[ ] Pass`  `[ ] Fail`

### Test T-06 — Inspect Evidence & Filtering
- **Preconditions:** Test T-05 completed (`GapMatrix v1` loaded).
- **Action:** Filter Gap status to `conflicting_implementation` (expect `REQ-EP-3DC0A366F1`), clear filters, search `REQ-AUTH-F0ADAB8F6E`, expand **Classification Rule**, and click **Inspect Source in Documentation** on `REQ-EP-81B5FD881E`.
- **Expected UI Result:** Each requirement displays side-by-side Documentation Evidence and PHP Code Evidence (`file:line` + scrubbed code snippet), exact `matching_rule_id`, and jumping via **Inspect Source in Documentation** switches to **Documentation & Spec** highlighting `payments-api-openapi.yaml`.
- **Expected Backend State:** Read-only `GET /gaps` queries succeed with `200`; zero state mutations occur.
- **Result:** `[ ] Pass`  `[ ] Fail`

### Test T-07 — Generate IntegrationPlan (`MockAIProvider`)
- **Preconditions:** Valid `GapMatrix v1` present (`Stage 5`).
- **Action:** Open **Plan Review** and click **Generate Integration Plan**.
- **Expected UI Result:** Displays `IntegrationPlan v1` with badge `ready for review`, provider `mock / mock-planner-v1`, all 15 sections, `10` dependency-ordered steps (`STEP-01`..`STEP-10`), `Q-01` blocking open question, and complexity estimate disclaimer (`medium`, `2-4` days, `Advisory Estimate Only`).
- **Expected Backend State:** `generate_plan` job `succeeded`; `IntegrationPlan` `v1`, `10` `PlanStep` rows, and `AiPlanRun` persisted; case transitions to `plan_ready` (`Stage 6 / 10`).
- **Result:** `[ ] Pass`  `[ ] Fail`

### Test T-08 — Submit Plan for Human Review
- **Preconditions:** `IntegrationPlan v1` is current and `ready_for_review`.
- **Action:** Click **Submit for Review**, enter an optional note, and click **Confirm Submit Plan v1**.
- **Expected UI Result:** Status updates to `awaiting approval`; governance panel displays **Approve Plan**, **Request Changes**, and **Reject Plan** buttons.
- **Expected Backend State:** `POST /plans/1/submit` returns `200`; `submitted_by` and `submitted_at` set; case moves to `awaiting_approval` (`Stage 7 / 10`); `plan.submitted` audit event recorded.
- **Result:** `[ ] Pass`  `[ ] Fail`

### Test T-09 — Approve or Reject Decision Validation
- **Preconditions:** Plan v1 is `awaiting_approval`.
- **Action:**
  - *(a)* Click **Reject Plan** and submit with an empty reason -> confirm validation error blocks submission without losing focus. Cancel, then click **Approve Plan**, enter a note, and click **Confirm approved**.
  - *(b Optional)* On a separate test case, test **Request Changes** with a mandatory reason + optional `STEP-01` step comment -> resubmit -> approve.
- **Expected UI Result:** Blank rejection/change-request reason shows inline validation error; Approval updates banner to `Recorded "approved" decision for Plan v1`, displays `approved` badge, `Yes` for `Approval Applicable Now`, and `Self-approved (same user)` if submitter == decider.
- **Expected Backend State:** Blank non-approval returns `422` (or blocked client-side); valid `POST /plans/1/decisions` returns `201`; case transitions to `approved`; zero code execution occurs.
- **Result:** `[ ] Pass`  `[ ] Fail`

### Test T-10 — Inspect Immutable Approval History
- **Preconditions:** Plan v1 approved in Test T-09.
- **Action:** Scroll to **Immutable Approval Ledger (v1)** on **Plan Review** tab and also verify **Overview** tab readiness card.
- **Expected UI Result:** Ledger shows `Plan v1`, `approved`, `Applicable to current inputs`, truncated `approval_digest` (`010b060133fe...`) and `plan_content_hash` (`2e363ce8ee00...`), submitter/decider IDs, and **zero Edit or Delete buttons**. Overview shows `Plan v1 Approved`.
- **Expected Backend State:** `GET /plans/1/decisions` returns `1` append-only `PlanApproval` row protected by PostgreSQL `BEFORE UPDATE OR DELETE` trigger (`prevent_plan_approvals_mutation`).
- **Result:** `[ ] Pass`  `[ ] Fail`

### Test T-11 — Source Update & Stale Invalidation
- **Preconditions:** Use a dedicated secondary test case (`Payments API Stale Verification Demo`) approved through Test T-09 so your primary case remains intact.
- **Action:** Open **Documentation & Spec**, upload `demo/manual-e2e/payments-api-update.md`, click **Re-run Documentation Analysis**, then return to **Plan Review** -> click **Inspect Latest Historical Version (v1)**.
- **Expected UI Result:** Displays warning banner **`Plan v1 is STALE`** and **`Approval not applicable to current inputs`**, governance buttons (`Submit` / `Approve`) are removed/disabled, and the historical ledger entry now displays **`Not applicable to current inputs`**.
- **Expected Backend State:** Case transitions to `stale` (`Stage 7`); `plan.approval_invalidated` audit event persisted; `approval_applicable_to_current_inputs` becomes `false`.
- **Result:** `[ ] Pass`  `[ ] Fail`

### Test T-12 — Unauthorized & Invalid Transition Controls
- **Preconditions:** Signed in as `viewer@local.dev` (for RBAC test) AND signed in as `dev@local.dev` (for manual transition guard test).
- **Action:**
  - *(a)* As `viewer@local.dev`, open `Payments API Integration Demo` across **Documentation**, **Repository**, **Gap Analysis**, **Plan Review**, and **Workflow** tabs.
  - *(b)* Open **Workflow** tab as `dev@local.dev` on an `approved` case and inspect allowed transition buttons; optionally attempt `POST /api/v1/integrations/{id}/workflow/transitions` with `{"target_state": "executing"}`.
- **Expected UI Result:** Viewer sees read-only banners and zero mutating buttons (Upload, Run Analysis, Generate Plan, Submit, Approve/Reject, Transition). On the `approved` case **Workflow** tab, **`executing`** and **`completed`** are NOT offered as manual transitions.
- **Expected Backend State:** Any viewer mutation returns `403`; any direct `POST /workflow/transitions` targeting `executing` or `completed` returns **`409 Conflict`** and emits `case.transition_blocked`.
- **Result:** `[ ] Pass`  `[ ] Fail`

---

## 4. Troubleshooting Quick Reference

- **Jobs stay `queued`:** Ensure Terminal 2 (`python -m app.worker`) is running and inspect that only one Phase 4 worker process is polling (`handlers: ["analyse_docs", "analyse_gaps", "analyse_repo", "dummy_noop", "generate_plan"]`).
- **PHP AST Analysis fails:** Verify Docker Desktop is running and `iap-php-ast-parser:1.0.0` is built (`docker images | Select-String iap-php-ast-parser`).
- **Page reload logs you out:** Expected Phase 1 security behavior — JWT tokens live strictly in React memory; sign back in at `/login`.
