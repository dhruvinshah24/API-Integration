# Gemini operation review

For operation-aware reviews the shared coordinator selects the g4 protocol. Both the
worker and the bounded replay use this coordinator. Mock, Claude, legacy non-operation
drafts and the independent critic retain their existing contracts.

The original large schema had many optional arrays, nested definitions and bounds.
The endpoint rejected the combined grammar. That does not identify a single failing
keyword. The new planning grammar has one required object per evidence binding, a small
complexity enum and no nullable branches. The native adapter resolves references.
Size, validation, usage and attempt limits still apply. Large plans can still exhaust
the output budget and must then stop.

The deterministic compiler first projects permissible work from pinned evidence,
including any human scope decisions. Each response key selects one binding covering
requirement, operation, disposition, step ID, evidence reference and prerequisites.
Evidence references resolve to the provided documentation, PHP anchors, tests and
prerequisite reasons. PHP paths in the planner prompt have consistent local aliases.
Actual filenames and symbols come from the pinned evidence, never alias text in prose.
Covered requirements stay read-only. This mode does not let
Gemini propose new files or deferrals. It fails closed on unsupported scope.

Gemini supplies reasoning, observable acceptance outcomes, tests and investigation
questions. The mapper retains these in gap notes, contract checks and open questions.
Canonical validation runs before recompilation. Final step order, implementation
guidance, scope and behavior checks remain compiler-owned. Matching step lists are
therefore not independent proof of model accuracy. Human review of prose is essential.

On invalid rows, valid rows remain in memory. Only the remaining rows are requested,
with bounded structured diagnostics alongside the original trusted instructions and
untrusted evidence context. Original responses stay in memory during review. Only
hashes, sanitized diagnostics and normal validated records enter the audit path.
An exhausted review cannot publish a plan or switch to mock.

## Separate manual evaluation

1. Use a synthetic repository suitable for external processing. Pin every source and
   OpenAPI input. Replay mock first and inspect the redacted planning context.
2. Independently verify the exact key's project in AI Studio shows Free tier with
   billing disabled and the selected model available. Otherwise stop. Never enable
   billing to work around a quota error. Keep credentials only in the local environment.
3. From backend use the virtual environment and the evaluation.phase9.run.replay
   entry point with a temporary ROOT containing warehouse, depot.json and pins.json.
   Select build_ai_provider(Settings()) only after checking the Gemini model and
   free project. Pass model, call_limit=4, token_limit=320000 and an empty telemetry
   dictionary. Use identical inputs to mock. Do not substitute a different wire schema.
4. Stop on quota or provider errors. Check for a draft, passed critique and publication
   gate before exporting. A blocked preview is not a validated plan. Compare scope,
   requirement IDs, investigations, dependencies, test intent and questions separately.
   Do not approve or execute.
