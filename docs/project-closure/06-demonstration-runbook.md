# Demonstration runbook

Allow 18 minutes. Use the synthetic Payments case to explain evidence and uncertainty, then use a disposable DemoPay case to explain approval through acceptance. Keep a pre-analyzed Payments case and a disposable DemoPay case at Plan Review ready for the session. The live steps can then focus on review decisions and execution. [Workflow](03-complete-workflow.md) · [Verified browser and backend results](07-verification-and-benchmarks.md)

## Prepare the session

1. Follow [Installation and operations](05-installation-and-operations.md) using a disposable PostgreSQL instance and storage directory. Start the API, worker and Vite, select the demo workspace, and confirm API and database health. Use the mock planner.
2. Prepare two authenticated sessions with workspace access. Use a developer for intake and execution and a different reviewer for approval and delivery. The development seed can provide role accounts. Use locally managed credentials and keep tokens, passwords and unrelated case data off screen.
3. Put the [Payments OpenAPI fixture](../../backend/tests/fixtures/payments/payments-api.yaml) and [Payments PHP ZIP](../../backend/tests/fixtures/payments/sample-php-app.zip) in a local demo folder. Show the public GitHub and folder controls as alternate inputs. For a known Laravel folder demonstration, use a disposable copy of the Northstar kit verified for browser testing, if available.
4. Rehearse the grounded DemoPay scenario using the [browser fixture](../../frontend/e2e/payments.spec.ts) for Plan Review and the [acceptance regression](../../backend/tests/integration/test_phase5_4_delivery.py) for execution. The browser fixture has a single grounded `DemoPayClient::send` method. The full acceptance regression uses `App\Http\Controllers\OrderController::store`. Keep each example paired with its own plan and patch.
5. To reproduce the full acceptance case, run the command below from `backend/` with disposable test DSNs and the PHP images available. The test creates its own cases and logs in through the API. Prepare a separate disposable UI case for a live walkthrough, since the test fixtures clean up test records. The [approval fixture](../../backend/tests/integration/test_phase4_4_plan_approval_integration.py) contains the source ZIP builder, OpenAPI document and scoped generation request. Its `_bootstrap_plan` selects the `POST /v1/orders auth` requirement and passes the current GapMatrix fingerprint. Use the corresponding structured patch from the acceptance test, with the before-file SHA-256 calculated from the exact approved snapshot bytes. The patch adds a configured Bearer token reference to the synthetic outbound call. The fixture targets a synthetic `.test` host.

```sh
python -m pytest -v tests/integration/test_phase5_4_delivery.py::test_generated_scope_from_login_through_accepted_delivery
```

For a live UI rehearsal, materialize the exact DemoPay inputs from the tracked fixture. From `backend/` with the backend environment active, run:

```sh
python -c "from pathlib import Path; from tempfile import mkdtemp; from tests.integration.test_phase4_4_plan_approval_integration import _OPENAPI_V1, _sample_php_zip; d = Path(mkdtemp(prefix='iap-demopay-')); (d / 'demopay.yaml').write_bytes(_OPENAPI_V1); (d / 'demopay.zip').write_bytes(_sample_php_zip()); print(d)"
```

Upload those two files as the developer and run documentation, repository and gap analysis. For the same one-operation scope as the acceptance test, read `GET /api/v1/integrations/{case_id}/gaps`. In `matrix_json.items`, use the requirement ID whose fact key is `POST /v1/orders auth`. Send that ID as the sole element of `implementation_targets` and send `matrix_json.input_fingerprint` as `expected_gap_input_fingerprint` when posting to `/api/v1/integrations/{case_id}/plans`. Use the logged-in developer's workspace and a unique `Idempotency-Key`. Once the worker saves the version, continue from Plan Review. For the patch file, use the `patches` object from the acceptance regression with a `modify` operation for the approved controller, its computed before-file hash and the single search/replace hunk.

## Screen sequence

| Time | Screen and action | Expected result and talking point |
| --- | --- | --- |
| 0–2 min | Workspace Overview and New Integration | Select the workspace in navigation and check API health there. Open New Integration and use the input checklist to prepare the API documentation and PHP repository. Explain that the platform maintains the evidence and gives humans control of the decisions. |
| 2–4 min | Documentation and PHP Repo | Browse or drop the Payments OpenAPI file and ZIP. Confirm their names before uploading. Run documentation and PHP AST analysis. Use arrow keys on the workflow tabs to move between sections. Show the source types, ServiceSpec and repository manifest. |
| 4–7 min | Gap Analysis | Select `POST /payments` in Documented operation and open Outbound call evidence. Point out the consuming PHP method, dynamic target, amount and currency, and the static-only boundary. Expand Why did we identify this to show the source references and missing Idempotency-Key. Clear the filter and compare with the two GET requirements. On Plan Review, show the investigation blocker. |
| 7–10 min | Grounded DemoPay Plan Review | Open the prepared plan. Show the operation, file, symbol, acceptance criteria, and evidence references. Read the dependency list, even when the single step has no prerequisite. Open AI review history and explain any verified findings or show the successful review without inventing critic findings. |
| 10–12 min | Review and approval | Submit as the developer and approve in the reviewer session. Show the approval ledger and current input binding. Return to the developer session and show that execution begins only after a separate confirmation. |
| 12–15 min | Execution & Delivery | Start the authorized run. Under the approved step, select the scoped structured JSON patch and apply it. Show the commit and validate it. Explain the difference between PHP checks, behavioral checks, and a test suite recorded as unavailable. |
| 15–17 min | Delivery review and Audit | Prepare delivery, review the unified diff, and open the validation summary. Show the final commit association and artifact hashes. Mark the diff reviewed, record acceptance as the reviewer, and inspect the decision and audit trail. |
| 17–18 min | Close with verification and limits | Show the release-candidate results. Word downloads validate file delivery and document content only. Live BasketPay, Word page rendering, historical Northstar 9/13, production deployment, and hosted CI remain unverified. The synthetic DemoPay case had no behavioral suite. |

During execution, keep the approved file and symbol, current Git commit, validation receipt, and acceptance decision visible. Treat static observations as evidence about code. Runtime claims require a corresponding behavioral result. If environment setup fails, walk through the [acceptance regression](../../backend/tests/integration/test_phase5_4_delivery.py) and the saved test evidence and identify the live step as unavailable.

## Existing recordings

The six recordings have WebM container headers and are in the local [demo directory](../../artifacts/demo). The [historical recording notes](../../artifacts/demo/README.md) describe the Phase 4 full workflow recording, including VP9 and its local recording environment. The other recordings are listed by filename. Their content and correspondence to the final checkpoint have not been verified.

| Filename | Format and interpretation |
| --- | --- |
| `page@2c3cc5b37ef48b29287f7663b4f03640.webm` | WebM, local recording |
| `page@72bcea3919519f063a5fed80639c867b.webm` | WebM, local recording |
| `page@c4b6439f373c503e7986c838bb00828f.webm` | WebM, local recording |
| `page@df47af7446d3be396f8f35149ac3e0e0.webm` | WebM, local recording |
| `phase4-full-workflow-demo.webm` | WebM/VP9, historical Phase 4 walkthrough |
| `phase4-refined-workflow-demo.webm` | WebM, local recording with a Phase 4 filename |

Use the current fixtures and verified test results for claims about the final implementation. Use the existing FreshCart delivery only for a read-only historical walkthrough.
