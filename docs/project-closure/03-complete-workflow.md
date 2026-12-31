# Complete workflow

| Stage | Inputs, decisions and outputs |
| --- | --- |
| 1. Documentation ingestion | Upload OpenAPI, Postman, text PDF, Markdown or HTML, or retrieve a supported document via public HTTPS. Sources receive content and source identifiers. Analysis merges facts into a versioned ServiceSpec. Precedence is OpenAPI → Postman → Markdown → HTML → PDF. Conflicts retain source evidence and the resolution rule. Requirements derive deterministic identities from normalized facts, including operation context where relevant. [Normalizer](../../backend/app/services/spec/normalizer.py) · [Requirement extractor](../../backend/app/services/planning/requirement_extractor.py) |
| 2. Repository ingestion | Upload a ZIP, retrieve a supported public GitHub repository, or upload a local folder. The service saves a bounded snapshot with paths, hashes and a manifest. Ingestion checks normalized paths and ZIP entries before use. Public GitHub snapshots retain retrieval provenance. [Repository service](../../backend/app/services/repository/service.py) |
| 3. PHP analysis | The worker runs the Docker AST parser on a snapshot. The analyzer uses symbols, configuration context and a selected framework adapter or generic fallback. It records recognized calls, exact source anchors, reachability and local helper relationships in CapabilityMap. [Analysis handler](../../backend/app/worker/handlers/analyse_repo.py) |
| 4. GapMatrix | The matcher compares an API requirement with a specific outbound request. It considers receiver, transport, effective method, host and target, then attaches headers, payload paths, and guards to the consuming call. A header seen on another request or a guard attached to a different payload cannot establish coverage. Ambiguous origins, unresolved calls and incomplete validation remain partial or investigative as warranted by the evidence. [Gap matcher](../../backend/app/services/planning/gap_matcher.py) |
| 5. IntegrationPlan | Stable requirement IDs and evidence flow into the planner. The compiler checks implementation, investigation and authorized human deferral. It validates paths, symbols, dependencies and acceptance checks while preserving uncertainty. The critic provides bounded feedback. The saved plan has a version, input fingerprints, structured steps and a content hash. [Compiler](../../backend/app/services/planning/plan_compiler.py) · [Review](../../backend/app/services/ai/review_coordinator.py) |
| 6. Plan approval | A developer submits a reviewable plan. An authorized human records a decision in the approval ledger. A digest binds the approval to the plan and inputs. Updated sources can invalidate the current plan or the applicability of an earlier approval while preserving history. [Approval service](../../backend/app/services/policy/approval_service.py) |
| 7. Execution authorization and patching | Preflight checks the approved version and current evidence. A separate execution request binds the approval digest and opens an isolated workspace. The service checks structured patch operations, paths and before-file hashes against the approved step and creates an isolated Git commit. [Execution service](../../backend/app/services/execution.py) · [Step execution](../../backend/app/services/execution_steps.py) |
| 8. Sandbox validation | Scope and security checks complement PHP lint, PHPStan and eligible PHPUnit tests. Unavailable suites are recorded as such. Repairs refer to a failed current step and are capped at two per step. Receipts bind results to the exact commit. [Validation service](../../backend/app/services/execution_validation.py) |
| 9. Delivery and acceptance | Delivery associates the final commit, diff, change matrix, validation summary, security report and rollback patch. An authorized human records acceptance or rejection. The post-execution comparison identifies static evidence and records behavioral verification separately. The audit trail preserves decisions and the worker handles retention of eligible workspaces. [Artifact generation](../../backend/app/services/execution_artifacts.py) · [Verification](../../backend/app/services/execution_verification.py) · [Retention](../../backend/app/services/execution_retention.py) |

```mermaid
sequenceDiagram
    actor Dev as Developer
    actor Rev as Reviewer
    participant API as API and workflow services
    participant Job as Worker
    participant AI as Planner and critic
    participant Git as Isolated Git
    participant PHP as PHP sandbox
    Dev->>API: Upload contract and repository snapshot
    Dev->>API: Queue analysis
    API->>Job: Claim persisted analysis jobs
    Job-->>API: Store ServiceSpec, CapabilityMap and GapMatrix
    Dev->>API: Request IntegrationPlan
    API->>Job: Claim generation job
    Job->>AI: Generate and check a scoped plan
    AI-->>Job: Return reviewable plan or investigation blocker
    Job-->>API: Save plan version and provenance
    Dev->>API: Submit plan version
    Rev->>API: Record approval
    Dev->>API: Authorize execution with approval digest
    API->>Git: Create isolated baseline
    Dev->>API: Apply approved structured patch
    API->>Git: Verify scope and publish step commit
    API->>PHP: Validate exact commit
    PHP-->>API: Record checks and receipt
    Dev->>API: Prepare delivery and review diff
    Rev->>API: Record delivery decision
```

DemoPay exercised this sequence with separate developer and reviewer accounts. Its static post-patch comparison found evidence for Bearer authorization. The receipt reported its behavioral suite as unavailable. [Delivery integration test](../../backend/tests/integration/test_phase5_4_delivery.py) · [Demo runbook](06-demonstration-runbook.md)
