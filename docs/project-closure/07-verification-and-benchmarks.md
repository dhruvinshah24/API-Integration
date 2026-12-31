# Verification and benchmarks

The final release-candidate run tested the contents committed at `ea021021ea29906dc32796e858ee6579e50cacf1`. Before the commit, the test runner verified the seven Workstream D files against their recorded hashes in a fresh isolated Git checkout. The [committed system acceptance report](../phase-8.2-system-acceptance.md) records the earlier investigation and native Windows results. Its closing hold predates the final Linux verification.

## Final test results

| Check | Recorded outcome |
| --- | --- |
| Backend, `python -m pytest -v` from `backend/` | 387 collected and passed, zero failures, errors or skips, one FastAPI OpenTelemetry deprecation warning, exit 0, 176.47 seconds |
| Frontend | 76 tests in 17 files passed. TypeScript, ESLint and Vite production build passed. |
| Chromium | Six scenarios passed in 1.1 minutes, exit 0 |
| Fresh environment smoke check | Alembic reached `a8425db71c29` and reported no new upgrade operations. API health was HTTP 200 with database status `ok`. The worker started with five registered handlers. |
| Static checks | Ruff, application Mypy across 143 files, PHP lint and Git whitespace checks passed. Broader Mypy retained 104 diagnostics in 14 files, matching the pristine checkpoint. |
| Bandit | Ten existing Low-severity, High-confidence results, zero Medium or High results. Rule, path, line, message and code matched the baseline. Bandit exited 1 for those findings. |

The backend ran on Debian 12 with Python 3.12.16, PostgreSQL 16.16, Docker CLI and Engine 29.10.1, and PHP 8.3.37. It used parser image 1.2.8 and scoped sandbox image 1.1.3. Default validation also uses sandbox 1.1.1. The test runner used an isolated checkout, a fresh disposable PostgreSQL schema with distinct roles, a numeric database address, and Linux-native filesystem paths visible to Docker. Its UID matched the PHP container UID so the containers could read private test fixtures using the normal read-only mounts. The PHP restrictions were retained. The Linux run verified a release candidate. Production deployment and hosted CI remain unverified.

## Chromium evidence

The verified rerun used the existing Playwright specs against a disposable Linux API and worker and a Windows Vite/Chromium client. A temporary launch configuration pointed the client at the isolated API and adjusted its container bind address. The standard PHP parser processed the repository inputs.

| Recorded scenario | Verified behavior |
| --- | --- |
| `Payments analysis and investigation blocker using zip` | ZIP analysis, Gap Analysis Word download, and planning blocked by insufficient evidence |
| `Payments analysis and investigation blocker using github` | Public GitHub ingestion, Gap Analysis Word download, and the investigation blocker |
| `downloads a saved grounded plan and opens its approval review` | Grounded DemoPay plan, Implementation Plan Word download, verified symbol scope and review controls |
| `Analyses a PHP repository supplied by zip` | ZIP produces parsed outbound PHP evidence |
| `Analyses a PHP repository supplied by github` | Public GitHub repository produces analysis and snapshot provenance |
| `Analyses a PHP repository supplied by folder` | Northstar Laravel folder ingestion, framework and outbound HTTP evidence |

[Payments and DemoPay spec](../../frontend/e2e/payments.spec.ts) · [Repository input spec](../../frontend/e2e/repository-input.spec.ts). Word download and content checks leave page rendering unverified. The separate [DemoPay integration regression](../../backend/tests/integration/test_phase5_4_delivery.py) verifies separate users, plan approval, execution authorization, exact patch scope, validation, delivery acceptance and commit binding. It reports behavioral verification as unavailable and preserves the original GapMatrix.

## Frozen benchmarks

| Benchmark | Final replay | Evidence boundary |
| --- | --- | --- |
| Phase 6.1 | 57/57 requirement coverage, 41/48 exact classification agreement and zero false-covered findings | Curated evidence and offline replay assess downstream behavior. Original Northstar 9/13 remains unverified. [Frozen dataset and report](../../backend/evaluation/v1/README.md) · [Baseline](../../backend/evaluation/v1/baseline.md) |
| Phase 8.1 | All 14 cases reproduced at both 80 and 2,000 records. All frozen input hashes verified. Provenance was 14/14 at both caps. | The 80-record budget fixture was truncated as expected. [Corpus and replay](../../backend/evaluation/phase81/v1/README.md) |
| Phase 8.2 | All 44 operation-level fixtures reproduced, with 44/44 provenance, zero false-covered endpoints, headers or payloads, and zero cross-request contamination | Exact endpoint/header/payload disposition agreement was 43/44, 39/44 and 39/44. The parser recovered 42/44 expected call sites. This is bounded static evidence at a fixed corpus. [Oracle and replay](../../backend/evaluation/phase82/v1/README.md) |
| Planner handoff v1 and v2 | Scope follows the consuming call and evidence. Legacy Payments GETs remain investigations, generic provider deferrals cannot replace grounded implementation, and authenticated deferral and separate operation IDs retain their decision and digest bindings. | These are individual controls, with no combined planner score. [v1 handoff](../../backend/evaluation/phase82/planner-handoff-v1.md) · [v2 supplement](../../backend/evaluation/phase82/planner-handoff-v2-supplement.md) · [Integration regressions](../../backend/tests/integration/test_phase82_planner_handoff.py) |

## Earlier failures and final run

The earlier Windows full backend run had 379 passes and eight failures. The alternate fixture-transport run had 387 passes. Earlier test fixtures expected request validation from field mapping or assumed an outbound call could be grounded in an inbound-only route. The Workstream D checkpoint corrected those fixtures and expectations. Windows mount timeouts remained an environment-specific issue.

The initial Linux run recorded 293 passes, 13 failures and 81 errors. The runner had been launched from a source archive without Git metadata, with a different fixture UID, database DNS affected by test mocks, and global settings that overrode configuration assertions. The corrected environment passed a focused retry of 96 tests and then all 387 tests in a fresh full run. The preceding results retain their historical context. [System acceptance investigation](../phase-8.2-system-acceptance.md)

## Reproduce the checks

Follow [Installation and operations](05-installation-and-operations.md). Run the full suite in an isolated Linux checkout with both PHP sandbox images. Supply isolated database URLs and a Linux-native temporary directory the parser and sandbox can read as intended. Preserve the checked-in test configuration and production sandbox controls. The release runner used a real Git checkout because benchmark tests read HEAD. It supplied the test database by numeric address to avoid interference from test DNS mocks. Keep global `APP_ENV` and signing-key overrides out of the test shell so configuration-default tests can exercise the template.

From `backend/`, choose new output paths for each replay:

```sh
python -m pytest -v
python -B -m evaluation.score --output /tmp/iap-score-new
python -m evaluation.phase81.v1.measure --output /tmp/iap-phase81-80-new.json
python -m evaluation.phase81.v1.measure --record-cap 2000 --output /tmp/iap-phase81-2000-new.json
python -m evaluation.phase82.v1.measure --output /tmp/iap-phase82-new.json
python -m pytest -v tests/integration/test_phase82_planner_handoff.py
```

The frozen inputs and replay tools live in the repository. The final run's raw output and container command were captured under the temporary run directory `iap82-rc-20261216-104337`, including `backend-final.log`, `backend-final-command.txt`, `run-backend-final.sh`, `browser.log`, `frontend.log` and `quality.log`. Those files are historical local evidence and are outside the durable repository package.
