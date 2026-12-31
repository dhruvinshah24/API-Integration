# System architecture

The platform has a React client, a FastAPI application, and a separately started Python worker. They share versioned case data through PostgreSQL and use local storage for input and execution artifacts. PHP parsing and validation run in separate short-lived Docker containers. [API entry point](../../backend/app/main.py) · [Worker entry point](../../backend/app/worker/__main__.py)

```mermaid
flowchart LR
    UI["React client"] --> API["FastAPI and workspace authorization"]
    API --> Intake["Documentation and repository ingestion"]
    Intake --> Blob["Local content and execution storage"]
    API --> PG[("PostgreSQL: cases, jobs, versions and audit")]
    PG --> Worker["Separate Python worker"]
    Worker --> Spec["ServiceSpec normalization"]
    Worker --> Parser["Restricted Docker PHP AST parser"]
    Parser --> Cap["CapabilityMap and source anchors"]
    Spec --> Gap["Deterministic GapMatrix"]
    Cap --> Gap
    Gap --> Plan["Plan generation, critique and deterministic checks"]
    Plan <--> Provider["Offline mock or configured provider"]
    Plan --> PG
    API --> Approval["Human plan approval"]
    Approval --> Auth["Separate execution authorization"]
    Auth --> Git["Isolated Git workspace and scoped patching"]
    Git --> Sandbox["Restricted Docker PHP validation"]
    Sandbox --> Review["Delivery, receipts and human decision"]
    Review --> PG
    Git --> Blob
    Review --> Blob
```

## Component responsibilities

- **Frontend.** Authentication, workspace selection and integration cases lead to documentation and repository upload, analysis results, gap and plan review, approval, Execution & Delivery, and audit history. React Query manages server state. [Frontend entry point](../../frontend/src/main.tsx) · [Case detail view](../../frontend/src/pages/IntegrationDetailPage.tsx)
- **API and worker.** The API enforces authenticated workspace access and records uploads, jobs, and governed decisions. The worker claims database-backed jobs, maintains leases, and runs documentation analysis, repository analysis, GapMatrix computation, and plan generation. Patch, validation, and delivery operations are exposed through the execution API. [Job runner](../../backend/app/worker/runner.py) · [Execution routes](../../backend/app/api/v1/execution.py)
- **Documentation.** OpenAPI 3.x JSON/YAML and Postman v2.0/v2.1 extract structured API facts. Markdown and HTML extract bounded text and sections, and PDF extraction uses text-bearing pages. Public HTTPS document retrieval is checked and bounded. The normalizer merges extracted facts and records evidence and conflicts in ServiceSpec. [Ingestion](../../backend/app/services/ingestion) · [Normalizer](../../backend/app/services/spec/normalizer.py)
- **PHP analysis.** The parser emits bounded AST-derived records. Python builds symbol and configuration context and selects Laravel, Symfony, or generic PHP adapters using observed evidence. CapabilityMap retains call locations, effective operation details and uncertainty. Framework inference alone supplies no operation-level match. [Parser source](../../docker/php-ast-parser/bin/parse_repo.php) · [Adapter registry](../../backend/app/services/analysis/adapters/registry.py)
- **Planning.** The matcher classifies requirements against pinned facts. The planner builds constrained context for the AIProvider, validates structured output, and compiles evidence-supported dispositions. A bounded critic can request refinements. Deterministic checks own classification, evidence validity, publication and execution scope. [Matcher](../../backend/app/services/planning/gap_matcher.py) · [Review coordinator](../../backend/app/services/ai/review_coordinator.py)
- **Execution.** Approval and authorization lead to an isolated snapshot and Git history. The patch service checks exact scope and file preconditions. The sandbox checks the approved change and any applicable offline tests. The delivery service binds reports, artifacts, and human decisions to the resulting commit. [Git service](../../backend/app/services/execution_git.py) · [Delivery review](../../backend/app/services/execution_review.py)

## Technology stack

| Layer | Technology | Actual responsibility |
| --- | --- | --- |
| Client | React 18.3.1, TypeScript 5.7.2, Vite 6.4.6, React Router and TanStack Query | Browser interface, development proxy, builds, route and request state |
| API and worker | Python 3.12, FastAPI, Uvicorn, Pydantic | REST API, contracts, job processing and workflow |
| Persistence | PostgreSQL 16, SQLAlchemy 2.x, psycopg, Alembic | Relational state, transactions, leases, versioning and schema migrations |
| Documents | PyYAML, Beautiful Soup, pdfminer.six, python-docx | YAML decoding, HTML and PDF extraction, Word export generation |
| AI | Offline mock, optional HTTPX OpenAI-compatible provider | Structured plan generation and critique |
| PHP evidence | PHP 8.3, nikic/php-parser 5.10.0, Docker parser 1.2.8 | Bounded static records from read-only snapshots |
| Controlled execution | Git, Docker validation images 1.1.1 and 1.1.4, PHP lint, PHPStan and PHPUnit | Approved patching, validation, and commit-bound receipts |

See the [backend dependency pins](../../backend/pyproject.toml), [frontend dependency pins](../../frontend/package.json), and [installation guide](05-installation-and-operations.md). For earlier design context, see the [architecture record](../architecture.md).
