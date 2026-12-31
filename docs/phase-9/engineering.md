# Phase 9 engineering review

This is a working-tree evaluation on feature/phase-2-doc-ingestion, based on 60ecc2cbc82f895ae13ca653709e265c0ef97483 plus existing local changes. It is not a clean checkout of that commit. The active code had moved beyond PROJECT_PROGRESS.md. See [system architecture](../project-closure/02-system-architecture.md) and [the measured comparison](evaluation.md).

## Baseline and corrections

The worker uses OpenAPI extraction and ServiceSpec normalization, ZIP inspection and restricted PHP AST batches, Laravel or generic adaptation and an advisory repository index. The matcher constructs a deterministic GapMatrix. The planner retrieves operation sections and compiles provider proposals against pinned scope. A separate bounded critic and deterministic checks precede report publication. Review, authorization, isolated patching, validation, acceptance and write-back remain separate. This evaluation used the production components offline with the existing in-memory review ledger. It ran no user workflow.

The initial warehouse run matched all seven selected production call edges, but every finding went to investigation. Its unpublished draft is recorded only for measurement. The coordinator correctly refused publication. Preserving that refusal matters more than producing a plan at any cost.

| Reproduction and root cause | Change and regression protection |
|---|---|
| A fixed numeric Laravel retry made a literal request target dynamic. The fluent chain allowlist rejected retry. | docker/php-ast-parser/bin/outbound_flow.php accepts one or two positional literal integers with positive attempts and nonnegative delay. Callback, unpacked, named and calculated variants remain unproven. Mailer control covers both sides. |
| A controller returning its first call on a typed service parameter left a route disconnected. The first-use check only examined expression statements. | docker/php-ast-parser/bin/parse_repo.php recognizes a direct return under the prior proof rules. A prior reassignment remains disqualifying. The adapter still requires a unique eligible route to promote coverage. |
| Once reachable, the order request's Bearer hint wrongly satisfied OAuth. Unreachable consumers could also be called missing. | app/services/planning/gap_matcher.py separates OAuth lifecycle from transport and asks for evidence on ambiguous dependent rows. Optional parameters do not imply mandatory work. Preserves the existing header guard and absence checks on established missing operations. plan_review.py and requirement_extractor.py carry forward the prior version gates. |
| A documented return callback was absent from the matrix. | app/services/ingestion/openapi_parser.py and app/services/spec/normalizer.py preserve a callback constraint with a source pointer, method and required field inventory. Expressions are never contacted. This is a review prompt, not an inbound implementation claim. |
| Tests, queued callers and save sites appeared in the index without matching behavioral recommendations. | app/services/analysis/repository_index.py and app/services/planning/developer_guide.py traverse bounded typed incoming sites, reference candidate tests, request rules and side effects, and surface operation policy. Observations do not establish causality. plan_review.py gives retry-specific acceptance checks. No extra PHP file is authorized. |
| The compact context dropped all developer guidance. The critic saw only early test hints. | app/services/ai/context_builder.py retains a redacted preview for up to 12 scoped rows when it fits. The original compact fallback remains intact. review_findings.py and review_coordinator.py surface pinned consumer probes in separate critique, version v1.4.0. No new provider privileges. |
| Absent status buckets, duplicate checks and altered dependencies could escape report reconciliation. | app/services/planning/report_quality.py checks all summary counts, scope multiplicity, dependency order and ancestors, acceptance text and guidance ownership. Six mutation cases fail closed. |
| Runtime identity and outdated report assertions | app/core/config.py advances docs-1.7 to 1.8, php-repo-1.10 to 1.11, gap-rules-1.14 to 1.15. Dockerfile, root README and docs/api-contracts.md specify parser 1.3.2. tests/integration/test_phase4_1_gap_analysis_integration.py pins the new rule. test_phase4_4_plan_approval_integration.py requires the new refund operation in the v2 report and excludes its IDs from all implementation steps. |
| Reproducibility | backend/evaluation/phase9 contains source, contract, expectations, pins, runner and scorer. tests/integration/test_phase9_quality.py covers the independent controls, provider budget, compact handoff and end-to-end static fixture. |

The local parser image was derived offline from the existing 1.3.1 image with the two parser files and updated label. A clean network build of the Dockerfile was not evaluated. Restart and deployment are outside this assessment.

## Provider boundary

The existing HTTPX adapter has structured JSON parsing, size and timeout limits, sanitized logs and optional usage reporting. The coordinator caps attempts and reserves calls and tokens including repairs. This phase leaves HTTPX untouched. Live latency, malformed output frequency, rate limits, billing and reasoning remain unmeasured. The runner's CLI uses only mock. For a later authorized comparison call replay with a configured adapter, an explicit model, positive token limit and 1–6 calls under an external spend cap. Retain its returned models and telemetry in a fresh directory and run the same scorer. Missing usage is unknown. The evaluation ledger is ephemeral and cannot enforce a cumulative multi-run spend limit.

## Preservation

No frontend, approval, execution, delivery or user database change was needed. New databases used ephemeral PostgreSQL 16 on random loopback ports with test-only roles. Existing test databases were not used. The initial raw inventory covered 142 existing evaluation files. No historical labels or baselines were edited. Prior unrelated local changes remain in place.
