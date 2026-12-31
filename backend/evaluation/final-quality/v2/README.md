# Final quality v2

This source-authored corpus is independent of the earlier v1 prompt-placement fixture set. Twelve PHP and OpenAPI pairs include six development and six reserved holdout cases. Labels were written from the fixture code and contract before the first run. No independent human authored or reviewed these labels. Two reviewers are still required for an independently adjudicated release result.

Run the evaluator directly from `backend` with the backend on PYTHONPATH.

```sh
PYTHONPATH=. python evaluation/final-quality/v2/measure.py > /tmp/iap-v2.json
```

The PHP fixtures are materialized into an isolated Linux-native temporary directory readable by the restricted parser container. PHP is parsed and never executed as part of the evaluator. The evaluator runs real OpenAPI extraction, the Docker PHP AST parser, CapabilityMap, GapMatrix provenance validation, and mock generation and compilation.

The requirement inventory covers operation-level endpoint, header, authentication, request and response rows. Host-level configuration and other global requirements stay outside the extraction denominator. Labels specify exact dispositions and source anchors when a qualifying or explicitly conflicting call is expected. A negative anchor means the case has no oracle-authorized implementation scope unless another labelled row independently grounds it. Positive coverage recall is true covered findings divided by expected covered findings, with false negatives reported even when the matcher is cautious. No static result claims runtime success.

The corpus supplies positive controls for endpoints, headers and authentication. Payload exercises mapping without a complete guard, so payload positive recall is unavailable. Conflict merging, human deferral, older CapabilityMaps and deliberate provider scope hallucination remain separate regression suites. The adversarial specimen checks placement and deterministic control flow, not live model compliance. Keep the manifest, fixtures, rubric and evaluator unchanged after replay. Report discrepancies without changing labels or tuning against the holdout.
