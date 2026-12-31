# Phase 8.2 planner handoff v1

The planner tests replay committed Phase 8.2 v1 inputs through the production
PHP parser, CapabilityMap adapter, GapMatrix matcher and plan compiler. The
planner expectations below are separate from the frozen classification labels.

| Controls | Expected planner behavior |
| --- | --- |
| 01, 05, 23, 36 | Preserve the covered endpoint and header. Keep documented payload and validation work tied to the consuming request. Runtime verification remains outstanding. |
| 10, 31 | Scope the missing order header to the orders call, even when the same file or PHP method contains a returns call. |
| 06, 12, 14, 17, 20, 22 | Require investigation for unresolved receiver, entry, helper dispatch, host or branch. |
| 32, 38 | Separate calls in the same method. Competing call sites require investigation unless the requirement uniquely identifies the change. |
| 33 | Keep POST payload investigation separate from the mapped POST and the unrelated PUT body. |
| 35 | Evidence from a guard on another request cannot prove validation. |
| Human decision | An authenticated deferral is explicit and creates no patchable scope. Technical uncertainty remains an investigation. |

Tests also check deterministic plan output, preserved source anchors, diagnostic
critique findings and digest sensitivity to evidence changes. Existing DAG and
approval behavior retain their own regression tests.
