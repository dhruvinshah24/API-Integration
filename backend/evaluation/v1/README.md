# Phase 6.1 golden dataset v1

Review the manifest and six gold files before running or scoring the agent. The labels are proposals based on contract and repository evidence. Every row whose expected status is null needs adjudication. The other rows still need human review before they enter an accuracy denominator.

The requirement key is the pair of spec section and fact key. Documentation pointers use JSON Pointer syntax. Code evidence and allowed scope are repository-relative, including the wrapper retained in the Payments ZIP. A class scope permits proposing a new member on that class. Subject-matter prerequisites in the labels use requirement fact keys. A plan can fulfill several requirements with a single step. Git-head validation is a separate execution prerequisite.

Paths in the manifest are project-relative. Verify SHA-256 over bytes. For UTF-8 text checked out with different line endings, the LF hash pins the content after replacing CRLF with LF. ZIP inputs use exact byte hashes. The recorded source commit identifies the inspected production code.

## Historical observations

- Original Northstar. Every file in the local execution baseline Git tree matched a member of the original upload byte for byte. The frozen ZIP contains the 23 analyzed baseline files, with the 36-entry upload recorded by digest in the observation. The archived baseline excludes extras such as the local SQLite file. The candidate OpenAPI matches both the stored documentation blob and the demo kit. Its original case binding still needs corroboration.
- The reported 9 of 13 steps without eligible PHP files is unverified. The local baseline and passing receipt records for STEP-03, STEP-04, and STEP-05 do not describe the other approved steps or their authorized file scope. To adjudicate, obtain the full approved plan, approved proposed file changes, and binding to this run, then evaluate each step against its approved scope. Keep this observation out of scored denominators until verified.
- Completed Northstar. The exact archived baseline matches the saved Plan v3 snapshot hash and the baseline Git tree. The saved receipts match the local v3 receipt records on their common fields. The change matrix hashes match the client file before and after execution. The saved plan snapshot is ready for review. The saved receipt and source evidence do not establish independent acceptance or full requirement-specific test coverage. In particular, the test asserts a 201 example and transmitted SKU, while the code diff supplies separate evidence for price mapping and the unexpected-status branch.

## Review questions

1. Agree on status semantics for inherited authentication, parameter requirements, and status handling when the parent operation is absent.
2. Decide where forwarding a raw upstream status is sufficient and where a consumer needs explicit documented status handling. Status-only contracts supply no JSON schema evidence.
3. Confirm the original Northstar contract binding and obtain the authoritative approved scope if it is available as an export.
4. Review which reviewed rows will gate false-covered outcomes. Preserve the held-out case outside tuning examples.
5. Treat future mutations listed in the counterexample catalog as planned tests. The catalog records expected results, not observed agent failures.
