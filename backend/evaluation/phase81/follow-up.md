# Phase 8.1 follow-up evidence

This run compares the committed Pass 1 at `6d6cd83bda9a16b318cc49e9f971d1484ceba0a6`
with parser image `1.2.6` and matcher rules `1.8` against the same frozen
[14-case corpus](v1/README.md).

| Frozen check | Pass 1 | Follow-up |
| --- | ---: | ---: |
| Outbound calls at 80 / 2,000 records | 13/14 / 14/14 | 13/14 / 14/14 |
| Exact single-target expressions at 80 / 2,000 records | 11/12 / 12/12 | 11/12 / 12/12 |
| URL configuration link | 1/1 | 1/1 |
| Correct header attribution | 5/5 | 5/5 |
| Ambiguous origin left unresolved | 1/1 | 1/1 |
| Exact primary call locations at 80 / 2,000 records | 12/13 / 13/13 | 12/13 / 13/13 |
| GapMatrix provenance checks, per replay | 14/14 | 14/14 |
| Case 04 top-level payload keys | 0/2 | 2/2 |
| Case 04 nested item keys | 0/2 | 2/2 |
| Case 05 early checks tied to the request | 0/2 | 2/2 |
| Case 06 unused helper lacks an entry link | 1/1 | 1/1 |
| Case 07 exact invoked-helper edge | 0/1 | 1/1 |
| Case 08 injected client identified as Laravel HTTP | 0/1 | 1/1 |

The 80-record replay still leaves case 13 undetermined. No extra raw outbound calls
appeared at either cap. Case 06 retains its private method as repository evidence
and changes the endpoint status from partial to requires investigation. Case 08
now has a grounded Laravel request without the required header, so that header
changes from requires investigation to missing. The wrong-method, wrong-host,
inbound-only, and wrong-operation header controls keep their earlier results.

An item mapping describes keys returned by the supported literal callback. PHP can
preserve associative input indexes, so these keys do not establish JSON list
encoding, value types, input validation, or minimum values. The guard fixture
establishes a non-empty input and an integer check for the first item. The whole
request schema remains partially implemented.

Helper links cover uniquely resolved public methods on locally constructed
receivers and private calls on the same object. Indirect dispatch, inherited or
virtual calls, container bindings, and runtime callbacks can require manual
investigation. The static scan recognizes standard PHP function names and excludes
known same-file shadows and function imports that resolve elsewhere. It does not
resolve project-wide runtime function replacement. Injected Laravel evidence
covers named, declared Factory properties and promoted constructor properties.

The frozen Phase 6.1 scorecard matched Pass 1 byte for byte. These replays measure
static evidence and matching only.

Parser `1.2.7` records PHP class, function, and constant imports separately. In
the grouped-function regression, the receiver resolves to the repository's own
`Factory` class. The call chain supplies no verified outbound request or header,
and both requirements require investigation. A genuine grouped Laravel class
import still grounds the request and header. This correction leaves the original
14 frozen case results unchanged at both record caps.
