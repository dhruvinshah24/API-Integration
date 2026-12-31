# Security and safety

The platform accepts untrusted documents, repository snapshots and provider responses. Its controls act at ingestion, planning, authorization, execution and delivery. This section describes implemented controls and the tests that exercised them. Independent security certification and penetration testing are outside the recorded verification.

```mermaid
flowchart LR
    Uploads["Untrusted documents and PHP"] --> Intake["Size, path, format and network checks"]
    User["Authenticated workspace actor"] --> Gate["RBAC and workflow authorization"]
    Intake --> Stored["Pinned input snapshots and structured facts"]
    Stored --> Parser["Non-root, offline AST container"]
    Stored --> Context["Bounded, redacted planner context"]
    Context --> Model["Mock or explicit HTTPS AI provider"]
    Model --> Compiler["Structured validation and deterministic scope checks"]
    Parser --> Compiler
    Compiler --> Gate
    Gate --> Approval["Human plan decision and approval binding"]
    Approval --> Start["Separate authorized execution request"]
    Start --> Patch["Scoped patch in isolated Git"]
    Patch --> Sandbox["Non-root, offline sandbox with read-only inputs"]
    Sandbox --> Delivery["Commit-bound reports and receipts"]
    Delivery --> Decision["Human delivery decision and retention"]
    Gate --> Audit["Append-only audit and decision ledgers"]
    Decision --> Audit
```

## Identity and decision gates

- JWT authentication identifies the actor. Workspace membership and role control read and write access. Case and run lookups are scoped to the workspace. The acceptance test used different developer and reviewer identities. The UI can record a self-approval under its current role policy, so separate actors in the demonstration should be described as the verified workflow and an operational practice. [Actor dependency](../../backend/app/api/deps.py) · [Plan review view](../../frontend/src/features/planning/PlanReviewTab.tsx) · [Acceptance test](../../backend/tests/integration/test_phase5_4_delivery.py)
- A human plan decision records the approved version and binding digest. Replaced inputs can make an approval stale. The execution endpoint requires a separate request against a still-applicable approval. Before preparation or acceptance, the service checks the run, current head, receipts and the applicable bindings. [Plan decisions](../../backend/app/services/policy/approval_service.py) · [Execution authorization](../../backend/app/services/execution.py) · [Delivery decisions](../../backend/app/services/execution_review.py)
- PostgreSQL restricts the application role on audit and decision records. Approval and execution decision records have database immutability protections. The worker records job and execution outcomes, and retention cleanup handles eligible workspaces while preserving the saved delivery record. [Migrations](../../backend/alembic/versions) · [Retention service](../../backend/app/services/execution_retention.py)

## Intake and AI boundaries

| Threat area | Implemented control |
| --- | --- |
| Public network retrieval | The URL fetcher validates HTTPS and public destinations, pins the resolved address, checks redirect targets and bounds transfer and timeout. Public GitHub ingestion uses supported GitHub paths and bounded pinned transport. [URL transport](../../backend/app/services/ingestion/url_fetcher.py) · [GitHub retrieval](../../backend/app/services/repository/github.py) |
| Unsafe input files | Uploads have format and size bounds. ZIP inspection checks entry count, extraction limits and unsafe paths. Folder upload normalizes paths, rejects unsafe or conflicting components, and checks per-component UTF-8 size. Parsing adds format-specific limits. [ZIP inspection](../../backend/app/services/repository/zip_security.py) · [Folder upload](../../backend/app/services/repository/folder_upload.py) · [Documentation ingestion](../../backend/app/services/ingestion/service.py) |
| Sensitive input | AST evidence and logging apply redaction. AI context construction provides bounded, redacted evidence. Treat logs and prompts as sensitive operational records even when these controls are enabled. [AST redaction](../../backend/app/services/analysis/redaction.py) · [Context builder](../../backend/app/services/ai/context_builder.py) · [Logging](../../backend/app/core/logging.py) |
| Untrusted provider response | Provider content is parsed against structured schemas and checked against pinned requirement IDs, evidence and allowed scope. Configured HTTPS calls have endpoint checks, host pinning, timeouts and response bounds. An explicit provider host allowlist is enforced when configured. [Provider](../../backend/app/services/ai/httpx_provider.py) · [Validator](../../backend/app/services/ai/validator.py) |
| Unbounded AI work | Generation and critique use at most two refinements and six provider calls, also subject to the configured token budget. The ledger tracks attempts. Provider suggestions cannot create authenticated human decisions or grant patch paths. [Review coordinator](../../backend/app/services/ai/review_coordinator.py) · [Review ledger](../../backend/app/services/ai/review_ledger.py) |

## Git and validation boundaries

The execution service verifies the approved version, isolated baseline, step scope, file hash and allowed structured edit. Tests have their own supporting scope. The validator binds each result to the current commit. An intervening Git change can invalidate what a receipt covers. Repairs are bounded and tied to failed receipts for the same step. [Patch checks](../../backend/app/services/execution_patch.py) · [Step execution](../../backend/app/services/execution_steps.py) · [Receipt storage](../../backend/app/services/execution_validation_record.py)

The parser and validation container run under non-root UID/GID 65532 with read-only input mounts, no network, dropped capabilities and resource limits. Only bounded scratch space is writable. A trusted worker must be able to reach the Docker daemon to launch them. Access to that daemon is an operational trust boundary. The PHP containers receive neither the daemon socket nor a writeable host repository. [AST runner](../../backend/app/services/analysis/ast_runner.py) · [Validation runner](../../backend/app/services/php_validation_sandbox.py)

The receipt distinguishes failed, passed and unavailable checks. The delivery binds the exact implementation commit and change artifacts to a human decision. A download, passing lint, or static evidence does not establish provider behavior. [Delivery verification](../../backend/app/services/execution_verification.py) · [Verification scope](07-verification-and-benchmarks.md)
