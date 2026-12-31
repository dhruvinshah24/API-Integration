# Benchmark adjudication and release gate

Reviewed on 16 December 2026 IST against branch `feature/phase-2-doc-ingestion` and HEAD `409979c0e102b1a100c01b25cb6646f23aae5f73`. The original candidate inventory is 25 modified tracked files and 41 new files. The starting index was empty. The preserved [raw v2 report](v2-results.md) remains the comparison baseline.

## V2 adjudication

We replayed the frozen OpenAPI and PHP through parser 1.2.8, matcher 1.9, the deterministic compiler and the offline review coordinator. Call IDs below are displayed as prefixes. PHP lines refer to the relevant fixture's materialized `Case.php`. The judgments are provisional until independently reviewed. They do not replace the frozen labels or rescore the original results.

### A — `orders-body`, endpoint `REQ-EP-418FFF5DC0`

**Classification: incorrect oracle expectation for the endpoint row.** The expected status is partial with `Case.php:4` and `Orders::send`. The observed status is covered under `RULE-EP-EXACT-MATCH`, with the same file, line and symbol. At `contract:paths./orders.post`, OpenAPI declares POST `/orders`. The public `Orders::send` method directly calls the resolved `Illuminate\Support\Facades\Http` receiver with effective method POST and target `https://catalog.example.test/orders`, call `fa9eac7d4adc`. The call is directly in the public method with no helper or conditional dispatch. The fixture proves no application caller or real provider behavior.

The call supplies `item.sku` at line 4 and omits required `item.quantity`. The extraction model has independent endpoint, request and response requirements. For an endpoint row, the static operation exists. For the payload row `REQ-REQ-307330F721`, evidence legitimately remains partial. The plan omits an endpoint creation or transport change and adds a scoped payload step requiring quantity and its integer/minimum constraint. It also scopes HTTP 201 and 422 checks separately. The critique passed in two calls and identified generic raw verification wording that the deterministic compiler had replaced. No implementation defect was demonstrated by this endpoint disagreement.

### B — `split-requests`, header scope `REQ-PARAM-7DE8C1AA66`

**Classification: evaluator defect.** The oracle correctly labels the POST header missing. Its symbol and line are null, which is valid for positive evidence of header transmission. The evaluator applies the same null expectation to permissible implementation scope. It therefore flags a real, eligible edit location.

The pointer `contract:paths./orders.post.parameters[0]` requires `X-Store-ID`. Both calls use `Illuminate\Support\Facades\Http` directly in `OrderClient::run`. GET `https://catalog.example.test/orders` at line 5, call `197a72621e96`, includes the header. POST to the same host and path at line 6, call `7b662151e193`, omits it. No helper chain is needed and the neighboring GET is excluded by effective method. The observed gap `RULE-HDR-MISSING` cites the actual POST at `Case.php:6`. The reviewed plan binds STEP-01 specifically to `Case.php`, `OrderClient::run` and `CAP-HTTP-0-laravel_http-POST`; its check asserts the header on POST. The critic initially blocked a mock draft that attached an unresolved question to this patchable requirement. Refinement removed that contradiction while retaining the separate investigations. The review passed in four calls. The missing header is never counted as existing functionality.

### C — `incorrect-method`, auth scope `REQ-EPAUTH-88759F9D94`

**Classification: evaluator defect for edit scope, oracle interpretation disagreement for classification.** The frozen label is missing with no POST evidence anchor. The matcher emits partial under `RULE-EPAUTH-WRONG-METHOD`, explicitly saying the documented POST request is absent. The sole PHP call `b0e0d5d8152c` is directly reachable within public `Refund::send` at `Case.php:4`. Its resolved receiver is `Illuminate\Support\Facades\Http`, its effective method is PUT, and its target is `https://catalog.example.test/refunds`. The existing Bearer token is configured on the PUT, while `contract:paths./refunds.post` requires Bearer on POST. There is no helper or competing qualifying call.

The plan binds the existing call via `CAP-HTTP-0-laravel_http-PUT`. It corrects the HTTP method under endpoint requirement `REQ-EP-F7E2FF079F` and preserves authentication in that same step. The compiler records the transport prerequisite and verifies acceptance criteria requiring POST at the same path, no PUT there, and retention of the configured token. The initial critic blocked a mock question conflicting with the grounded transport work. A refinement preserved the prerequisite and cleared the blocker. The review passed in four calls with no remaining findings. PUT authentication is reusable evidence for the repair, separate from satisfaction of POST authentication.

The other exact-case difference, `unparsed-client`, is **unsupported or ambiguous**. `REQ-EP-87FBBA570F` is investigation rather than the frozen missing label. `ReturnsClient::load` calls an object’s `dispatch` without a resolved HTTP method or supported receiver. The review stopped after its critique with human investigation required and no compiled implementation scope.

The v2 numbers remain 23/23 requirements extracted, 20/23 exact dispositions, 10/10 positive coverage, 15/15 file/symbol/line attribution, 1/7 raw endpoint false-covered and 2/5 scope mismatches. Future evaluation should have separate fields for operation presence, requirement behavior, existing evidence and permissible edit scope, with independent reviewer sign-off before a new oracle version is scored.

## Frozen payload-positive supplement

The [v3 method and corpus](v3-payload-positive/README.md) cover sixteen new PHP fixtures divided equally between development and holdout. The invalid initial JSON serialization was corrected by escaping PHP namespace separators before any case could run. No PHP source meaning, expectation, or case allocation changed. The previously frozen corpora were untouched.

| Metric | Numerator and denominator |
| --- | --- |
| Operation identity | 16/16 |
| Exact consuming call tuple precision and recall | 18/18 each |
| Parser field-attribution precision | 15/15 |
| Parser field-attribution recall | 15/16 |
| Source-anchor precision and recall | 17/18 each |
| Verified operation field-attribution precision | 11/11 |
| Verified operation field-attribution recall | 11/12 |
| Complete positive mapping cases | 8/9 |
| False payload attribution in negative cases | 0/7 |
| False full-schema promotions | 0/16 |
| Exact disposition agreement | 11/16, development 4/8 and holdout 7/8 |

Two v3 runs produced byte-identical output. The [raw replay](v3-payload-positive-results.json) records counts, call identities, and source expressions at the observed anchors. The v2 replay also reproduced its previous JSON structurally.

The nested, Guzzle JSON, helper, isolated simultaneous requests, copied assignment, optional field and guarded-input fixtures all recovered their expected shapes on the correct request. The helper’s invocation is anchored at line 5 and its outbound consumption at line 8. The incomplete validation fixture retained a nonempty `sku` check and partial status. The dynamic-key case correctly remained investigation, with zero positive field attribution.

The request-object fixture missed `sku`. It builds a literal array in a local assignment containing a framework method call. The bounded PHP transfer rule discards local assignment evidence when an expression has unknown effects, including `Request::input()`. The exact outbound call is still identified. This is a documented conservative parser limitation in the new development corpus. Generalized purity for method calls is unsupported and was kept outside this adjudication.

Four cases labelled missing stayed in investigation despite an empty observed payload on the eligible request. The flow schema does not distinguish a proven empty body from an unobserved shape. All four avoided attributing any field, including when the same field occurred on a different request. The `copied-value` fixture had one additional source anchor at the assignment that copied the original value, accounting for the source precision discrepancy. No holdout labels or application rules were modified.

## Verification and release status

- Checked saved complete Linux, frontend and Chromium evidence for the unchanged application code. The runs completed with **397 backend**, **77 frontend**, and **9 Chromium** passes. Ruff, Mypy, PHP lint, TypeScript, ESLint and the production build passed. The original isolated failures and successful full retries remain documented in the [final application report](../../../docs/project-closure/12-final-ai-and-frontend-quality.md).
- Reviewed the saved dashboard, intake, workflow, evidence, plan, approval, execution and delivery screens with the real-browser test evidence. Verified coverage includes desktop, tablet and mobile layouts, keyboard navigation, pending/error states in component tests, and separate plan, execution and delivery decisions. No functional UI defect was found that justified a redesign during adjudication. Full WCAG conformance remains unverified.
- Compared saved Phase 6.1, Phase 8.1 at both record caps, Phase 8.2 and Bandit evidence. The frozen regression outputs match the previous run, including the same ten low-severity Bandit findings. The previous v1 prompt replay remains 13/13 development and 12/12 holdout. Those cases measure framed input behavior and deterministic gates rather than live model attack success. The full Linux output includes the unsupported-deferral and legacy planner regressions.
- No configured provider API key was available in the checked environment. Live model comparison and live prompt-injection testing were not performed. The [human review packet](human-review-v1/README.md) is ready. Independent ratings are pending.

Release acceptance remains open pending independent oracle review and a decision on the scoped request-object limitation and investigation labels. Runtime provider behavior and production deployment remain unverified. No application code, saved deliveries or live databases were changed. The provider file's raw Git hash remains `2e539b9af2b95d69c38caa3bb5778dfcd46dc0fe`.

## Checkpoint additions

The 66 existing candidate paths listed in the [application report](../../../docs/project-closure/12-final-ai-and-frontend-quality.md) are carried forward. This task adds eight files, for a total candidate of **25 modified tracked files and 49 new files**. The existing provider file, recordings, storage and historical report remain excluded.

```text
backend/evaluation/final-quality/v2-adjudication.md
backend/evaluation/final-quality/v3-payload-positive-results.json
backend/evaluation/final-quality/v3-payload-positive/README.md
backend/evaluation/final-quality/v3-payload-positive/cases.json
backend/evaluation/final-quality/v3-payload-positive/contract.json
backend/evaluation/final-quality/v3-payload-positive/manifest.json
backend/evaluation/final-quality/v3-payload-positive/measure.py
backend/evaluation/final-quality/v3-payload-positive/oracle.json
```

Proposed commit message `feat: finalize AI intelligence and product experience`
