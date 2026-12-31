# Phase 6.1 frozen evaluation baseline v1

provisional: non-null frozen labels from approved Step 1 dataset

## GapMatrix

| Metric | Result |
| --- | --- |
| false covered | 2 |
| critical false covered | 1 |
| requirement coverage | 57/57 |
| indeterminate | 4/57 |
| minimum code anchor recall | 28/34 |
| contradiction detection | N/A |
| adjudication exclusions | 9 |

## Mock plans

| Metric | Result |
| --- | --- |
| actionable disposition | 24/30 |
| resolvable php file scope | 9/18 |
| reference path match | 8/23 |
| required dependencies | 0/5 |
| unsupported file references | 0 |
| steps for covered requirements only | 2 |
| non boilerplate validation candidates | 5/30 |

## Per-class results

| Class | Precision | Recall |
| --- | --- | --- |
| already_implemented | 16/18 | 16/18 |
| partially_implemented | 8/11 | 8/9 |
| missing | 12/15 | 12/16 |
| conflicting_implementation | N/A | N/A |
| requires_investigation | 3/4 | 3/5 |
| undetermined | N/A | N/A |

## False-covered findings

- payments — POST /payments request (expected partially_implemented, rule RULE-REQ-FIELDS-MATCH).
- held_out — POST /parcels X-Depot (expected missing, rule RULE-HDR-MATCH).

## Archived execution

| Case | Receipt-bearing commits | Passing receipts | Test checks run |
| --- | ---: | ---: | ---: |
| northstar_blocked | 3 | 3 | 3 |
| northstar_completed | 2 | 2 | 2 |

## Known failure cases

| Case | Kind | Result |
| --- | --- | --- |
| inbound-route | observed | fail |
| method-and-path | observed | pass |
| wrong-client-origin | observed | fail |
| dynamic-base-url | observed | pass |
| header-wrong-operation | observed | pass |
| header-shared-contract | observed | fail |
| status-only | observed | pass |
| injected-wrapper | parser unmeasured | unmeasured |
| uncalled-helper | parser unmeasured | unmeasured |
| missing-scopes | historical | unverified |
| irrelevant-existing-file | controlled mutation | pass |
| omitted-gap | controlled mutation | pass |
| wrong-dependency-order | controlled mutation | pass |
| truncation | controlled production invocation | pass |
| parser-coverage | parser unmeasured | unmeasured |
| lint-only | controlled mutation | pass |
| tests-unavailable | controlled receipt | pass |
| fabricated-file | controlled mutation | pass |
| conflicting-auth | controlled production invocation | pass |

Original Northstar 9/13 remains unverified. Receipt observations are historical.
PHP extraction and independent behavior verification remain unmeasured.

## Replay coverage and repeatability

OpenAPI extraction and GapMatrix matching ran fresh for six cases using frozen, curated CapabilityMaps. All six mock drafts passed structured validation. No baseline case hit context truncation. Forced truncation appears separately among the controlled cases.

Two independent runs per profile produced byte-identical JSON and Markdown. The deterministic-only and mock profiles produced identical GapMatrices. Runtime metadata is excluded from the frozen artifacts.

| Artifact | SHA-256 |
| --- | --- |
| deterministic replay | `a55b6dbe0cb8ffe5044f400b0f3b22bd96f87e430aa5becc6617ac9612e1a564` |
| mock replay | `389c554132496a33f8a86f6dfc6ae38fc271dc3edd5d013c0e3cceaa7b8463d9` |
| scorecard | `a33e4a02fcf4c267cfd9d1b15a18342a83c0e6fd98570f76a55b7b00c1bc2a61` |

The JSON baseline contains the scorecard and pins the two raw replay reports by digest. Nine labels require adjudication. PHP extraction, live execution, real AI, and delivery acceptance remain unmeasured. The historical Northstar scope claim requires the original approved plan and file scopes.
