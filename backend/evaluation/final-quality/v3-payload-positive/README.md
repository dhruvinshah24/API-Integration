# Payload-positive supplement

Sixteen source-authored PHP fixtures include nine positive mapping cases and seven negative or unresolved controls. Development and holdout each have eight cases. Inputs and expectations were authored before replay. Independent human review is pending.

From `backend` with that directory on PYTHONPATH, run `python evaluation/final-quality/v3-payload-positive/measure.py` in the Linux release environment. Use a Linux-native TMPDIR readable at the same path by the Docker daemon and runner. Redirect output outside the frozen directory. The parser reads temporary sources without executing them.

Parser field identity includes the call-end line, PHP symbol, effective method and target. Source anchors include the field path and the source line in the fixture. The report quotes the matched lines. An anchor identifies an expression in the fixture but does not establish its runtime value. A field recovered on a different request can score correctly at the parser layer and must still be absent from the selected API operation. Operation attribution measures the verified planning handoff.

Compute precision as TP/(TP+FP) and recall as TP/(TP+FN) separately for call sites, fields, source anchors and operation attribution. None of the cases proves full schema compliance. The guarded positive remains partial. The dynamic key expects investigation, because the required field may be present or absent. Required and optional contract paths, guard anchors and invocation links are exposed separately.

Keep the frozen inputs, oracle, contract, evaluator and manifest unchanged after replay. Store observations and adjudications outside this directory. Keep holdout disagreements visible.
