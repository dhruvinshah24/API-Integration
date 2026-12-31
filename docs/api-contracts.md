# Backend API Contracts

**Primary Source:** `reference/final_report.pdf` (Section 06) + Phase 0 Refinements  
**Base Path:** `/api/v1`  
**Status:** Phase 1, Phase 2 & Milestones 3.1–3.2 Complete (`OpenAPI 3.x`, `PDF`, `Postman v2.0/v2.1`, `Markdown`, `HTML`, `Safe HTTPS URL Fetch`, `Unified Multi-Source ServiceSpec Enrichment`, `Hardened PHP ZIP Ingestion`, and `Restricted PHP AST Parser + Generic CapabilityMap`; Milestones 3.3–3.4 & Phases 4–6 Planned)

---

## 1. Cross-Cutting API Rules **[From Report + Approved Decision]**

- **Authentication:** Bearer JWT (`Authorization: Bearer <token>`) required on all endpoints except `/api/v1/health` and `/api/v1/auth/login`.
- **Workspace Selection (`X-Workspace-Id`):** Workspace-scoped endpoints inspect `X-Workspace-Id`. If omitted, the backend resolves the caller's single workspace membership (or rejects with `422`/`403` when ambiguous or missing).
- **Workspace RBAC:** Every workspace/case endpoint checks user membership and role (`admin`, `developer`, `viewer`):
  - `viewer`: read-only access to cases, specs, plans, diffs, reports, audit logs.
  - `developer`: create/edit cases, trigger analysis/planning, approve/reject/edit tasks, trigger execution.
  - `admin`: full workspace/member management plus all `developer` capabilities.
- **Idempotency:** Job-creating `POST` endpoints require `Idempotency-Key` header. Repeated calls with the same key and payload replay the original `202` response (`X-Idempotency-Replayed: true`) without spawning duplicate jobs; reusing a key with a different payload returns `409 Conflict`.
- **Long-Running Operations:** Return `202 Accepted` with the serialized `JobResponse` (including `id` and `status: "queued"`). Clients poll `GET /api/v1/jobs/{job_id}`.

---

## 2. Phase 1 Endpoints (Platform Foundation)

| Group | Method & Path | Purpose | Roles |
| :--- | :--- | :--- | :--- |
| **Health** | `GET /api/v1/health` | Liveness + PostgreSQL connectivity check | Public |
| **Auth** | `POST /api/v1/auth/login` | Authenticate with email/password, return JWT | Public |
| **Auth** | `GET /api/v1/auth/me` | Return authenticated user profile & workspace memberships | Any authenticated |
| **Workspaces** | `GET /api/v1/workspaces` | List workspaces accessible to current user | Any authenticated |
| **Cases** | `POST /api/v1/integrations` | Create a new Integration Case | `developer`, `admin` |
| **Cases** | `GET /api/v1/integrations` | List Integration Cases (workspace-scoped, filterable by status) | `viewer`, `developer`, `admin` |
| **Cases** | `GET /api/v1/integrations/{id}` | Retrieve Integration Case detail & current workflow state | `viewer`, `developer`, `admin` |
| **Cases** | `PATCH /api/v1/integrations/{id}` | Update case metadata / constraints (restricted system fields rejected `422`) | `developer`, `admin` |
| **Workflow** | `GET /api/v1/integrations/{id}/workflow` | Inspect current workflow status, stage, and allowed next states | `viewer`, `developer`, `admin` |
| **Workflow** | `POST /api/v1/integrations/{id}/workflow/transitions` | Execute validated state transition (`409` on illegal/stale transition) | `developer`, `admin` |
| **Jobs** | `POST /api/v1/integrations/{id}/jobs` | Enqueue job (`dummy_noop` in Phase 1) with mandatory `Idempotency-Key` | `developer`, `admin` |
| **Jobs** | `GET /api/v1/jobs` | List workspace-scoped jobs (filterable by `case_id`, `status`, `job_type`) | `viewer`, `developer`, `admin` |
| **Jobs** | `GET /api/v1/jobs/{job_id}` | Check job status, `progress_pct`, `current_step`, `attempts`, `error` | `viewer`, `developer`, `admin` |
| **Jobs** | `POST /api/v1/jobs/{job_id}/cancel` | Safely cancel a `queued` job (`409` if running or terminal) | `developer`, `admin` |
| **Jobs** | `POST /api/v1/jobs/{job_id}/retry` | Re-queue a `failed` job when `attempts < max_attempts` (`409` if exhausted) | `developer`, `admin` |
| **Audit** | `GET /api/v1/integrations/{id}/audit` | Retrieve append-only audit event stream for a case | `viewer`, `developer`, `admin` |

---

## 3. Milestones 2.1–2.5 Implemented & Planned Phase 3–6 Endpoints

| Phase | Method & Path | Status / Purpose | Roles |
| :--- | :--- | :--- | :--- |
| **Milestones 2.1–2.5** | `POST /api/v1/integrations/{id}/documentation` | **Implemented:** Upload OpenAPI 3.x (JSON/YAML, `5 MiB`), Postman Collection (v2.0/v2.1 JSON, `5 MiB`), PDF (`15 MiB`, `%PDF-` magic-byte validated), Markdown (`.md`/`.markdown`), or HTML (`.html`/`.htm`) multipart file with SHA-256 dedup & root-jailed storage | `developer`, `admin` |
| **Milestones 2.4–2.5** | `POST /api/v1/integrations/{id}/documentation/url` | **Implemented:** Safely fetch public HTTPS documentation URL (DNS-validated & connection-pinned IP against DNS rebinding, private/loopback/metadata IP block, `max_redirects=3` hop re-validation, `trust_env=False`, zero credential forwarding, streaming byte limit, Content-Type & format checks) | `developer`, `admin` |
| **Milestones 2.1–2.5** | `GET /api/v1/integrations/{id}/documentation` | **Implemented:** List stored sources (`origin_kind` incl. `url_fetch`, `origin_url`, `parse_status` incl. `needs_ocr_or_manual_review`) and parsed sections (`page_number`, line ranges, HTML anchors, schema/collection item pointers, `?q=` PostgreSQL FTS) | `viewer`, `developer`, `admin` |
| **Milestones 2.1–2.5** | `POST /api/v1/integrations/{id}/analyse-docs` | **Implemented:** Enqueue `analyse_docs` job with `Idempotency-Key` (`202` + `JobResponse`) for worker-side extraction and unified multi-source `ServiceSpec` normalization | `developer`, `admin` |
| **Milestones 2.1–2.5** | `GET /api/v1/integrations/{id}/service-spec` | **Implemented:** Retrieve latest or `?version=` unified `ServiceSpecification` combining OpenAPI, Postman, Markdown, HTML, and PDF facts (`required_headers`, `rate_limits`, `pagination`, `error_formats`, `constraints`, `conflicts`, `unknown_fields`, `source_summary`, `documentation_references`, and provenance-rich `EvidenceRef` links) | `viewer`, `developer`, `admin` |
| **Milestone 3.1** | `POST /api/v1/integrations/{id}/repository` | **Implemented:** Upload hardened PHP ZIP snapshot (`SafeZipInspector`, `.env`/secret/`vendor` exclusion, SHA-256 deduplication, `X-Repository-Deduplicated` header, independent of `spec_ready`) | `developer`, `admin` |
| **Milestone 3.1** | `GET /api/v1/integrations/{id}/repository` | **Implemented:** List uploaded PHP repository snapshots and active commit selection (`included_files` / `excluded_files` metadata, ordered newest first) | `viewer`, `developer`, `admin` |
| **Public repository input** | `POST /api/v1/integrations/{id}/repository/link` | Accepts `{"url":"https://github.com/owner/repository"}`. Resolves the public repository's default branch to a commit, fetches the commit ZIP, and returns the stored snapshot and retrieval metadata with `201` and `X-Repository-Deduplicated`. Analyse the active snapshot through `analyse-repo`. | `developer`, `admin` |
| **Local folder input** | `GET /api/v1/integrations/{id}/repository/folder/limits` | Returns the file-count, per-file, aggregate, depth, whole-path, and per-component limits. | `developer`, `admin` |
| **Local folder input** | `POST /api/v1/integrations/{id}/repository/folder` | Streams a directory selection into the canonical repository ZIP pipeline. Returns the snapshot with `201` and `X-Repository-Deduplicated`. Analyse the active snapshot through `analyse-repo`. | `developer`, `admin` |
| **Milestone 3.2** | `POST /api/v1/integrations/{id}/analyse-repo` | **Implemented:** Enqueue `analyse_repo` job with `Idempotency-Key` (`202` + `JobResponse`) to unpack safe snapshot, run ephemeral restricted `iap-php-ast-parser:1.3.2` (`nikic/php-parser` `5.10.0`), build `CapabilityMap`, and reconcile readiness independently of `spec_ready` | `developer`, `admin` |
| **Milestone 3.2** | `GET /api/v1/integrations/{id}/capability-map` | **Implemented:** Retrieve latest or `?version=` language-neutral PHP `CapabilityMap` (`CodeEvidenceRef` links, redacted snippets, coverage limitations) | `viewer`, `developer`, `admin` |
| **Phase 3** | `POST /api/v1/integrations/{id}/gap-analysis` | **Planned:** Enqueue `ServiceSpec` vs `CapabilityMap` comparison (`202` + `job_id`) | `developer`, `admin` |
| **Phase 3** | `GET /api/v1/integrations/{id}/gaps` | **Planned:** Retrieve `GapMatrix` | `viewer`, `developer`, `admin` |
| **Gap Analysis export** | `GET /api/v1/integrations/{id}/gaps/{version}/report.docx` | Download the saved Gap Analysis version as a Word attachment. Historical and stale versions retain their original findings and source references. | `viewer`, `developer`, `admin` |
| **Implementation Plan export** | `GET /api/v1/integrations/{id}/plans/{version}/report.docx` | Download the saved plan version and evidence from its bound Gap Analysis as a Word attachment. | `viewer`, `developer`, `admin` |
| **Phase 4** | `POST /api/v1/integrations/{id}/plans` | **Planned:** Enqueue AI Integration Plan generation (`202` + `job_id`) | `developer`, `admin` |
| **Phase 4** | `GET /api/v1/integrations/{id}/plans/{version}` | **Planned:** Retrieve versioned task graph | `viewer`, `developer`, `admin` |
| **Phase 5** | `POST /api/v1/integrations/{id}/plans/{version}/decisions` | **Planned:** Record per-task approve/reject/edit/comment + stale check | `developer`, `admin` |
| **Phase 5.1** | `POST /api/v1/integrations/{id}/executions/preflight` | Check the requested version and snapshot. Returns `200` with readiness and a reason when blocked. | `developer`, `admin` |
| **Phase 5.1** | `POST /api/v1/integrations/{id}/executions` | Authorize the exact version and initialize its isolated snapshot. Returns `201` and run metadata. Requires `Idempotency-Key`. | `developer`, `admin` |
| **Phase 5.1** | `GET /api/v1/integrations/{id}/executions/{run_id}` | Retrieve a workspace-scoped execution authorization and workspace status. | `viewer`, `developer`, `admin` |
| **Phase 5.2** | `POST /api/v1/integrations/{id}/executions/{run_id}/steps/{step_id}/patch` | Process a structured patch for an approved step. Returns baseline and step commit IDs, changed paths, reuse findings, and replay status. | `developer`, `admin` |
| **Phase 5.3** | `POST /api/v1/integrations/{id}/executions/{run_id}/steps/{step_id}/validate` | Validate an applied step commit in the local PHP sandbox. Returns a content-free validation receipt. | `developer`, `admin` |
| **Phase 6** | `GET /api/v1/integrations/{id}/report` | **Planned:** Retrieve Stage 10 Delivery Report | `viewer`, `developer`, `admin` |

Folder upload uses `multipart/form-data`. Each part has a constant filename `file` and a field name formed from `path.` plus the UTF-8 percent-encoded browser path, for example `path.laravel-app%2Froutes%2Fapi.php`. Every part must have the same selected root directory. The root becomes display provenance and nested paths are stored relative to it. Each path component, including the selected root, is limited to 255 UTF-8 bytes. Invalid, duplicate, or colliding paths, over-limit bodies, and selections with no analyzable PHP return `422`. The uploaded bytes count toward the limits even for excluded entries. Excluded content is discarded during receipt and its path is reported in the exclusion manifest.

Both Phase 5.1 POST endpoints accept only `{"plan_version": 1}` with a positive integer version. Preflight returns `{ready, error_code, detail}`. The server derives the approval and repository hashes from persisted inputs. Authorization repeats preflight under the case lock.

An exact authorization replay returns the existing run with `Idempotency-Replayed: true`. Preflight conflicts on authorization return `409` with the standard `{detail, error_code}` body. Codes distinguish `execution_plan_version`, `execution_plan_unapproved`, `execution_approval_digest`, `execution_plan_stale`, `execution_repository_missing`, `execution_repository_changed`, `execution_archive_unsafe`, `execution_storage_unavailable`, `execution_active`, and `execution_idempotency_conflict`. Unauthenticated requests return `401`, insufficient workspace privileges return `403`, missing or out-of-scope case/run IDs return `404`, and invalid bodies or keys return `422`.

Run responses include the exact plan and approval IDs and version, approval and binding digests, repository source ID, snapshot hash, authorized user and role, timestamps, status, and a safe failure code. A workspace setup failure returns a recorded `failed` run with `execution_workspace_initialization_failed`. Clients can authorize a fresh attempt with a new key after resolving the problem.

When the database connection drops during commit, authorization returns `503` with `execution_commit_unconfirmed`. The service preserves the extracted snapshot because the run may already be committed. Retry with the original body and `Idempotency-Key` to retrieve the committed run or authorize a fresh attempt if the transaction rolled back.

Phase 5.2 accepts a JSON object with a `patches` array. A `modify` operation supplies `file_path`, `expected_before_sha256`, and ordered `hunks` with `search_block` and `replace_block`. A `create` operation supplies `file_path` and `content` for a PHP file explicitly proposed by the approved plan. The maximum request size is 256 KiB. An exact replay for the same step returns `200` with `replayed: true`. Stale authorization, missing dependencies, and different requests for a committed step return `409`. Invalid scope, text, hashes, and ambiguous anchors return `422`. Responses contain metadata and omit file contents.

The creation guard applies when a proposed file shares a requirement with a current `extend_existing` finding. A saved finding is withheld when its supporting source or configuration has changed in the execution tree.

The Phase 5.3 validation endpoint accepts no request body. A `200` result includes the step commit, repair attempt, overall verdict, and each attempted check's status, code, and file paths. Passed and failed receipts replay by commit. Infrastructure errors do not reserve a receipt, so the same request can be retried. Applying or validating a dependent step requires a passing receipt for each exact prerequisite commit. A missing or unsuccessful prerequisite receipt returns `409`. A PHPUnit run that ends before suite completion returns a failed check with code `tests_incomplete`.

After a failed validation, the patch endpoint accepts the optional `repair_of` field containing the failed commit's Git ID. The current step must still be at the execution head. The service rechecks the original approved scope and accepts at most two repair revisions. Each revision needs a fresh validation request.
