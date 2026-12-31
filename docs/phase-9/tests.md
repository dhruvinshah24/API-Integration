# Verification record

Windows, Python 3.12.10, local Docker Desktop Linux engine, iap-php-ast-parser:1.3.2, PHP 8.4 AST target selected for the warehouse manifest. The warehouse specifies ^8.3. A selected parser target does not imply running a Laravel application.

## Runs

The final full backend invocation reported 444 passed, 1 warning in 1182.60s (0:19:42). It collected before the last compact preview regression was added. The later focused run covers that change. These are overlapping suites, not additive counts.

The first full run had 11 failures. Eight isolated Git tests failed with long temporary paths. A shorter unique base directory eliminated the issue without altering Git behavior. The other failures involved a stale version expectation, an obsolete refund report expectation and an overbroad dependent-status correction. A second run reported 443 passing and one Northstar failure because a generic uncertainty explanation displaced the documented HTTP 404 note. Narrowing the rule to uncertain operations preserved the explanation for demonstrably missing endpoints. The three database-backed analysis tests then passed together. No assertion was skipped.

The final focused run passed 371 tests, including all unit tests, Phase 8.1 flow, Phase 8.2 operation evidence and planner handoff, report sections, and nine Phase 9 cases. The FastAPI OpenTelemetry deprecation warning remains. Ruff passed on app, the new harness and tests. Strict mypy passed on 151 app files. Git diff whitespace and empty index checks passed. No frontend code was changed or tested.

Backend commands from backend with the virtual environment active

```text
python -B -m pytest --tb=short -o addopts=--strict-markers -ra -q --basetemp <unique-short-shared-test-path>
python -B -m pytest tests/unit tests/integration/test_phase9_quality.py tests/integration/test_phase82_operation_evidence.py tests/integration/test_phase82_planner_handoff.py tests/integration/test_phase81_outbound_flow.py tests/integration/test_operation_sections.py -o addopts=--strict-markers -q --tb=short
ruff check app evaluation/phase9 tests/integration/test_phase9_quality.py
mypy app
```

Do not run database tests against an existing database. Full runs each used a new loopback-only postgres:16-alpine container with tmpfs storage and randomized credentials, initialized with docker/postgres/init/01_init_roles_and_dbs.sh. Test and ordinary app and migration URLs were pointed at that disposable iap_test_db only. The containers were stopped after pytest. No credentials are included here.

## Unchanged controls

* Phase 6.1 evaluation.score before and after produced identical score.md bytes. 57/57 requirements, 0 false covered, 28/34 minimum anchors, 4 indeterminate. Its raw mock path scored 26/30 actionable dispositions, 11/20 resolvable PHP scopes and 0/5 prerequisites. Do not conflate raw proposals with compiled review output. Original Northstar 9/13 remains unverified.
* Phase 8.1 replay completed all 14 cases, including the record-budget control. Phase 8.2 scored 44/44 provenance passes, exact endpoint 43/44, header 39/44, payload 43/44, 42/44 recovered call sites, no nonqualifying associations, one extra helper edge. Handoff tests ran in the focused suite.
* Final-quality v2 with prior parser/rules versus revised parser/rules on the same working code changed 19/23 to 18/23. One additional conservative mismatch is GET /returns response behavior behind an opaque dispatch call. The old label says missing. The new rule requires investigation. Both versions have 10/10 positive detections, one false-covered endpoint per the frozen contract and two unsupported scopes per that oracle. The endpoint disagreement is orders-body, where transport is present but headers are incomplete. Scope disagreements are split-requests and incorrect-method. They remain counted. This comparison isolates versions and is not an old-tree rebuild.
* Final-quality v3 payload-positive metrics retained 11/16 classification agreement, 8/9 exact positive mappings, 18 true call matches, no false full validation and 0/7 negative cases with attribution. One operation field and one parser field were missed. Parser source anchors include one false positive and one false negative.
* Prompt placement review-v2 passed 24/25 controls. Current review-v3 passed 25/25. The production prompt remediation check passed 25/25 for input framing, operation extraction, source attribution, requirement inclusion and structured output. This checks boundaries, not real model obedience.
* Raw SHA-256 checks matched all 142 pre-existing files under evaluation, including earlier uncommitted work. Git attributes and the frozen checkout conversion/mutation test ran locally. No independent second operating system checkout was performed.
* Warehouse export checks inspected Word paragraphs and tables and Markdown text for IDs and operation names, plan steps and publication validation. No native PDF generator was added. PDF parity and page rendering remain unverified.
