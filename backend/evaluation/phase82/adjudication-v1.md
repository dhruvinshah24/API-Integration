# Phase 8.2 operation evidence adjudication v1

The frozen oracle, evaluator, manifest, cases and baseline under `v1/` retain
their original bytes. This note records two source-level interpretations.

| Case | Frozen measurement | Source interpretation |
| --- | --- | --- |
| 04 local wrapper | One extra helper edge | `Entry::run` really calls `Wrapper::post`. The wrapper returns a local value and establishes zero outbound transport. |
| 05 Guzzle | One receiver mismatch | `GuzzleHttp\Client::request` consumes HTTP `POST` from its first argument. The frozen receiver join compares PHP method name with the effective verb and misses this call. |

The supplemental integration regression verifies the edge and the absence of
transport for case 04, and checks both method identities, the concrete receiver,
and the actual operation mapping for case 05. On those two observations the
adjudicated count is zero false wrapper transports and zero wrong receiver
attributions. The frozen counters continue to report one extra helper edge and
one receiver mismatch.

The budget control records a source call without an established host or path.
The frozen evaluator counts those unknown values as one host and one path
mismatch each. The matcher classifies the affected requirements as undetermined.

## Evidence interpretation

- A call ID hashes the pinned snapshot, repository-relative PHP path and
  consuming expression's end byte offset. Separate calls on the same line
  have separate IDs. Different ZIP and folder snapshots can have different IDs
  with identical operation evidence.
- An exact, unconditional local caller chain can link an outbound call to a
  route or a statically inferred entry point. The bounded entry heuristic also
  accepts a sole public method of an unconstructed class. It cannot establish
  runtime dispatch. Conditional paths and unresolved caller choices remain
  investigation evidence.
- Header and payload facts come from the consuming call. The operation entry
  exposes parsed field paths and request-local guards separately. Static
  analysis leaves behavioral verification unverified.
- A relative Guzzle request retains a definite base URI only when the live
  branches agree on its value. The supplemental tests exercise both branch
  orders and a shared-base-URI control.
- New analyses preserve an uncertainty marker for cURL constructs where the
  analyzer cannot bind a handle and its options to the consuming request.
  Previously saved maps load without new operation evidence fields.
