# Phase 8.2 operation evidence benchmark v1

The corpus tests a synthetic outbound `POST https://orders.example.test/v2/orders`.
Gold labels were derived from the PHP source and OpenAPI contract before running
the parser. The receiver, request, source line, header keys, payload paths,
guards and helper edges are labeled separately. A physical request inside a
private method can be recorded as a raw call site without giving the application
definite endpoint coverage. The marker comments identify source locations.

The new corpus is independent of Phase 6.1 and Phase 8.1. `manifest.json` pins the
input, expected-result, contract and evaluator hashes, the starting Git commit,
and the reference parser image. `gold.json` is the per-fixture inventory and the
complete expected results. Unsupported or ambiguous paths and the budget control
have explicit labels. No provider calls or behavioral tests are performed.

## Replay

From `backend`, with the backend environment active and the pinned Docker parser
image available locally, run:

```sh
python -m evaluation.phase82.v1.measure --output phase82-replay.json
```

The evaluator verifies the manifest before invoking the parser. It writes a
new report and refuses to overwrite an existing one. The reference run uses
2,000 records per file. `--image` records an explicit comparison image in the
output; it leaves the frozen corpus unchanged.

## Scoring

- Raw call sites are paired by exact ending line within each fixture. Missing
  sites and extra claims are counted separately. A reported capability's source
  file and exact enclosing symbol must also agree to pass the location check.
- Receiver, method, host, path and candidate origins are compared independently.
  Declared local class edges are scored separately, so an unused helper
  cannot be counted as reached merely because an outbound call exists inside it.
- Header names, payload paths, and guards are set-compared on each consuming call.
  Guard comparisons include the source line. An extra or missing field is counted
  even when the operation's disposition happens to match.
- Endpoint, header and payload dispositions are individually scored. A false
  coverage finding means the matcher said `already_implemented` where gold
  did not. A missed coverage finding is the reverse.
- Positive or partial classifications that cite an outbound call without the
  oracle's exact operation and verified entry path are reported separately.
  Coverage references that claim a header absent from the cited request are
  also counted. Ambiguous promotions and budget limits have separate counters.
- The run validates each GapMatrix against its source manifest. This structural
  provenance check can pass even when a claim is semantically wrong.

The prior Phase 8.1 full suite recorded 335 passes and 17 failures, comprising
15 recurring integration failures and two Docker bind-mount timeouts. The
container-local Docker retry recorded five passes and one deselected test.
The focused Unit and Phase 8.1 run recorded 279 passes. On its frozen Phase 6.1
benchmark, the starting checkpoint had 57/57 coverage, 41/48 exact agreement,
and zero false-covered findings.

## Starting checkpoint results

The reference replay in `baseline.json` ran at `19b3ddf` with parser `1.2.7`
and matcher `gap-rules-1.8`.

| Metric | Result |
| --- | ---: |
| Grounded call sites recovered | 42/44 |
| Unlabeled outbound claims | 3 |
| Exact endpoint, header, and payload dispositions | 36/44, 32/44, 32/44 |
| False-covered endpoint, header, and payload findings | 3, 3, 0 |
| Missed endpoint and header coverage | 1/15 each |
| Ambiguous or unsupported cases promoted to definite endpoint coverage | 3/14 |
| Positive or partial references to nonqualifying calls | 15 across 6/44 cases |
| Request-specific header, payload, and guard facts recovered | 37/40, 98/109, 3/3 |
| Extra header, payload, and guard facts on paired or unpaired calls | 0, 0, 0 |
| Expected helper edges recovered | 9/9 |
| Exact primary source locations | 42/44 |
| GapMatrix provenance checks | 44/44 |
| Budget controls flagged | 1/1 |

The three false-covered fixtures are `12-public-no-verified-caller`,
`17-two-local-helpers`, and `22-operation-in-one-branch`. The three unlabeled
outbound claims are `06-unknown-receiver`, `16-two-possible-receivers`, and
`18-conditional-client`. The two dynamic-method sites were missed. Case 05
missed definite endpoint and header coverage despite genuine Guzzle transport.
No call with a conflicting host, method, or direction received definite coverage
in the identity group. The isolation group recorded zero nonqualifying outbound
references. Case 33, where the correct payload is on a PUT, still returned a
partial payload disposition for POST despite having no usable mapped fields.

Two measurements need adjudication before treating them as release gates:

- Case 04's extra edge is an actual local call to `Wrapper::post`. The oracle
  records no outbound transport correctly, but omitted that structural edge.
- Case 05's receiver mismatch is an evaluator join limitation. The AST records
  the receiver `GuzzleHttp\Client` at the exact call site with PHP method
  `request` and HTTP method `POST`. The evaluator compares the PHP method
  name with the transport verb when it attaches receiver evidence.

The one mismatch reported in each of the host and path counters comes from
case 44. The analyzer conservatively withholds the target when its callable
budget runs out, and all three dispositions correctly stay undetermined.
These observations leave the frozen labels, evaluator, and baseline intact.
