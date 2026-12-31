# Technical handover

The [checkpoint index](README.md) identifies the code described here. Start a maintenance change by locating the route, its schema and service, and the test that exercises the resulting state transition.

## Repository map

| Path | What to inspect |
| --- | --- |
| [backend/app](../../backend/app) | FastAPI application factory, worker entry point and application logic |
| [backend/app/api](../../backend/app/api) | Route modules and authenticated actor dependencies |
| [backend/app/core](../../backend/app/core) | Settings, JWT/password utilities, error types and logging/redaction |
| [backend/app/db/models](../../backend/app/db/models) | SQLAlchemy persistence models |
| [backend/app/schemas](../../backend/app/schemas) | Pydantic request, response, evidence and execution contracts |
| [backend/app/services](../../backend/app/services) | Ingestion, analysis, planning, approval, patching, delivery and retention |
| [backend/alembic](../../backend/alembic) | Schema revisions and database privileges |
| [backend/tests](../../backend/tests) and [backend/evaluation](../../backend/evaluation) | Unit tests, PostgreSQL/Docker integration tests, frozen inputs and replay tools |
| [docker](../../docker) and [scripts](../../scripts) | PHP images, PostgreSQL initialization and backup/restore scripts |
| [frontend/src](../../frontend/src) and [frontend/e2e](../../frontend/e2e) | UI, API client and Playwright scenarios |
| [docs](..) | Historical designs, API contracts, and this handover |

## Service map

| Concern | Implementation |
| --- | --- |
| Intake and storage | [Ingestion service](../../backend/app/services/ingestion/service.py), [repository service](../../backend/app/services/repository/service.py), and [storage service](../../backend/app/services/storage/service.py) enforce bounds, store artifacts and record metadata. |
| CapabilityMap | [Repository worker handler](../../backend/app/worker/handlers/analyse_repo.py) validates parser output and builds evidence through [analysis adapters](../../backend/app/services/analysis/adapters). |
| GapMatrix | [Gap worker handler](../../backend/app/worker/handlers/analyse_gaps.py) uses the [matcher](../../backend/app/services/planning/gap_matcher.py) and [provenance validator](../../backend/app/services/planning/provenance_validator.py). |
| IntegrationPlan | [Plan worker handler](../../backend/app/worker/handlers/generate_plan.py) loads pinned versions, runs generation and publishes a version only after validation. [Plan compiler](../../backend/app/services/planning/plan_compiler.py) handles dispositions and evidence scope. |
| Approval and execution | [Approval service](../../backend/app/services/policy/approval_service.py) persists plan decisions. [Execution service](../../backend/app/services/execution.py) handles preflight and authorization. [Workspace](../../backend/app/services/execution_workspace.py), [Git](../../backend/app/services/execution_git.py) and [patch](../../backend/app/services/execution_patch.py) services establish the baseline and check each change. |
| Validation and delivery | [Execution validation](../../backend/app/services/execution_validation.py) assembles checks and receipts. [Delivery artifacts](../../backend/app/services/execution_artifacts.py), [post-execution verification](../../backend/app/services/execution_verification.py), and [execution review](../../backend/app/services/execution_review.py) handle evidence and final decisions. |

## Data model and lifecycle records

| Entity group | Links and lifecycle |
| --- | --- |
| Users, workspaces and memberships | Membership ties a user to a workspace role. Cases belong to a workspace. Authorization checks the actor against the requested case. [Identity models](../../backend/app/db/models/auth.py) · [Case model](../../backend/app/db/models/case.py) |
| Documents and repository snapshots | DocumentationSource owns extracted sections. ServiceSpecification records the normalized version for a case. RepositorySource identifies a snapshot and manifest. CapabilityMapRecord anchors its analysis to the repository source. [Documentation models](../../backend/app/db/models/documentation.py) · [Repository models](../../backend/app/db/models/repository.py) |
| Gap, planning and review | GapMatrixRecord binds the analyzed inputs. IntegrationPlan and PlanStep retain the compiled plan and scope. AiPlanRun records model attempts and review information. PlanApproval records version-specific decisions. [Planning models](../../backend/app/db/models/planning.py) |
| Execution | ExecutionRun tracks authorization, initialization, lifecycle and retention. ExecutionDelivery and ExecutionDecision preserve the manifest and human review. Git step and validation records associate outputs with commits. [Execution models](../../backend/app/db/models/execution.py) · [Receipt storage](../../backend/app/services/execution_validation_record.py) |
| Jobs and audit | Jobs track state, attempts and leases. Idempotency records protect repeat submissions. AuditEvent records actions. [Job models](../../backend/app/db/models/job.py) · [Audit model](../../backend/app/db/models/audit.py) |

Audit events are append-only to the application role. Approval, delivery and execution decision rows also have database protections against mutation. Operational state such as job progress, current version pointers and cleanup timestamps can change. [Security and safety](08-security-and-safety.md)

## API groups

Paths start with `/api/v1`. In the case-specific rows below, append the path to `/integrations/{case_id}`. Read endpoints use the authenticated workspace actor. Governed writes require developer or admin access. Execution and approval perform additional service-level checks.

| Group | Representative routes |
| --- | --- |
| Health and identity | `GET /health`, `POST /auth/login`, `GET /auth/me`, `GET /workspaces` |
| Cases and jobs | `/integrations`, `/integrations/{case_id}`, `/jobs`, plus case-specific `/workflow` and `/audit` |
| Documentation and repository | `/documentation`, `/documentation/url`, `/analyse-docs`, `/service-spec`, `/repository`, `/repository/link`, `/repository/folder`, `/analyse-repo`, `/capability-map` |
| Planning and approval | `POST /gap-analysis`, `GET /gaps`, `/plans`, `/plans/{version}/submit`, `/plans/{version}/decisions`, and versioned `/gaps/{version}/report.docx` and `/plans/{version}/report.docx` |
| Execution and delivery | `/executions/preflight`, `POST /executions`, then run-specific `/progress`, `/steps/{step_id}/patch`, `/steps/{step_id}/validate`, `/delivery`, `/artifacts/{name}`, `/decisions`, and `/closeout` under `/executions/{run_id}` |

Use the [route modules](../../backend/app/api/v1) for methods, schemas and current requirements. The [API contracts](../api-contracts.md) also record historical design context.

## Parser and sandbox contracts

The parser image `iap-php-ast-parser:1.2.8` uses PHP 8.3 and nikic/php-parser 5.10.0. It gets a read-only snapshot at `/repo`. The runner bounds time, output, files and AST records, validates the JSON result, and allows only snapshot-relative paths. The parser runs without network access, with 256 MiB memory, 0.5 CPU and 32 processes.

The validation runner uses `iap-php-exec-sandbox:1.1.1` by default and `iap-php-exec-sandbox:1.1.4` for PHPStan and PHPUnit when the plan includes approved supporting tests. It mounts a prepared tree at `/workspace` read-only, gives the container bounded temporary space and invokes PHP lint, PHPStan 2.4.0 and available PHPUnit 11 or 12 offline. It uses 256 MiB memory, one CPU, 32 processes and no network. Validation policy `v5` sets the PHP CLI limit to 224 MiB for scoped PHPStan. Both runners use UID/GID 65532, no added Linux capabilities and no-new-privileges. [Parser runner](../../backend/app/services/analysis/ast_runner.py) · [Validation runner](../../backend/app/services/php_validation_sandbox.py) · [Tool pins](../../docker/php-exec-sandbox/Dockerfile)

## AI contract

[AIProvider](../../backend/app/services/ai/base.py) accepts an instruction, bounded context and a structured output schema. The [context builder](../../backend/app/services/ai/context_builder.py) constructs a redacted evidence packet. [MockAIProvider](../../backend/app/services/ai/mock_provider.py) runs offline. The optional [HTTPX provider](../../backend/app/services/ai/httpx_provider.py) requires explicit endpoint and model configuration and enforces host and transport constraints.

The [validator](../../backend/app/services/ai/validator.py) checks schemas and references. The review coordinator permits an initial plan and up to two refinements within a maximum of six provider calls and the configured token budget. The review ledger retains events and spending. AI proposes and critiques work. The compiler, API and execution services enforce facts, scope, authorization and acceptance.
