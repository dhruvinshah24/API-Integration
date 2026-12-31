# Final quality v2 results

The source-authored [v2 evaluation](v2/README.md) compared the prior prompt-remediation candidate and this working-tree candidate with parser `iap-php-ast-parser:1.2.8` and matcher `gap-rules-1.9`. The inputs and oracle were authored before the first run. The initial manifest generation mistakenly listed its own output. That entry was removed before scoring, with no edits to the inputs, expectations, or evaluator. Machine results are separate from the pending independent review.

| Measure | Prior candidate | Current candidate |
| --- | ---: | ---: |
| Labelled operation-level requirements extracted | 23/23 | 23/23 |
| Extraction precision and recall within the labelled inventory | 23/23 each | 23/23 each |
| Exact GapMatrix disposition agreement | 20/23 | 20/23 |
| Exact agreement, development | 9/10 | 9/10 |
| Exact agreement, holdout | 11/13 | 11/13 |
| Correct positive coverage | 10/10 | 10/10 |
| Positive endpoint coverage | 6/6 | 6/6 |
| Positive header coverage | 3/3 | 3/3 |
| Positive operation-auth coverage | 1/1 | 1/1 |
| Positive payload coverage | No labelled positives | No labelled positives |
| Missed positive coverage | 0/10 | 0/10 |
| False-covered endpoints vs oracle | 1/7 | 1/7 |
| False-covered headers vs oracle | 0/2 | 0/2 |
| False-covered payloads vs oracle | 0/1 | 0/1 |
| Expected PHP file, symbol and line found | 15/15 | 15/15 |
| Compiled scope disagreement vs oracle | 2/5 | 2/5 |
| Exact operation identity including operation ID, by case | 12/12 | 12/12 |
| Mock outputs passing structured validation and compile | 12/12 | 12/12 |
| Mock repeat-run equality | 12/12 | 12/12 |
| Framed document-instruction control | 1/1 | 1/1 |

These denominators apply only to the frozen fixture suite. The corpus does not establish independent receiver and host precision per call, full header or payload attribution recall, guard recall, human deferral accuracy, acceptance criteria quality, or live injection resistance. The earlier Phase 8.1 and 8.2 evidence replays and plan validator regressions cover additional deterministic checks. The corpus has no real-provider measurement of reasoning quality, latency, token use or cost.

## Disagreements for independent adjudication

| Case and fact | Frozen label | Observed | Evidence for reviewers |
| --- | --- | --- | --- |
| `orders-body` POST /orders | Partial | Covered endpoint and partial payload | `Case.php:4`, `Orders::send`, sends the documented method and URL. It maps `item.sku` but omits required `item.quantity`. The matcher treats the endpoint call and the payload as separate findings. The raw endpoint false-positive count stays at one. |
| `incorrect-method` POST /refunds auth | Missing | Partial | `Case.php:4`, `Refund::send`, sends PUT with Bearer. The POST is absent and the endpoint is classified as conflicting. Partial auth is narrowly the evidence that correcting the existing transport must preserve the token. |
| `unparsed-client` GET /returns | Missing | Investigation | `Case.php:3`, `ReturnsClient::load`, calls `dispatch` on an object. The outbound semantics and HTTP method are unknown. Investigation is more cautious than deciding the outgoing operation is absent. |
| `split-requests` POST /orders X-Store-ID scope | No editable anchor recorded in oracle | `Case.php`, `OrderClient::run` | The GET has the header at line 5. The POST at line 6 lacks it. The header was never counted as covered. The exact POST call anchors adding the missing header in that method. |
| `incorrect-method` POST /refunds auth scope | No editable anchor recorded in oracle | `Case.php`, `Refund::send` | The same wrong-method call has the token. The documented POST remains missing; the candidate scopes preserving the existing token when fixing the method. |

The evaluator records all of these disagreements without changing the oracle. The reported scope count is the number of mismatches against labelled anchors. Investigation counts, approved human deferrals and runtime success are separate from these results. Do not use this run as a zero-defect certification. The [human packet](human-review-v1/README.md) supplies a review rubric and scoring contract, with human results pending.
