# Phase 5 — Controlled Implementation & Execution Engine: Technical Architecture & Design

**Status** — Phases 5.1 through 5.3 implemented. Later milestones remain design specifications.

**Branch** — `feature/phase-2-doc-ingestion` (Phase 5.1 baseline `17e8f43`)

**Scope:** Turn an approved, non-stale `IntegrationPlan` into validated PHP code changes inside an isolated execution workspace with human diff acceptance — strictly without modifying original uploaded snapshots, auto-merging, or deploying.

---

## 1. Existing Capabilities Audit & Architectural Delta

A codebase audit across Phases 1–4 establishes which foundational primitives can be reused directly vs. which gaps Phase 5 must close:

| Component / Capability | Existing State (Phases 1–4) | Reusability & Required Phase 5 Additions |
| :--- | :--- | :--- |
| **Repository Storage & Snapshots** | `RepositoryService` stores content-addressed ZIPs under `workspaces/<ws_id>/repos/<sha256>.zip`; `SafeZipInspector` excludes `.git/`, `vendor/`, secrets, binaries (`zip_security.py`). | **Reuse** `StorageService` root-jail + `inspect_repo_zip_bytes`. **Build:** `ExecutionWorkspaceManager` to materialize clean snapshots and initialize an isolated Git baseline + branch worktree per execution run. No Git CLI / `git worktree` code exists in `backend/app/` yet. |
| **Execution Worker & Leases** | `ExecutionWorker` (`FOR UPDATE SKIP LOCKED`), heartbeats, stale lease fencing, crash recovery (`WorkerLeaseService`), and `PermanentJobError`/`TransientJobError`/`LeaseLostError` semantics (`ADR-013`). | **Reuse** `ExecutionWorker` and lease recovery directly for `JobType.EXECUTE_PLAN`. **Add** execution workspace reconciliation/reset so at-least-once retries restore deterministic Git baseline state cleanly. |
| **Docker Sandbox Runtime** | `DockerPhpAstRunner` + `run_bounded_subprocess` (`ast_runner.py`): non-shell `Popen`, chunked stdout/stderr limits, container timeout + `docker kill`/`rm -f`, non-root `65532:65532`, `--network=none`, `--read-only`, `--cap-drop=ALL`. | **Reuse** bounded subprocess streaming and strict container flags as the template. **Keep `iap-php-ast-parser:1.0.0` untouched.** Build a separate `iap-php-exec-sandbox` image & runner (allowing controlled PHP lint, PHPStan/static checks, and PHPUnit inside writable `/worktree`). |
| **AI Infrastructure** | `AIProvider` (`MockAIProvider` default + opt-in SSRF-pinned `HTTPXStructuredJsonProvider`), prompt registry, context budgeting, secret re-redaction, `<untrusted_source_data>` delimiters, structured Pydantic validation. | **Reuse** `AIProvider`, redaction, SSRF transport, and run telemetry patterns cleanly via structured JSON patch prompts & `MockCodegenProvider` (zero filesystem/shell tool access for LLM). |
| **Plan & Approval Ledger** | `IntegrationPlan`, `PlanStep` DAG, `PlanApprovalService.check_plan_freshness()`, and immutable `PlanApproval`. The workflow API already reserves `executing` and `completed` for orchestration. | Phase 5.1 reuses plan freshness, `approval_digest`, and `plan_content_hash` for a separate execution authorization. |
| **RBAC, Idempotency & Audit** | `require_developer_or_admin` / `require_admin`, `IdempotencyService` + `uq_idempotency_user_endpoint_key`, append-only `AuditService`. | **Reuse** across execution trigger, cancellation, and acceptance ledger APIs without adding unmigrated workspace roles. |

---

## 2. Proposed 5-Stage Execution Architecture & Data Flow

```text
+-----------------------------------------------------------------------------------+
| Stage 1: Execution Preflight (FastAPI + Worker Pre-Check)                         |
|  - Lock IntegrationCase & current IntegrationPlan (SELECT ... FOR UPDATE)         |
|  - Reuse PlanApprovalService.check_plan_freshness() + pending repo upload check   |
|  - Verify latest PlanApproval == 'approved' & matching approval_digest            |
|  - Verify zero active concurrent ExecutionRun (partial unique index)              |
|  - Bind immutable execution_binding_digest + enforce Idempotency-Key              |
+-----------------------------------------+-----------------------------------------+
                                          | Enqueue Job (execute_plan)
                                          v
+-----------------------------------------------------------------------------------+
| Stage 2: Isolated Execution Workspace (ExecutionWorkspaceManager)                 |
|  - Verify stored repo ZIP SHA-256 via StorageService (read-only source intact)     |
|  - Materialize snapshot into workspaces/<ws_id>/executions/<run_id>/base-repo     |
|  - Local `git init -b iap-base` + baseline commit (hooks/remotes disabled)        |
|  - Create isolated worktree: .../executions/<run_id>/worktree (branch iap/exec-id) |
+-----------------------------------------+-----------------------------------------+
                                          | Clean isolated worktree + base_commit_sha
                                          v
+-----------------------------------------------------------------------------------+
| Stage 3: Controlled Step-by-Step Implementation (ImplementationEngine)            |
|  For each PlanStep in topological DAG order:                                      |
|  1. Run Pre-Implementation Reuse Analyzer (CapabilityMap + worktree AST/symbols)  |
|  2. Build secret-scrubbed step context (<untrusted_source_data> delimited)        |
|  3. Generate bounded JSON Patch Operations (`create` | `modify` | `delete`)        |
|  4. Enforce Scope, SHA-256 precondition, unique search-block & redaction rules    |
|  5. Apply patch to worktree + record local Git step checkpoint commit             |
+-----------------------------------------+-----------------------------------------+
                                          | Proposed edits written in isolated worktree
                                          v
+-----------------------------------------------------------------------------------+
| Stage 4: Automated Sandboxed Validation (SandboxValidationOrchestrator)           |
|  Run inside ephemeral `iap-php-exec-sandbox` container (--network=none default):  |
|  1. Scope & git-diff audit (only approved step files, zero symlinks/secrets)      |
|  2. PHP syntax lint (`php -l`)                                                    |
|  3. Static analysis (container-resident PHPStan / PSR-12 / strict type checks)    |
|  4. Unit & mock integration tests (`phpunit`, Http::fake / MockHttpClient)        |
|  5. Security & sink diff scan (no `eval`, `shell_exec`, raw secrets)              |
|  -> Bounded repair loop (<= 2 attempts/step within same scope; else halt/report)  |
+-----------------------------------------+-----------------------------------------+
                                          | Unified diff, validation logs, artifacts
                                          v
+-----------------------------------------------------------------------------------+
| Stage 5: Execution Review & Human Acceptance (ExecutionReviewService)             |
|  - Persist immutable diff, file-change map, ValidationRuns, logs, summary         |
|  - Transition run -> `awaiting_review` (case stays `executing` until decision)    |
|  - Human records explicit `accepted` (-> case `completed`) or `rejected`          |
|  - ZERO auto-merge to upstream repo, ZERO direct ZIP overwrite, ZERO deployment    |
+-----------------------------------------------------------------------------------+
```

### Detailed Stage Specifications

#### Stage 1 — Execution Preflight
Before creating any filesystem directory or invoking AI codegen:
1. Acquire `SELECT ... FOR UPDATE` on `IntegrationCase` and target `IntegrationPlan`.
2. Verify `plan.status == "approved"`, `plan.is_current is True`, and `plan.version == case.active_plan_version`.
3. Call `PlanApprovalService.check_plan_freshness(case=case, plan=plan)` plus verify zero `RepositorySource` rows remain in `"uploaded"`/`"analysing"` state, confirming:
   - `ServiceSpecification` ID, version, `doc_bundle_hash`, and `service_spec_fingerprint` are unchanged.
   - `CapabilityMapRecord` ID, version, `snapshot_hash`, and `RepositorySource.analysis_status == "analysed"` are unchanged.
   - Current valid `GapMatrixRecord` ID, version, and `input_fingerprint` are unchanged.
4. Load latest `PlanApproval` for `(plan.id, plan.version)` and verify `decision == "approved"`, `plan_content_hash == plan.plan_content_hash`, and canonical `approval_digest` verification passes.
5. Reject stale, rejected, superseded, invalidated, or unapproved plans with `409 Conflict` (and transition stale plans cleanly via `invalidate_stale_integration_plans` + emit `execution.preflight_failed`).
6. Verify caller holds `developer` or `admin` in `workspace_id`, validate `Idempotency-Key` via `IdempotencyService`, and verify no active `ExecutionRun` exists for `case_id`.

#### Stage 2 — Isolated Execution Workspace
- **Why ZIP-Backed Baseline Git Worktrees:** Because `RepositorySource` ingests sanitized ZIP archives (and strips `.git/` for security), there is no pre-existing `.git` history on disk. Rather than altering stored ZIPs or touching the platform repository's working directory:
  1. Read `workspaces/<ws_id>/repos/<sha256>.zip` through `StorageService.read_document_bytes()` and verify SHA-256 matches `RepositorySource.archive_sha256`.
  2. Extract validated regular files into `storage_root/workspaces/<ws_id>/executions/<run_id>/base-repo/` using `inspect_repo_zip_bytes` (zero symlinks, zero `.git/`, bounded size/entries).
  3. Initialize an isolated local Git repository (`git init -b iap-base`, `core.hooksPath=/dev/null`, `core.autocrlf=false`, `user.name`/`email` local, zero remotes) and commit the unmodified baseline (`base_commit_sha`).
  4. Create an execution worktree (`git worktree add -b iap/exec-<run_id> .../worktree iap-base`). All Stage 3 edits happen **only** inside `.../worktree`, preserving `base-repo` untouched and providing crisp `git diff base_commit_sha..HEAD`.
- **Workspace Recovery & Retention:**
  - `execution_workspaces` tracks on-disk paths and disk quotas. If an `ExecutionWorker` crashes mid-run and the job retries (`LeaseService`), `ExecutionWorkspaceManager` wipes partial worktree changes back cleanly to `base_commit_sha` (or last committed verified step) before re-running.
  - On rejection, cancellation, or expiration of `retention_hours` (e.g., 72h default after acceptance/failure), cleanup deletes disk directories (`base-repo` + `worktree`) while retaining DB `ExecutionArtifact` diffs and scrubbed logs.

#### Stage 3 — Controlled Implementation (Structured Patch Engine vs. Free Filesystem Edits)
- **Patch-Based vs. Unrestricted Editing Decision:** Unrestricted LLM filesystem editing (`write_file`, shell `sed`, arbitrary relative paths) risks silent truncation, accidental overwrites, path traversal, and nondeterministic diffs. In alignment with `ADR-005`, Phase 5 mandates **strict structured JSON patch operations (`StructuredFilePatch`)** validated by Python outside the sandbox:
  - Allowed operations:
    - `create`: `file_path` must not yet exist; parent directories must stay inside worktree root without symlinks; `file_path` must appear in `step.affected_files_json` (or `proposed_file_changes`).
    - `modify`: `file_path` must exist inside worktree; patch supplies `expected_before_sha256` + ordered `hunks: [{ search_block, replace_block, expected_occurrences: 1 }]`; Python enforces **exact single-match replacement** (failing cleanly on 0 or >1 matches!).
    - `delete`: permitted **only** if explicitly authorized in `proposed_file_changes` and approved in `IntegrationPlan`.
  - Any `composer.json` / `composer.lock` / `.htaccess` / config credential file edit is blocked unless explicitly flagged in the approved `IntegrationPlan` step.
  - LLM agents operate strictly read-only on `<untrusted_source_data>` step snippets and existing `CapabilityMap` summaries — **never given filesystem write tools, shell tools, or Docker sockets**.
  - On ambiguous plan instructions, missing file anchors, or scope expansion needed, stop step cleanly (`halted_ambiguous` / `failed`), record exact file/requirement diagnostic, commit zero partial uncommitted edits, and surface `unresolved_questions` to human reviewers.

#### Stage 4 — Automated Sandboxed Validation
Validation executes sequentially inside the hardened `iap-php-exec-sandbox:1.1.1` image. The PHP AST parser uses a separate image.

When a plan explicitly includes supporting tests, PHPStan and the full PHPUnit suite
run in `iap-php-exec-sandbox:1.1.4`. Validation requires a passing PHPUnit event for
every approved test method. Policy `v5` gives scoped PHPStan a 224 MiB PHP CLI limit
within the 256 MiB container limit. Build the image with
`docker build -t iap-php-exec-sandbox:1.1.4 docker/php-exec-sandbox`.
1. **Scope & Diff Boundary Check (Host-side Python):** Inspect `git diff --name-status` and `lstat` every changed path in `worktree` confirming zero symlinks, zero path escapes, zero `.env*`/private keys/binaries, and every path maps to an approved `ExecutionStep`.
2. **PHP Syntax Lint:** Run `php -l` across every changed/created `.php` file inside `--network=none` container.
3. **Static Analysis:** Run pre-installed container PHPStan / PSR checks (`--no-interaction`, bounded memory/time).
4. **Unit & Mock Integration Tests:** Run `vendor/bin/phpunit` or pre-bundled framework test harness (`--network=none`) against test doubles (`Http::fake()`, Symfony `MockHttpClient`, local mock stubs). Zero real external API calls.
5. **Security Diff Scan:** Deterministic scan over added lines verifying zero raw secret literals (`_RAW_SECRET_VALUE_RE`), no newly introduced dangerous sinks (`eval`, `shell_exec`, `passthru`, `proc_open`, `unserialize`), and zero hardcoded external URLs outside approved `ServiceSpec` hosts.
- **Composer & Dependency Policy:** Uploaded Composer `scripts` (`post-install-cmd`, `post-autoload-dump`, plugins) are **never executed**. Target containers run strictly offline (`--network=none`). Prebuilt pinned test dependencies or pre-approved offline vendor archives are mounted read-only (`/sandbox-vendor:ro`) when testing framework stubs; arbitrary package installation from Packagist is disallowed in Phase 5.
- **Bounded Repair Loop:** Up to **2** automated repair attempts per failing step (strictly constrained to the same step's `allowed_files`), re-running Stage 4 validators; if still failing, halt cleanly and surface validation artifacts + failure logs for human review.

#### Stage 5 — Code Review & Result Delivery
Persists an inspectable, self-contained delivery package:
- Complete unified `git diff` + per-file SHA-256 manifest linked to `(plan_step_id, requirement_ids)`.
- Step-by-step completion matrix (`succeeded` / `halted` / `failed` / `skipped`), `ValidationRun` results, security findings, and unresolved `open_questions`.
- Scrubbed execution & test stdout/stderr logs (size-bounded artifacts).
- **Explicit Governance Termination:** Developer/admin inspects the review package and records `accepted` (marking `ExecutionRun` accepted and advancing `IntegrationCase` to `completed`) or `rejected` (preserving audit history & rollback diff, case remains reviewable without touching source artifacts). Automatic git merge/push or deployment remains strictly prohibited.

---

## 3. Authorization Model & Replay Prevention

### Role & Permission Separation Matrix

Using existing workspace RBAC roles (`admin`, `developer`, `viewer`) without introducing silent unmigrated roles:

| Governance Action | Required Role | Binding & Preconditions | Workflow Impact |
| :--- | :--- | :--- | :--- |
| **1. Approve `IntegrationPlan`** (`POST /plans/{v}/decisions`) | `developer` or `admin` | Fresh inputs (`check_plan_freshness`), `plan.status == awaiting_approval`, optional `expected_plan_content_hash`. | Creates immutable `PlanApproval`; sets case `approved`. **Does NOT start execution.** |
| **2. Start Execution** (`POST /integrations/{id}/executions`) | `developer` or `admin` | Approved current plan, matching `approval_digest`, zero stale inputs, no active `ExecutionRun`, `Idempotency-Key`. | Creates `ExecutionRun` + `execute_plan` job; transitions case `approved -> executing`. |
| **3. Cancel Execution** (`POST /executions/{run_id}/cancel`) | `developer` or `admin` | Active run in same workspace; `Idempotency-Key`. | Sets `cancel_requested`; worker terminates container & cleans up worktree. |
| **4. Accept / Reject Execution** (`POST /executions/{run_id}/decisions`) | `developer` or `admin` | Run status `awaiting_review`, valid `execution_binding_digest` & `diff_sha256`, `Idempotency-Key`, mandatory reason on rejection. | Writes append-only `execution_decisions`; `accepted` -> case `completed`, `rejected` -> run `rejected`. |
| **5. Export Accepted Bundle** *(Deferred Phase 6)* | `developer` or `admin` | Existing accepted `execution_decisions` row (`accepted`) + valid hashes. | Exports signed patch/PR bundle; no direct deploy. |
| **Read Execution Status / Diff / Logs** | `viewer`, `developer`, `admin` | Workspace membership verified via `get_current_actor`. | Strictly read-only. |

### Cryptographic Replay & Stale Execution Guard
Every `ExecutionRun` computes and locks `execution_binding_digest = SHA256(canonical_json({workspace_id, case_id, plan_id, plan_version, plan_content_hash, approval_id, approval_digest, gap_input_fingerprint, service_spec_fingerprint, snapshot_hash, execution_config_version}))`.  
- Worker re-verifies `check_plan_freshness()` AND `execution_binding_digest` before Stage 3 patching and before Stage 5 review publication; if upstream documentation or repository archives change mid-execution, the run aborts cleanly as `invalidated_stale` and records an audit event.
- Accepting an execution verifies `expected_diff_sha256` against the persisted unified diff so reviewers never accidentally accept a stale or mutated diff.
- **State Machine Tightening Required:** Restrict `WorkflowService` / `POST /workflow/transitions` so manual API requests cannot bypass execution governance (`approved -> executing` or `executing -> completed`).

### Self-Approval Policy Note
Consistent with `ADR-021`, Phases 1–4 allow the same `developer`/`admin` to submit and approve a plan while prominently surfacing `submitted_by === decided_by` (`Self-approved (same user)` badge and audit fields). Extending this cleanly into Phase 5:
- Track `triggered_by` on `ExecutionRun`, `decided_by` on `PlanApproval`, and `decided_by` on `ExecutionDecision`.
- Surface clear conflict-of-interest/self-review indicators whenever `plan_approver == execution_trigger == diff_acceptor`.
- Keep two-person separation-of-duties (`require_distinct_plan_approver`, `require_distinct_execution_acceptor`) as an explicit future workspace policy flag + optional dedicated `approver` role migration once multi-reviewer teams are provisioned.

---

## 4. Threat Model & Isolation Controls

| Threat Vector | Preventive & Containment Controls | Detection & Recovery |
| :--- | :--- | :--- |
| **Malicious PHP Repositories** (malicious `__destruct`, Composer plugins, shell backdoors) | Never execute `composer install`/scripts; AST scanning remains inside untouched read-only `iap-php-ast-parser`; test execution runs strictly inside ephemeral `--network=none` `iap-php-exec-sandbox` as UID `65532:65532` with `--cap-drop=ALL`, `--security-opt=no-new-privileges:true`. | Non-zero / timeout / OOM container exit maps to failed `ValidationRun`; container forcefully removed (`docker kill`, `docker rm -f`). |
| **Prompt Injection in Source/Comments/Docs** | Double secret redaction before prompting; strict `<untrusted_source_data>` XML delimiters; codegen LLM produces JSON `StructuredFilePatch` only with zero shell/tool/filesystem capabilities. | Output schema + scope validator rejects unapproved files/sinks (`AIProvenanceError`). |
| **Symlink & Path Traversal Attacks** | Re-run `SafeZipInspector` on extraction; verify zero symlinks along every parent/leaf segment before every patch read/write; `Path.resolve().is_relative_to(worktree_root)`; block `..`, null bytes, drive prefixes, and `.git/` writes. | Immediate abort + `PermanentJobError` + audit event `execution.security_violation`. |
| **Malicious Generated Patches / Unintended Deletion** | Strict `allowed_files` binding per `PlanStep`; `modify` requires exact `before_sha256` + single search-block match; deletions denied unless explicitly listed in approved `proposed_file_changes`. | Git worktree reset to step checkpoint (`git reset --hard`) on violation; full audit log. |
| **Shell Command Injection** | Zero `shell=True`; hardcoded command vectors (`["git", ...]`, `["docker", ...]`, `["php", "-l", ...]`); reject option-like filenames (`-` prefix) using `--` separators in Git/CLI calls. | Static Bandit/Ruff checks + command allowlist wrapper. |
| **Resource Exhaustion (CPU/RAM/PIDs/Disk/Log Flood)** | Per-container limits (`--memory=512m`, `--memory-swap=512m`, `--cpus=1.0`, `--pids-limit=64`, `--tmpfs /tmp:rw,noexec,nosuid,size=64m`), wall-clock timeout per validator (`60s`), chunked streaming stdout/stderr byte caps (`run_bounded_subprocess`), disk quota check on worktree (`<= 128 MiB`). | Immediate `docker kill` on output overflow or timeout; bounded artifact truncation flags stored cleanly. |
| **Network Exfiltration** | Sandbox containers run with `--network=none` permanently in Phase 5; host worker validates external AI endpoints via SSRF `PinnedHttpsTransport` allowlist only. | No container network namespace; any outbound connection test fails cleanly (`Http::fake` offline mocks only). |
| **Dependency Supply-Chain Attacks** | Block `composer.json`/`composer.lock` mutations unless explicitly approved; disable Composer scripts (`--no-scripts --no-plugins`) and disable network fetch in containers. | Scope audit fails immediately on unexpected `composer.*` or `vendor/` diffs. |
| **Access to Platform Secrets & Host Docker Socket** | Sandbox mounts **only** isolated `worktree` + noexec `/tmp`; **NEVER** mounts host `.env`, `storage_root` parent, DB creds, or `/var/run/docker.sock`. Worker runs `docker` CLI from outside container only. | Env scrub (`redact_string` / `redact_php_evidence`) applied to all artifacts & logs before persistence. |
| **Cross-Workspace & Concurrent Run Interference** | All queries filter by `workspace_id`; worktrees reside under `workspaces/<ws_id>/executions/<run_id>/`; PostgreSQL partial unique index limits each case to <=1 active `ExecutionRun`; worker leases (`SELECT ... FOR UPDATE SKIP LOCKED` + lease owner check) prevent split-brain execution. | `409 Conflict` on duplicate run; lease loss aborts subprocess and marks worktree dirty for recovery. |

---

## 5. Repeated-Pattern & Existing-Functionality Detection (`ReuseAnalysisService`)

Before generating any patch for a `PlanStep`, `ReuseAnalysisService` performs deterministic multi-signal analysis combining `CapabilityMap` (`v_cap`) and live AST/symbol inspection of the isolated worktree (never filename similarity alone):

1. **Candidate Indexing Across Existing Code:**
   - **HTTP Clients & Outbound Targets:** Inspect `CapabilityMap.external_http_clients` (`caller_symbol`, normalized `target_url_or_expr`, `client_library`, `auth_header_hints`, `evidence`).
   - **Routes & Controllers:** Inspect `CapabilityMap.routes` + `controllers` (`normalize_api_path`, HTTP verb, middleware/guards, handler methods).
   - **Services & Persistence Models:** Inspect `CapabilityMap.services` (`public_methods`, `injected_dependencies`), `persistence_models` (`table_or_collection`, `operations`), `validation_rules`, `auth_and_middleware`, and `responses_and_errors`.
2. **Distinguishing True Duplication vs. Legitimate New Functionality:**
   - **Extend Existing (`extend_existing`):** Existing client/service already targets the same third-party base host or endpoint family (`normalize_api_path` prefix/host match) OR uses the same config prefix/auth scheme (e.g., `StripeBillingGateway` already authenticates with `services.stripe.secret`), AND the target step adds another endpoint (`POST /v1/invoices`) in the same integration boundary -> directive: *extend existing service/gateway or extract shared client method; forbid creating a parallel `StripeClient2`*.
   - **Reuse Shared Utility (`reuse_utility`):** Existing `JsonResponder`, `WebhookAuthGuard`, or `FormRequest` implements the same auth header verification or error-response envelope -> directive: *inject/call existing utility rather than reimplementing HMAC/header parsing inline*.
   - **Legitimate New Component (`new_component`):** Name shares domain nouns (e.g., `Invoice`), yet normalized outbound paths, DB tables (`table_or_collection`), and service responsibilities are disjoint (e.g., controller webhook receiver vs. outbound queue job vs. new migration table) -> allow new file creation cleanly while still referencing shared config/auth utilities.
3. **Enforcement Loop:**
   - The structured `ReuseReport` per step is injected into the implementation prompt (`reuse_directives`) AND persisted on `ExecutionStep.reuse_analysis_json` so human reviewers can see *why* the engine modified an existing service vs. creating a new class.
   - If the LLM proposes `create` for a file duplicating a detected `extend_existing` target class without justification, patch validation rejects the patch and instructs repair toward the existing target symbol.

---

## 6. Execution Data Model & Lifecycle

### Core PostgreSQL Tables (`iap_app` runtime permissions; minimal clean footprint)

1. **`execution_runs`** (Reuses `Job` via `job_id` FK `jobs.id`):
   - `id`, `workspace_id`, `case_id`, `plan_id`, `plan_version`, `approval_id`, `job_id`
   - Cryptographic snapshot anchors: `plan_content_hash`, `approval_digest`, `gap_input_fingerprint`, `service_spec_fingerprint`, `snapshot_hash`, `execution_config_version`, `execution_binding_digest`
   - Governance/state: `triggered_by`, `idempotency_key`, `status`, `current_step_id`, `repair_attempts_total`, `cancel_requested`, `diff_sha256`, `summary_json`, `error_code`, `error_message_safe`, `started_at`, `completed_at`, timestamps.
   - Constraint: partial unique index `uq_execution_runs_case_one_active` on `case_id` where `status IN ('queued', 'preparing_workspace', 'implementing', 'validating', 'awaiting_review')`.
2. **`execution_steps`**:
   - `id`, `execution_run_id`, `plan_step_id`, `step_id`, `step_order`, `status`, `reuse_analysis_json`, `patch_payload_json`, `files_changed_json`, `commit_sha`, `repair_attempts`, `error_message_safe`, `started_at`, `completed_at`.
   - Unique `(execution_run_id, step_id)`.
3. **`execution_workspaces`**:
   - `id`, `execution_run_id` (unique), `workspace_id`, `case_id`, `storage_rel_path`, `base_commit_sha`, `exec_branch_name`, `head_commit_sha`, `status` (`active`, `cleaning`, `cleaned`, `orphaned`), `disk_bytes_used`, `retention_until`, `cleaned_at`.
4. **`validation_runs`**:
   - `id`, `execution_run_id`, `execution_step_id` (nullable for run-wide suite), `check_kind` (`scope_audit`, `php_lint`, `static_analysis`, `unit_tests`, `integration_tests`, `security_scan`), `status` (`passed`, `failed`, `error`, `skipped`), `exit_code`, `duration_ms`, `summary_json`, `output_artifact_id`, `created_at`.
5. **`execution_artifacts`**:
   - `id`, `execution_run_id`, `workspace_id`, `artifact_kind` (`unified_diff`, `step_patch`, `validation_log`, `security_report`, `summary_markdown`, `rollback_patch`), `storage_rel_path`, `sha256`, `byte_size`, `truncated`, `created_at`.
6. **`execution_decisions`** (Append-only human acceptance ledger):
   - `id`, `execution_run_id`, `workspace_id`, `case_id`, `execution_binding_digest`, `diff_sha256`, `decision` (`accepted`, `rejected`), `decided_by`, `decision_reason`, `idempotency_key`, `decided_at`.
   - DB enforcement: `GRANT SELECT, INSERT ON execution_decisions TO iap_app` (no `UPDATE`/`DELETE`) + `BEFORE UPDATE OR DELETE` PostgreSQL trigger matching `plan_approvals` (`ADR-021`).

### Execution Statuses, Cancellation, Retry & Recovery
- **`ExecutionRun.status`:** `queued` -> `preparing_workspace` -> `implementing` -> `validating` -> `awaiting_review` -> (`accepted` | `rejected`), plus terminal exception states `failed`, `cancelled`, `invalidated_stale`.
- **`ExecutionStep.status`:** `pending` -> `analysing_reuse` -> `patching` -> `validating` -> (`succeeded` | `halted_ambiguous` | `failed` | `skipped`).
- **Cancellation:** `POST /executions/{run_id}/cancel` sets `cancel_requested=true` (and cancels queued `Job` if still `queued`). Worker `ctx.check_abort()` polls DB/cancel flag between steps and inside `run_bounded_subprocess`, invokes `docker kill`/`rm -f`, transitions run to `cancelled`, restores case to `approved` (so plan remains usable if still fresh), and schedules workspace cleanup.
- **Retry & Crash Recovery (`ADR-013` Safe):** If worker crashes and `WorkerLeaseService.recover_expired_leases` re-queues `execute_plan`, the handler detects the existing `execution_workspaces` row, resets `worktree` cleanly via `git checkout --force` / re-materialization to last committed verified `step.commit_sha` (or `base_commit_sha`), preventing duplicated patch application or corrupted file state.
- **Audit Events Emitted:** `execution.requested`, `execution.preflight_failed`, `execution.workspace_created`, `execution.step_started`, `execution.step_completed`, `execution.step_halted`, `execution.validation_completed`, `execution.repair_attempted`, `execution.ready_for_review`, `execution.failed`, `execution.cancelled`, `execution.invalidated_stale`, `execution.accepted`, `execution.rejected`, `execution.workspace_cleaned`.

---

## 7. Concrete Phase 5 Milestone Roadmap (5.1–5.5)

> Keep upstream Git auto-merge, Git remote push, Composer live registry installation, and production deployment **strictly out of Phase 5**.

### Milestone 5.1 — Execution Preflight, Authorization and Isolated Snapshots

Plan approval and execution authorization are separate events. A workspace developer or administrator explicitly authorizes an exact plan version with `POST /api/v1/integrations/{case_id}/executions`. The existing workflow guard continues to reserve `executing` and `completed` for orchestration. An initialized run leaves the case approved. Acceptance of generated changes belongs to a later milestone.

- Preflight resolves the current plan and workspace-scoped approval ledger, recomputes the canonical plan and approval digests, checks input freshness, and verifies the repository source, archive SHA-256, byte size, and analyzed file manifest. `POST /executions/preflight` under the integration resource reports readiness without reserving a run.
- Authorization serializes the checks and creation on the case row and rechecks membership. A partial unique index permits one active run per case. A unique case, authorizer, and idempotency key combination makes an exact retry return the existing run. Reusing the key for another version returns a conflict.
- Migration `b5e1a7c49026` adds `execution_runs` with references to the case, workspace, actor, plan, immutable approval, and repository source. It records the version, approval digest, snapshot hash, binding digest, authorization role, status, and timestamps. Runtime updates are limited to lifecycle fields. Downgrade refuses to discard existing authorizations.
- Synchronous initialization extracts the same verified bytes under `storage_root/workspaces/<workspace_id>/executions/<run_id>/source/`. The root is newly created for the run. Paths are jailed and portable, unsafe entry types are rejected, and extracted files use exclusive creation. Setup failures clean up the directory allocated by the attempt.
- The verified archive and content hash provide the baseline for this milestone. Local Git initialization, a branch and a child worktree become relevant when Phase 5.2 needs tracked edits and diffs. Phase 5.1 has no worker, subprocess, Docker execution sandbox, network calls, or PHP execution.
- `GET /executions/{run_id}` under the integration resource returns workspace-scoped metadata. The states are `initializing`, `initialized`, and `failed`. Validation conflicts and initialization outcomes are audited. Normal failed initialization cleans the allocated directory. After initialization, workspace cleanup ends before the database commit. A disconnect during commit returns a retryable `503` and preserves the snapshot so a same-key retry can replay a committed run. If PostgreSQL rolled back, the preserved directory may be orphaned. Crash reconciliation, cancellation, and retention remain deferred. A successful initialized run occupies its case's active slot.

The focused verification passed 11 tests, including real PostgreSQL authorization, concurrent replay, lost commit acknowledgement, malformed ZIP rejection, and partial initialization cleanup. The full backend rerun had 208 passes and one failure. The existing Docker PHP parser test exceeded its 45-second limit in the full run and on an isolated retry. Ruff, mypy, the Bandit medium/high scan, and the Alembic schema check passed. Database tests used the isolated `iap_test_db_phase51` database.

### Milestone 5.2 — Repeated-Pattern Reuse Analyzer & Structured Patch Implementation Engine

An initialized run can accept a caller-supplied structured patch for an approved plan step. The service locks the case, rechecks role, plan freshness and execution binding, and verifies the archive again. The first request builds a local bare repository under the run directory, using a fresh extraction from the verified ZIP. Git plumbing preserves exact archive bytes and keeps the Phase 5.1 source unchanged. The `baseline` and `execution` refs represent the original and current trees. A future sandbox can materialize the selected tree when it needs a working directory.

- Reuse analysis uses approved GapMatrix requirements, approved provider origins, CapabilityMap evidence, and a conservative PHP declaration check over current Git blobs. It carries a finding forward only while its supporting source files and any configuration file used to resolve the origin still match their approved baseline blobs. If supporting bytes change, the saved evidence no longer establishes the current behavior. A confirmed same-origin client in the same endpoint family blocks creation proposals that share the finding's requirement. An approved helper for unrelated requirements remains eligible. Grounded auth and error utilities appear as advisory findings.
- The patch request accepts bounded UTF-8 PHP create and modify operations. Creation requires an explicit proposal in the approved plan. Modification requires approved file scope, a SHA-256 precondition, and exactly one match for each ordered search block. The service rejects unsafe paths, collisions, and recognizable raw credentials. The current approval schema has no delete action.
- All step dependencies must already have commits. The service builds the full candidate tree before publishing any ref. The execution branch and one step record are published together in a Git ref transaction. An exact replay returns the original step commit, and a different patch for an applied step returns a conflict.
- The service accepts structured input and leaves patch generation to the caller. It runs only fixed local Git operations with isolated configuration and without checkout filters. PHP execution, external Git operations, sandbox validation, and patch acceptance remain outside this milestone.

### Milestone 5.3 — Hardened Docker PHP Sandbox & Validation Orchestrator

Build the separate validation image on the host before starting validation. The image pins the PHP base by digest and verifies the PHPStan and PHPUnit PHAR checksums. Runtime containers are configured to use the local image without pulling.

```sh
docker build -t iap-php-exec-sandbox:1.1.1 docker/php-exec-sandbox
```

- `POST /executions/{run_id}/steps/{step_id}/validate` under an integration rechecks workspace access and the approval binding. It verifies the step commit and dependency receipts, audits its changed paths against the approved scope, and scans new text for recognizable credentials, selected unsafe PHP calls, and origins outside the approved service specification.
- The sandbox mounts a temporary copy of eligible PHP files and the root Composer manifest as read-only input. It uses a read-only root filesystem, a 32 MiB noexec scratch filesystem, UID and GID 65532, no network, no added capabilities, and fixed CPU, memory, PID, time, and output limits. The Docker socket, project Git repository, database credentials, and uploaded ZIP are outside the container. The original PHP AST parser remains separate.
- Validation runs PHP lint, PHPStan level 0 with an image-owned configuration, and PHPUnit for conventional `tests/**/*Test.php` files. The image-owned launcher requires PHPUnit's suite-completion event and a successful application return. Premature termination is reported as `tests_incomplete`. Compatible Laravel repositories use the image's locked Laravel 13 dependencies and test bootstrap. The build installs this fixed dependency set with Composer plugins and scripts disabled. The project manifest is read as data to select compatible versions. The test bootstrap routes unmatched HTTP calls to a rejecting transport while Laravel's HTTP fakes work normally.
- The sandbox selects PHPUnit 11.5.57 or 12.5.47 using the project's explicit PHPUnit constraints. Without a PHPUnit constraint it defaults to 12.5.47 for the Laravel profile and 11.5.57 for generic PHP. A passing test receipt identifies the runner used. Unsupported constraints report `unsupported_dependency_profile` in the execution view and can be retried. Missing test files are marked skipped, and tests that need other unavailable dependencies can fail.
- Passed and failed validation receipts are retained in local Git under the exact step commit. Revalidating the current head uses the active receipt format and preserves older receipts for audit. The API returns check codes, paths, and the verified PHPUnit version for passing tests. Container output is otherwise discarded. Infrastructure errors such as Docker timeouts can be retried. A failed step can receive up to two caller-supplied structured repairs through the patch endpoint with `repair_of` set to the failed current commit. Repairs keep the approved scope and require the step to remain at the execution head.
- A passing validation receipt for each exact prerequisite commit is required before applying or validating a dependent step. This keeps a failed prerequisite at the execution head so it can be repaired. The new receipt version requires revalidation of any pre-release receipts created by the earlier exit-code-only launcher. Delivery, acceptance, retention, and deployment remain outside Phase 5.3.

### Milestone 5.4 — Delivery Artifacts, Immutable Acceptance Ledger & Retention Cleanup

All routes below are relative to `/api/v1/integrations/{case_id}/executions/{run_id}`.

| Route | Access | Behavior |
| --- | --- | --- |
| `POST /delivery` | Developer or admin | Prepare the immutable delivery after every approved step has a passing receipt for its current commit. Returns the same manifest on retry. |
| `GET /delivery` | Workspace member | Read the baseline and final commits, execution binding, final diff hash, and per-file sizes and hashes. |
| `GET /artifacts/{name}` | Workspace member | Download `final.diff`, `change-matrix.json`, `validation-summary.json`, `security-report.json`, or `rollback.patch`. |
| `POST /decisions` | Developer or admin | Submit `decision`, `execution_binding_digest`, and `expected_diff_sha256` with an `Idempotency-Key` header. Rejections require a reason. An identical retry by the same actor returns the recorded decision. |
| `POST /closeout` | Developer or admin | Close a run with a failed current step or a blocked authorization. Submit `execution_binding_digest` and `reason` with an `Idempotency-Key` header. |
| `GET /decisions` | Workspace member | Read the recorded decision, actor, and reviewed digests or closeout evidence. |

The decision transaction rechecks plan freshness, the approved snapshot, and the live Git baseline and head. Acceptance advances the case to `completed` and records both workflow transitions in the audit log. Rejection keeps the case approved so a new run can be authorized. PostgreSQL binds the decision to the saved delivery and blocks updates and deletes on both records.

Closeout records a `closed` decision against the original execution binding, releases the active run slot, and preserves the case's current workflow state. The immutable record includes the blocker, available Git commit IDs, and recorded validation receipts. An already published delivery stays available. Retrying with the same actor, key, binding, and reason returns the original closeout.

The forward and rollback patches preserve exact bytes and can be applied to the corresponding baseline and final tree. Each artifact is capped at 2 MiB. The service refuses publication if it recognizes sensitive content, including pre-existing credentials in diff context. Validation and security reports contain check results, codes, and paths, including skipped tests. Sandbox stdout and stderr are discarded.

The worker checks for expired accepted, rejected, and closed snapshots at startup and every minute. `EXECUTION_WORKSPACE_RETENTION_SECONDS` defaults to 72 hours from the decision. Cleanup removes the managed snapshot and its bare Git repository, then records the cleanup time. A failed cleanup waits five minutes before becoming eligible again so other expired snapshots can proceed. The source ZIP, delivery downloads, decisions, and audit records remain available. Pending reviews and unregistered directories are outside this sweep.

Migration `ec47aef73b97` adds the delivery, decision, and retention schema. Its downgrade refuses to run once review records exist.

### Milestone 5.5 — Frontend Execution Monitor, Diff Reviewer & Acceptance Experience

The **Execution & Delivery** tab confirms the current plan version and approval digest before creating a run. The API checks the expected digest during authorization. The tab loads workspace-scoped run history and polls active runs for current step commits, validation receipts, and preflight blockers. Once a patch advances the Git head, that commit must pass validation before another step can be applied, including a step with no dependencies. A failed head remains eligible for bounded repair. Viewers can inspect progress, artifacts, and decisions.

Reviewers can filter the saved unified diff by implementation step or changed file and download the delivery artifacts. The UI requires acknowledgement of the saved diff before acceptance or rejection and requires a reason for rejection or closeout. When preflight blocks an active run, the tab shows the reason and offers closeout to authorized reviewers.

---

## 8. Key Technical Risks & Mitigations

| Risk | Severity | Mitigation |
| :--- | :--- | :--- |
| **Framework Test Execution Needs `vendor/` Without Untrusted `composer install`** | High | Pre-bake pinned, offline Laravel/Symfony test dependencies into a read-only container layer or verified fixture cache (`--no-scripts --network=none`), clearly marking test-runtime coverage if an uploaded repo declares custom private packages. |
| **Patch Anchor Drift Across Multi-Step DAG Edits** | High | Commit each completed step inside the isolated worktree (`step.commit_sha`) so step $N+1$ reads freshly hashed `before_sha256` contents from disk before generating or applying patches. |
| **Stale Approval / Concurrent Input Change Mid-Execution** | High | Re-verify `execution_binding_digest` and `check_plan_freshness()` at preflight, before commit checkpoints, and at human acceptance time (`409` invalidation if stale). |
| **Bypassing Execution Governance via Legacy Workflow Endpoint** | Medium | Lock down manual `POST /workflow/transitions` transitions into `executing` and `completed` in Milestone 5.1 so Stage 8/10 transitions happen exclusively via `ExecutionRun` & `ExecutionDecision` services. |
| **Orphaned Worktree Disk Growth After Worker Crash** | Medium | Track workspace paths in `execution_workspaces` with explicit `retention_until`, disk quotas, and startup/periodic orphan cleanup inside `ExecutionWorker`. |
