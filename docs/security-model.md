# Security Model & Threat Controls

**Primary Source:** `reference/final_report.pdf` (Section 07) + Phase 0 Security Amendments  
**Status:** Phase 1 Security Baseline Implemented & Verified (Milestones 1.1–1.8)

---

## 1. Core Security Principles **[From Report + Approved Decision]**

1. **Untrusted Input Boundary:** All provider documentation (URLs/files) and scanned repository source code are treated strictly as untrusted data. Neither documentation text nor AI output can grant permissions or trigger commands.
2. **Human-in-the-Loop Gate:** The backend state machine and policy checks control all workflow transitions. AI cannot approve its own plans or initiate execution.
3. **No Real Company Data Until Approved:** Development uses only synthetic repositories inside `samples/`, public/mock documentation, `MockLLMClient`, and mock/sandbox APIs.
4. **No Generated-Code Execution in Phase 1:** Phase 1 builds only harmless dummy jobs in the worker; code patching and sandboxed execution are deferred to Phase 6.

---

## 2. Execution Worker & Sandbox Security Boundary **[Approved Decision]**

Phase 5.1 verifies workspace membership and the developer or administrator role, recomputes the digest bound to the immutable approval, rechecks plan freshness, and hashes the stored ZIP before materialization. The bounded extractor rejects unsafe ZIP paths and entry types. Authorization uses the application database role, with updates restricted to run lifecycle fields. Phase 5.1 issues no worker jobs and launches no processes. The worker and sandbox controls below describe later execution milestones.

There is a strict separation between the **Trusted Execution Worker** and the **Untrusted Sandbox Container**:

- **Trusted Execution Worker (`backend/app/worker`):**
  - Runs as a platform service controlled by our codebase.
  - Polls PostgreSQL jobs, validates approval/hash/commit bindings, creates `git worktree` directories, validates structured JSON patches, and orchestrates restricted Docker containers.
- **Restricted Sandbox Container (Untrusted Execution Environment):**
  - **NEVER mounts `/var/run/docker.sock`** (no container-in-host-Docker escape vector).
  - **NEVER receives unrestricted host filesystem access** (only the specific task worktree and a scratch `/tmp` mount).
  - Runs as a **non-root UID/GID** with `--cap-drop=ALL`, `--security-opt=no-new-privileges`, read-only root filesystem where feasible, and strict memory/CPU/PID limits.
  - Runs with `--network=none` by default during unit/mock/contract tests; live sandbox tests (if explicitly approved later) run separately with strict allowlisting.

---

## 3. Threat-to-Control Matrix

| Threat | Control Mechanism | Phase Introduced |
| :--- | :--- | :--- |
| **Arbitrary Filesystem Path Access** **[Approved Decision]** | Repository paths restricted to canonicalized subpaths inside `samples/` in MVP. Protected artifact storage enforces a single configured root directory. | Phase 1 (Storage) & Phase 3 (Repo) |
| **Path Traversal & Symlink Escapes** **[Approved Decision]** | Reject `..`, null bytes, and absolute paths; resolve paths with `Path.resolve(strict=...)` and verify `resolved.is_relative_to(allowed_root)`; refuse symlinks pointing outside the allowed root. | Phase 1 (Storage) & Phase 6 (Patches) |
| **Secret Exposure** **[From Report]** | Exclude `.env*`, `*.pem`, `*.key`, `credentials*`, and secret files during analysis; run secret regex/entropy redaction before sending context to any LLM or writing structured logs; never store plaintext secrets in DB. | Phase 1 (Logging) & Phase 3 (Scanner) |
| **Unauthorised Job Execution** **[Approved Decision]** | JWT auth + workspace RBAC (`admin`, `developer`, `viewer`) checked on every sensitive endpoint; execution jobs require an explicitly approved, non-stale plan triggered by an authorised user (`developer`/`admin`). | Phase 1 (RBAC) & Phase 5/6 (Exec) |
| **Duplicate Job Processing** **[Approved Decision]** | API accepts `Idempotency-Key` stored in `idempotency_keys`; worker claims jobs atomically with `SELECT ... FOR UPDATE SKIP LOCKED`, lease tokens, `lease_expires_at`, and heartbeats; stale leases recovered cleanly with bounded `max_attempts`. | Phase 1 (1.5 & 1.6) |
| **Stale Approvals** **[From Report + Approved]** | Task approvals bind to `(doc_bundle_hash, commit_sha, plan_version)`. Any doc update or repo commit mismatch marks the plan `stale` and blocks execution. | Phase 5 |
| **Unapproved Dependency Modifications** **[From Report + Approved]** | Structured patch validator blocks modifications to `pyproject.toml`, `requirements*.txt`, `poetry.lock`, etc. unless the approved task carries explicit `dependency_change` approval; `pip-audit` + licence checks required before adding packages. | Phase 6 |
| **Patch Ambiguity / Drift** **[Approved Decision]** | Structured JSON search/replace patches must match exactly once against expected file SHA-256 state and remain strictly inside the task's `allowed_files`. Ambiguous or stale matches are rejected before touching disk. | Phase 6 |
| **SSRF / Unsafe Doc URLs** **[From Report]** | HTTPS only; DNS resolution checked against private/loopback/link-local/reserved IP blocks before connect and on every redirect; size & timeout caps enforced. | Phase 2 |
| **Prompt Injection** **[From Report]** | Untrusted docs/code wrapped in data-only delimiters; LLM outputs strictly validated against Pydantic schemas; zero shell command execution from LLM text. | Phase 3 & 4 |
| **Audit Tampering** **[Approved Decision]** | `audit_events`, `plan_approvals`, and Phase 5 `execution_decisions` are append-only in application code and enforced by `SELECT, INSERT`-only `iap_app` grants + DB immutability triggers blocking `UPDATE`/`DELETE`. | Phase 1, 4.4 & 5 |
| **Execution Sandbox Compromise / Supply Chain** **[ADR-022]** | Separate `iap-php-exec-sandbox` container keeps `iap-php-ast-parser` untouched; `--network=none` default, UID `65532:65532`, `--cap-drop=ALL`, `--read-only` rootfs, noexec `/tmp`, strict memory/CPU/PID/timeout/output bounds, zero Composer scripts (`--no-scripts`), and cryptographic `execution_binding_digest` preflight + replay verification. | Phase 5 (Design) |
