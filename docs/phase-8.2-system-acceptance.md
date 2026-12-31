# Phase 8.2 system acceptance and handover

## Manager summary

The platform compares a provider contract with the actual HTTP calls in a PHP project. It explains which requirements have evidence, drafts scoped implementation steps, and records the questions that need human investigation. Plan approval, isolated execution authorization, and delivery acceptance are three separate decisions.

The FreshCart delivery covers the approved order payload validation work. Full BasketPay payment authorization, payment lookup, idempotency, and live order creation remain unverified.

## Architecture and controls

| Stage | Components and controls |
| --- | --- |
| Intake | React and FastAPI accept documentation and PHP snapshots. PostgreSQL stores versions, jobs and audit events. Source storage records content hashes. |
| Analysis | A non-root PHP 8.3 AST container feeds the CapabilityMap. The deterministic matcher binds coverage to a specific operation and outbound call. It retains provenance and uncertainty. |
| Planning | The mock provider is the default. The configured provider requires explicit settings and a permitted host. Redacted, bounded context is treated as untrusted input. The compiler and independent critic verify evidence, scope, prerequisites and dispositions. The review budget allows up to six provider calls and two refinements. |
| Authorization | Workspace roles restrict access. The approval digest binds the versioned plan to pinned inputs. Stale input invalidates applicability. Execution requires an explicit request using the current approval digest. |
| Execution | Structured patches use exact approved file scope and before hashes. Git publishes work in an isolated workspace. A passing receipt for the current head is required before another step or delivery. |
| Validation | PHP lint, PHPStan and available PHPUnit tests run with no container network, constrained resources, and read-only inputs. Validation receipts identify their commit. A missing behavioral suite remains unavailable in the report. |
| Delivery | The platform records the final diff, validation and security reports, change matrix, and rollback patch. A human decision binds the delivery digest and diff hash. Retention applies to execution workspaces. |

Phase 6 established benchmark evaluation, evidence-safe matching, deterministic plan review, bounded critique and post-execution verification. Phase 8.1 added PHP flow and call-path evidence. Phase 8.2 froze operation-level fixtures, tightened coverage, passed the pinned evidence into planning, and tested the integrated workflow.

## Reproduce locally

Follow the [setup commands](../README.md) with Python 3.12, Node and npm, Git, Docker Desktop or Docker Engine and Compose, PostgreSQL 16, and the pinned AST and validation images. Composer is used in the PHP image builds. Run the API and worker as separate processes, and start Vite from `frontend/`.

Set `TEST_DATABASE_URL` and `TEST_MIGRATION_DATABASE_URL` to a disposable database and use an isolated storage root before running integration tests. Database fixtures migrate and clear the test database. Keep the runtime application role separate from the migration role. Before migrating an existing installation, verify the connection target, create a backup and rehearse its restore in a separate instance. The [backup and restore commands](../README.md#4-database-backup--restore-verification) document the procedure.

Record the output of these commands from the isolated environment.

```powershell
# From backend/
.\.venv\Scripts\pytest.exe -v --tb=short
.\.venv\Scripts\ruff.exe check app tests alembic
.\.venv\Scripts\mypy.exe app tests
.\.venv\Scripts\bandit.exe -r app -c pyproject.toml
.\.venv\Scripts\alembic.exe current
.\.venv\Scripts\alembic.exe check

# From frontend/
npm.cmd ci
npm.cmd test
npm.cmd run typecheck
npm.cmd run lint
npm.cmd run build
```

## Demonstration plan

1. Use a synthetic case in a disposable database with its own storage. Sign in as the test developer and upload the OpenAPI contract and PHP ZIP. In a separate case, show the local folder input and repository provenance.
2. Run documentation and AST jobs. Open the Gap Analysis and expand one operation to show its documentation and its exact outbound PHP symbol. Show an unresolved requirement and the missing evidence.
3. Generate a plan and show its critique outcome, pinned operation ID, exact file and symbol, behavioral acceptance criteria, and investigation dispositions.
4. Submit the plan. Have the test reviewer sign in and review the digest, then explicitly approve the planned scope. Show that there is still no execution run.
5. Sign in as the developer, confirm the approval digest in preflight, and authorize the isolated run. Apply a structured change to the planned call and show the baseline and isolated Git commit.
6. Validate the current head in the sandbox. Show the lint, PHPStan and PHPUnit rows, including any unavailable tests. Show the post-execution requirement comparison separately from suite results.
7. Open the saved delivery, verify its commit and receipt, inspect the diff and review the artifact hashes. Have the test reviewer accept or reject that exact delivery. Finish by showing the audit and immutable decision.

Use the existing FreshCart artifacts for a read-only historical walkthrough. Use a disposable case for live approvals and patches.

## Ingestion boundary

OpenAPI JSON/YAML, Postman, Markdown, HTML and text-bearing PDF are supported documentation inputs. Public HTTPS retrieval is bounded and checks resolved IPs and redirects. DOCX is available for exports. Scanned PDF requires text extraction outside the application, and ambiguous prose can require human interpretation. Repository intake supports ZIP, GitHub public snapshots and local folders. Private repository integration and live provider calls are outside the offline acceptance run.

## Frozen evidence and known limitations

| Benchmark | Replay result |
| --- | --- |
| Phase 6.1 | 57/57 requirement coverage, 41/48 exact classifications, zero false coverage. Scorecard SHA-256 `bf1b96b0dd4c35bd7b8c199944798bd3f85026cff2c851a58e24268f51dfd7a5`. Original Northstar 9/13 remains unverified. |
| Phase 8.1 | 14 cases and 14/14 provenance at each cap. Exact source anchors were 12/14 at 80 records and 13/14 at 2,000. Only the 80-record replay flagged the budget fixture as truncated. Case results matched Workstream C. Golden SHA-256 `e35df97901eac105e9f06b97c1cb799646b349011bd1a9a3bf9ebfbf3f0c0d4e`. |
| Phase 8.2 | 44 cases, 44/44 provenance, endpoint/header/payload exact matches 43/44, 39/44 and 39/44. Zero false-covered endpoints, headers or payloads, zero cross-request associations and zero ambiguous/unsupported promotions. Endpoint and header positive controls each 15/15. There are zero payload-covered positive controls in this benchmark. Golden SHA-256 `98b4c2242a11ad9be085fb9f11cc71c327eb3151c2826048fc472e36fedc5392`. |

Phase 8.2 recovered 42/44 expected call sites. Raw differences include one wrong host, path and receiver observation, one extra helper edge, two missing header anchors, and eight missing payload anchors. These remain distinct from the matcher negative-control results.

An offline validation dependency profile explicitly limits supported framework and test-runner versions. An unsupported profile produces an error. Windows Docker Desktop host mounts can time out independently of PHP execution. A replay using alternate fixture transport isolates the underlying checks from the native Windows mount failures. Review investigation dispositions in the saved Plan Review view. The Implementation Plan Word export focuses on implementation steps. Word tests inspect document content and downloads. Word page rendering remains unverified.

## Regression investigation

The same 14 named tests failed in the saved Phase 8.1 grouped run, Workstream B merge run and both Workstream C checkpoints. The wider failure sets varied.

| Saved backend run | Summary |
| --- | --- |
| Phase 8.1 grouped import | 335 passed, 17 failed, 1 warning |
| Workstream B after branch merge fix | 348 passed, 15 failed, 1 warning |
| Workstream C audit checkpoint | 364 passed, 18 failed, 1 warning |
| Workstream C blocker corrections | 372 passed, 14 failed, 1 warning |
| Workstream D first rerun with updated initial fixtures | 378 passed, 8 failed, 1 warning |
| Workstream D native Windows full rerun | 379 passed, 8 failed, 1 warning. The elapsed time includes a host interruption. |
| Workstream D full rerun with isolated fixture transport | 387 passed, 1 warning, 537.12 seconds |
| Workstream D focused Docker fixture transport retry | 10 passed, 1 warning, 257.50 seconds |
| Focused planner handoff, self-review, contract and final-commit verification | 52 passed, 1 warning, 9.90 seconds |

The native full run collected an earlier version of the stale-approval test while the fixture was being corrected. It failed with `KeyError: 'matrix_json'` because the test queried a historical JSON route that the API does not serve. The corrected test captures the current v2 GapMatrix before invalidation and verifies its saved refund dispositions. That exact test passed a separate native retry (1 passed, 86.80 seconds).

| Other native full-run failures | Observed failure |
| --- | --- |
| `test_phase3_3_docker_quality.py::test_phase3_3_fixtures_11_through_18_with_real_docker_parser` | AST container timed out after 45 seconds. |
| `test_php_repo_analysis.py::test_docker_php_ast_parser_covers_all_10_synthetic_repos_and_blocks_execution` | AST container timed out after 45 seconds. |
| `test_php_repo_analysis.py::test_configured_outbound_url_survives_validation_guards` | AST container timed out after 60 seconds. |
| `test_phase5_3_sandbox.py::test_validation_receipts_and_bounded_repairs` | A validation receipt had status `error` where the fixture expected an intentional validation failure. |
| `test_phase5_4_delivery.py::test_delivery_review_and_retention[accepted]` | The receipt reported lint `error/timeout` after scope and security passed. |
| `test_phase5_4_delivery.py::test_failed_closeout_releases_slot_and_failed_cleanup_yields` | The receipt reported lint `error/timeout` before the intended failing check. |
| `test_repository_folder.py::test_northstar_folder_and_zip_analysis_equivalence` | The worker reported zero successes before the comparison, with no exception in the full-run output. A separate native retry passed in 34.48 seconds. |

The alternate full run exercised the same PHP images with test-only fixture transport. It supplied parser input through container-local temporary storage and mounted sandbox test inputs from a read-only Docker volume. The sandbox ran with its existing user, network, memory, process and other limits. All seven native failures in the table passed in that run. This isolates the Windows mount path as a source of instability and leaves the native full-run result visible.

The original Payments failure occurred after the worker generated the GapMatrix. The row for `POST /payments request` used `RULE-REQ-MAPPED-ONLY`. The analyzer found `amount` and `currency` at the outbound call, with no request-local validation. The current integration assertion expects partial coverage, with the underlying field and evidence assertions retained.

The 13 other original failures occurred before the test reached approval or execution. The plan generation job had zero successes after the documentation and repository jobs succeeded. The stored job error was `Pinned evidence requires human investigation before implementation.` The fixture registered an inbound route and returned an HTTP 201 from its own controller. It contained no outbound provider order call. The fixture now models a grounded outbound call in that controller. The race fixture also has an eligible outbound refund operation in its second repository version, so it reaches the stale-publication check. Approval tests keep the refund requirement as an investigation when the pinned repository has only the order call.

| Exact test identifier, relative to `backend/tests/integration/` | First failure after changing the fixture, or gate reached |
| --- | --- |
| `test_phase4_1_gap_analysis_integration.py::test_original_payments_demo_through_worker_and_api` | Passed after correcting the payload expectation. |
| `test_phase4_3_plan_lifecycle_integration.py::test_plan_lifecycle_versioning_failures_concurrency_rbac_and_staleness` | Initially stopped in review before the stale-publication event. The revised second repository permits a patchable refund step and reaches the expected stale write denial. |
| `test_phase4_4_plan_approval_integration.py::test_submission_decisions_ledger_immutability_and_version_history` | Reaches decision history, reasons, RBAC and PostgreSQL immutability. |
| `test_phase4_4_plan_approval_integration.py::test_stale_invalidation_after_approval_and_approval_time_concurrency` | The old Word expectation assumed an implementation step for an ungrounded refund. The regression now checks the versioned Gap Analysis and the saved plan investigation disposition. |
| `test_phase5_1_execution.py::test_preflight_denials_and_concurrent_authorization` | Reaches independent, digest-bound authorization and concurrent replay. |
| `test_phase5_1_execution.py::test_initialization_failure_is_cleaned_up_and_can_be_reauthorized` | Reaches simulated initialization failure, cleanup and reauthorization. |
| `test_phase5_1_execution.py::test_lost_commit_acknowledgement_preserves_workspace_and_replays` | Reaches the lost-acknowledgement failure injection and replay. |
| `test_phase5_2_execution_patch.py::test_approved_step_publishes_one_git_commit_without_touching_source` | The original fixture declared Laravel 11 without a supported offline profile. Validation returned `unsupported_dependency_profile`. The test fixture declares the locked supported Laravel range. |
| `test_phase5_3_sandbox.py::test_validation_receipts_and_bounded_repairs` | The original fixture also hit the unsupported offline profile. The revised fixture exercises receipts and bounded repairs with the supported profile. |
| `test_phase5_4_delivery.py::test_delivery_review_and_retention[accepted]` | The progress snapshot was missing the current `can_revalidate` field. |
| `test_phase5_4_delivery.py::test_delivery_review_and_retention[rejected]` | Same stale progress snapshot before the decision path. |
| `test_phase5_4_delivery.py::test_delivery_review_and_retention[closed]` | Same stale progress snapshot before the closeout path. |
| `test_phase5_4_delivery.py::test_failed_closeout_releases_slot_and_failed_cleanup_yields` | Reaches failed closeout and the retention retry path. |
| `test_phase5_5_execution.py::test_independent_step_waits_and_missing_archive_allows_closeout` | The native sandbox intermittently returned `lint: error/timeout` before the intended lint result. |

The new system regression signs in through the authentication API, generates one scoped DemoPay Bearer step, and leaves the compiled plan untouched. It checks that approval creates no execution, then explicitly authorizes the run, applies the change to the exact planned controller method, validates, checks the saved report and original GapMatrix, and records the test reviewer's acceptance. The static comparison reports the Bearer requirement resolved with evidence. The exact-commit behavioral test is recorded as unavailable. A separate Laravel sandbox integration test runs an actual PHPUnit suite using `Http::fake`.

## Security and operational checks

The automated suite covers JWT and workspace roles, restricted PostgreSQL privileges, upload traversal and size limits, DNS pinning and redirect restrictions, secret redaction, job recovery, scoped Git patching, receipt binding, and retention. Review tests cover bounded mock and configured-provider behavior through the same deterministic validation path. The configured-provider tests use a controlled transport. No live AI provider credentials or external payment calls were used.

Bandit reported ten Low-severity, High-confidence results and zero Medium or High findings. Their rule, file, line, message and code matched the Workstream C scan. The findings are B101 at `review_coordinator.py:285,363`, `review_findings.py:80` and `execution_verification.py:87`; B404 at `execution_git.py:9`, `php_validation_sandbox.py:7` and `supporting_test_source.py:7`; and B603 at `execution_git.py:54`, `php_validation_sandbox.py:80` and `supporting_test_source.py:114`. The subprocess paths use argument lists, bounded time or output, and restricted Git or Docker execution.

A fresh source export installed backend dependencies into a new Python 3.12.10 environment and frontend dependencies with `npm ci` on Node 26.14.0. An isolated PostgreSQL database migrated to `a8425db71c29`. Alembic reported `No new upgrade operations detected.` A fresh API returned health 200 with database status `ok`, and the worker started with its five registered handlers. The existing database, storage tree and prior execution workspaces were outside this runtime.

Frontend verification ran 76 tests in 17 files. TypeScript, ESLint and the production build passed. Chromium verified ZIP, public GitHub and the Northstar Laravel folder, as well as dashboard navigation and responsive layout. Three additional Chromium tests verified both legacy Payments investigation stops and the grounded DemoPay Word download with its exact symbol scope. Those three used an alternate AST fixture transport in the isolated browser copy.

Ruff, application Mypy (143 files), parser PHP lint and `git diff --check` passed. The broader `mypy app tests` command reported 104 diagnostics in 14 files on both the pristine starting commit and the candidate. The messages matched with shifted source line numbers normalized.

## Checkpoint boundary

The review began on `feature/phase-2-doc-ingestion` at `c3819ecd532168957e121fba186bdf33a601ee58`. Workstreams A, B and C are already committed. Workstream D consists of acceptance test fixtures, a generated-plan delivery regression, Chromium test updates, and documentation.

| Status | Checkpoint file |
| --- | --- |
| Modified | `README.md` |
| Modified | `backend/tests/integration/test_phase4_1_gap_analysis_integration.py` |
| Modified | `backend/tests/integration/test_phase4_3_plan_lifecycle_integration.py` |
| Modified | `backend/tests/integration/test_phase4_4_plan_approval_integration.py` |
| Modified | `backend/tests/integration/test_phase5_4_delivery.py` |
| Modified | `frontend/e2e/payments.spec.ts` |
| New | `docs/phase-8.2-system-acceptance.md` |

There are zero deletions and renames. The index is empty. The pre-existing working-tree entry for `httpx_provider.py`, six recordings, storage, and the earlier integration report remain outside the checkpoint. Frozen inputs, accepted deliveries and the existing worktrees were outside the test environment.

Proposed commit message

```text
test: complete Phase 8.2 system acceptance
```

**NOT READY FOR PROJECT CLOSURE.** The synthetic lifecycle and frozen evidence gates passed. The native Windows full run did not pass, and the Workstream D checkpoint is awaiting review. Verify the full suite on the supported release environment before closing the project.
