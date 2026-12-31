# Final AI and frontend quality

This report describes the unstaged candidate based on `409979c0e102b1a100c01b25cb6646f23aae5f73` on `feature/phase-2-doc-ingestion`. The starting inventory was 19 modified tracked files and 28 new files, apart from the pre-existing provider file, recordings, storage and historical integration report. The earlier Linux output recorded 396 passes, the frontend 77 and Chromium nine. The original evidence remains in the [upgrade report](11-final-product-excellence-upgrade.md).

## Architecture and audit

| Area | Confirmed finding | Change or verification |
| --- | --- | --- |
| Planner retrieval | Supplementary operation descriptions followed document order. Tight budgets dropped the entire supplementary tier, even when one relevant operation would fit. The same source excerpt could repeat under several gaps. | Rank supplemental notes by the prioritized GapMatrix handoff and exact method/path. Try smaller note sets before falling back to core evidence. Share duplicate source excerpts while retaining all associated requirement IDs and source anchors. |
| Trust and authorization | Model context includes source text and derived descriptions. Provider and critic replies are also data. | Preserve framed untrusted data, grounding and schema checks, read-only critic verification, bounded repair, human approval and separate execution authorization. |
| Workflow navigation | The integration detail exposed a tablist without keyboard navigation or a named active panel. | Give the case workflow a distinct tab strip, keyboard navigation, selection, and programmatic tab-to-panel association. Deep links use the existing parameters. |
| Intake | File pickers offered limited selection feedback. | Added drop targets and a queue for documentation and ZIP. Review input before uploading. Links and folders retain their source-specific validation and existing API actions. |
| Evidence | The API supplied call-local transport, payload and guards, but several observations were missing from the requirement view. | Inspect static call evidence separately from classification and documentation. Show the target, receiver, exact source, invocation chain, headers, payload paths and guards where present. |
| Provider evaluation | Existing configuration provides provider, model, endpoint allowlist, token and cost limits, timeout and retry budget. The HTTP adapter uses strict JSON schema and temperature zero. | No provider API key was configured. No live comparison, cost claims or tuning. Mock and configured-transport regression paths use the same schemas and provenance checks. |
| Performance | The verified build already bundles the SPA as a single application entry. There is no production route-level profile that would justify virtualization or new infrastructure. | No caching or backend query changes. Compare candidate bundle sizes and measure evidence/context behavior on reproducible fixtures. |

The API intake accepts OpenAPI JSON/YAML, Postman, Markdown, HTML and PDF. DOCX remains an export format. Parser evidence flows through the ServiceSpec, CapabilityMap and GapMatrix into the planner. The existing compiler supplies prerequisite and scope authority even when the mock or configured provider returns suggestions. The reviewer and execution workspaces continue to expose the separate decision and receipt records. This pass makes targeted workflow improvements on top of the prior shell, dashboard, plan, delivery and audit work. It leaves workspace administration, notification preferences and deployment unavailable where the backend has no corresponding product feature.

## Evaluation design

The [v2 corpus and methodology](../../backend/evaluation/final-quality/v2/README.md) freeze twelve source-authored cases with six development and six holdout cases. The evaluator materializes PHP into a temporary Linux fixture, runs the Docker parser, checks exact operation identities and pinned evidence, and runs the offline mock and deterministic compiler. No PHP is executed by the evaluator. The fixture author is also the implementer. Independent oracle adjudication and reviewer ratings are pending. [Human review packet](../../backend/evaluation/final-quality/human-review-v1/README.md)

The old prompt placement result stays in the v1 corpus and its report. Keep v2 raw scores separate from any later adjudication. An absent body-mapping field, mismatched method, missing header, or ambiguous transport can mean different things for a transport requirement, its associated behavior, and permissible edit scope.

All ten positive controls were recovered, with zero missed coverage. The frozen oracle gave 20/23 exact dispositions and flagged one false-covered endpoint and two scope disagreements. Review identified a transport-versus-payload distinction, a wrong-method Bearer preservation case, and an authorized edit anchor omitted from the initial label. The original labels and counts were preserved. The v2 raw gates are therefore open. [Exact scores and disputed rows](../../backend/evaluation/final-quality/v2-results.md)

Fine-tuning is premature. These results point to representation and label semantics so far, and the evidence set is too small to justify training cost, data exposure or regression risk. Live model and payment-provider comparison were unavailable. No real transaction was attempted. Word page rendering remains unverified because a Word or LibreOffice renderer was unavailable on the verification host. Original Northstar 9/13, hosted CI, production deployment and actual provider behavior remain unverified.

## Final checks

| Check | Output |
| --- | --- |
| Linux backend | 397 passed, one existing telemetry deprecation warning, 208.83 seconds. Covers parser, PHPStan, PHPUnit, worker recovery, retention, identity, staging boundaries for executed patches, and delivery decisions. |
| Frontend | 77 tests passed across 18 files. TypeScript, ESLint and the production build passed. |
| Chromium | 9 passed in 1.4 minutes. The run used the actual application and disposable records, including ZIP, public GitHub and local folder intake, Word downloads, plan review and approval, separate execution authorization, validation and delivery. |
| Responsive and keyboard | Chromium tested desktop (1440 px), tablet (768 px) and mobile (390 px), tab selection and named panels, sidebar focus and Escape. Formal WCAG conformance and screen-reader coverage remain unverified. |
| Static checks | Ruff, Mypy across 144 source files and PHP lint across six parser and sandbox scripts passed. Bandit reproduced the ten low-severity findings and source snippets. |
| Frozen evaluation | Phase 6.1, Phase 8.1 at both caps and all 44 Phase 8.2 cases reproduced byte-identically against the prior candidate. All 23 planner handoff integration tests passed. Original v1 development and holdout remained 13/13 and 12/12. |

The first Linux suite used a temporary directory missing from the host-mounted volume. The parser and PHP sandbox could not mount the fixtures and the suite reported 37 failures and 52 setup errors. The rerun placed test temp files on the volume that Docker can bind. The first Chromium run passed eight scenarios and failed the Payments ZIP assertion because two evidence panels now expose independent locations with the same filename. The corrected test scopes its assertions to both panels, verifies the runtime qualification, and passed on the rerun. The raw logs for both attempts are in the local temporary run directory `iap-product-final-20261216`.

Gzip JavaScript increased from 138.25 kB to 139.51 kB and gzip CSS increased from 6.81 kB to 7.10 kB. Vite built the candidate in 10.56 seconds during this run. Across the 25 original synthetic cases, mean context size moved from 7,585 to 7,574 characters and maximum from 10,822 to 10,834. The relevance test checks bounded ordering rather than claiming broad model quality or production speed.

## Browser captures

These captures came from the final Chromium retry. Older recordings and screenshots were preserved.

| Screen | Capture |
| --- | --- |
| Workflow overview | [Desktop](../../artifacts/final-workflow-verification-20261216/05-detail-overview-desktop.png) · [Mobile](../../artifacts/final-workflow-verification-20261216/05-detail-overview-mobile.png) |
| Outbound evidence and Gap Analysis | [Payments](../../artifacts/final-workflow-verification-20261216/gap-operation-desktop.png) |
| Plan approval | [Confirmation](../../artifacts/final-workflow-verification-20261216/approval-desktop.png) |
| Delivery | [Acceptance and receipt](../../artifacts/final-workflow-verification-20261216/delivery-desktop.png) |

The tested application is a local release candidate. The v2 raw safety gates and independent human review are still open. Live model comparison, real payment behavior, Word page layout and deployment remain external verification items.

## Proposed checkpoint

Suggested commit message

```text
feat: finalize AI intelligence and product experience
```

The existing provider change retains raw Git hash `2e539b9af2b95d69c38caa3bb5778dfcd46dc0fe`. The six historical recordings, `backend/storage/`, and the pre-existing test report remain outside the proposed checkpoint. Checks used only disposable test databases. Accepted FreshCart artifacts and existing worktrees were preserved. The index is empty and no commit was created.

### Modified tracked files (25)

```text
backend/app/services/ai/context_builder.py
backend/app/services/ai/prompts.py
backend/app/services/ai/review_coordinator.py
backend/app/services/ai/runner.py
backend/tests/integration/test_phase4_3_plan_lifecycle_integration.py
backend/tests/unit/test_plan_self_review.py
docs/project-closure/06-demonstration-runbook.md
docs/project-closure/README.md
frontend/e2e/execution.spec.ts
frontend/e2e/payments.spec.ts
frontend/e2e/repository-input.spec.ts
frontend/e2e/responsive.spec.ts
frontend/src/components/layout/AppLayout.tsx
frontend/src/features/documentation/DocumentationTab.tsx
frontend/src/features/planning/ExecutionGovernanceStepper.tsx
frontend/src/features/planning/GapMatrixTab.tsx
frontend/src/features/repository/RepositoryTab.tsx
frontend/src/main.tsx
frontend/src/pages/IntegrationDetailPage.tsx
frontend/src/pages/NewIntegrationPage.tsx
frontend/src/pages/OverviewPage.tsx
frontend/src/styles/integration-detail.css
frontend/src/test/documentation_workflow.test.tsx
frontend/src/test/governance_lifecycle.test.tsx
frontend/src/types/api.ts
```

### New checkpoint files (41)

```text
artifacts/final-product-review-20261216/02-overview-desktop.png
artifacts/final-product-review-20261216/02-overview-mobile.png
artifacts/final-product-review-20261216/02-overview-tablet.png
artifacts/final-product-review-20261216/04-new-integration-desktop.png
artifacts/final-product-review-20261216/approval-desktop.png
artifacts/final-product-review-20261216/delivery-desktop.png
artifacts/final-product-review-20261216/execution-desktop.png
artifacts/final-product-review-20261216/execution-mobile.png
artifacts/final-product-review-20261216/gap-operation-desktop.png
artifacts/final-product-review-20261216/php-evidence-desktop.png
artifacts/final-product-review-20261216/roadmap.png
artifacts/final-workflow-verification-20261216/05-detail-overview-desktop.png
artifacts/final-workflow-verification-20261216/05-detail-overview-mobile.png
artifacts/final-workflow-verification-20261216/approval-desktop.png
artifacts/final-workflow-verification-20261216/delivery-desktop.png
artifacts/final-workflow-verification-20261216/gap-operation-desktop.png
backend/app/services/ai/prompt_data.py
backend/evaluation/final-quality/human-review-v1/README.md
backend/evaluation/final-quality/human-review-v1/adjudicator-key.md
backend/evaluation/final-quality/human-review-v1/result.schema.json
backend/evaluation/final-quality/human-review-v1/sample-cases.json
backend/evaluation/final-quality/human-review-v1/scoring-sheet.json
backend/evaluation/final-quality/remediation-v1/README.md
backend/evaluation/final-quality/remediation-v1/verify.py
backend/evaluation/final-quality/v1/README.md
backend/evaluation/final-quality/v1/cases.json
backend/evaluation/final-quality/v1/gold.json
backend/evaluation/final-quality/v1/manifest.json
backend/evaluation/final-quality/v1/measure.py
backend/evaluation/final-quality/v2-results.md
backend/evaluation/final-quality/v2/README.md
backend/evaluation/final-quality/v2/cases.json
backend/evaluation/final-quality/v2/manifest.json
backend/evaluation/final-quality/v2/measure.py
backend/evaluation/final-quality/v2/oracle.json
backend/tests/unit/test_prompt_data_isolation.py
docs/project-closure/11-final-product-excellence-upgrade.md
docs/project-closure/12-final-ai-and-frontend-quality.md
frontend/src/features/planning/OutboundEvidence.tsx
frontend/src/styles/workspace.css
frontend/src/test/workspace_overview.test.tsx
```
