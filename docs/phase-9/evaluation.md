# Warehouse benchmark and AI evaluation

[Inputs and scripts](../../backend/evaluation/phase9) · [baseline](baseline.json) · [candidate](candidate.json) · [mock telemetry](telemetry.json)

The benchmark is an internally authored Laravel 12 source slice, not a bootable ERP. It contains 17 PHP files plus composer.json. The eight external operations, callback and business rules span purchasing, suppliers, stock, fulfillment and returns. Inputs were pinned before execution. The original expected.json SHA-256 is d7912786f4595519443a170e6f1c7b82b2af03e0f04df7874a347cce4c6b414f. Only warehouse/ goes into the source ZIP. Only depot.json goes into ingestion. No expected answer enters a prompt. The same team authored both the fixture and answer key. The key has no independent human adjudication.

## Results

| Metric | Original working tree | Phase 9 |
|---|---:|---:|
| Explicit accounting including preserved covered rows | 40/40 in blocked compilation | 41/41 |
| Pinned facts extracted | 40/40 | 40/40 |
| Exact agreement on common labels | 26/40 | 30/40 |
| Matching classifications divided by all emitted findings | 26/40 | 30/41 |
| Incorrect covered divided by covered | 0/0 | 0/3 |
| Missing facts found divided by labelled missing | 0/2 | 2/2 |
| Missing precision | 0/0 | 2/4 |
| Unique GapMatrix file, line and symbol anchors that resolve | 7/7 | 13/13 |
| Selected typed production edges, precision and recall | 7/7 each | 7/7 each |
| Correct implementation scope divided by produced scopes | 0/0 | 2/2 |
| Expected scopes recovered | 0/2 | 2/2 |
| Pinned test recommendation recovered | 0/1 | 1/1 |
| Step prerequisites, expected union observed | 0/0 | 0/0 |
| Export checks | 2/2, gap only | 9/9 |
| Independently accepted steps | 0/0 | 0/0 |

Zero denominators mean unmeasured. No aggregate accuracy score is warranted. Scope scoring matches the fact and short method symbol. The regression separately asserts both fully qualified symbols and file paths. Edges measure static pairs only. A source anchor can resolve even if the interpretation is wrong. The initial plan was blocked and has no published plan or plan exports. The recovered callback was covered qualitatively by the pinned policy, but had no separate classification label. It counts as an unmatched extra in the 41-row denominator. The 30/40 result is 75%, below the proposed 95%.

## Error inventory

* Eight underclaims remain. Order and supplier lookup, shipment submission, inventory listing and supplier creation have request implementations but lack proven production entry paths. This also affects shipment payload, stock warehouse header and the partial supplier payload. The supplier region is absent, but its correct source is unknown.
* The missing cancellation operation is identified. Its path parameter and response were marked missing separately where the oracle asks for investigation. Neither generated a patch step.
* Returns dispatch is resolved by configuration. Replay safety, signed webhook authentication, inventory locking and effects of partial success require further review. No runtime claim follows from the presence of a save, queue call or transaction.
* No prerequisite accuracy or first-draft human acceptance can be estimated from these two independent edits. Holdout controls use the unchanged earlier suites. This benchmark became a development case as soon as corrections began.

## Reproduction

From backend with the project virtual environment and parser 1.3.2 available, run the following with an unused output path.

```powershell
$env:PYTHONPATH=(Get-Location).Path
$out=Join-Path $env:TEMP ([guid]::NewGuid().ToString())
.\.venv\Scripts\python.exe -B -m evaluation.phase9.run $out
.\.venv\Scripts\python.exe -B -m evaluation.phase9.score $out
```

The runner checks the file inventory and pins. The scorer writes fresh exports exclusively. A blocked compilation is not a publishable plan. The old baseline records the pre-edit working tree, which cannot be reproduced from Git HEAD alone. Existing controls are summarized in [regressions](tests.md).
