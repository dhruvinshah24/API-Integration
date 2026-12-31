# Implementation Plan v1 · Ready for review

Warehouse

warehouse

**Contents**

- [Executive summary](#executive-summary)

- [Application and technology](#application-and-technology)

- [External API integration](#external-api-integration)

- [Existing implementation](#existing-implementation)

- [Requirement traceability](#requirement-traceability)

- [Architecture and call flow](#architecture-and-call-flow)

- [File-by-file changes](#file-by-file-changes)

- [Ordered implementation steps](#ordered-implementation-steps)

- [Request and response examples](#request-and-response-examples)

- [Authentication and security](#authentication-and-security)

- [Testing strategy](#testing-strategy)

- [Configuration and database](#configuration-and-database)

- [Dependencies and risks](#dependencies-and-risks)

- [Manual developer checklist](#manual-developer-checklist)

- [Final verification checklist](#final-verification-checklist)

- [Investigations, deferrals and out-of-scope requirements](#investigations-deferrals-and-out-of-scope-requirements)

## Executive summary

Warehouse uses Depot. 41 requirements across 8 operations. POST /orders · GET /orders/{id} · POST /shipments · GET /stock · GET /suppliers/{id} · POST /suppliers · POST /orders/{id}/cancel · POST /returns. 1 outbound routes confirmed by method and path shape. 5 change candidates before planning. POST /orders Idempotency-Key · Include and validate header 'Idempotency-Key'. POST /orders request · Verify required fields and types before sending POST /orders. Include location.bin. POST /orders/{id}/cancel · Implement POST /orders/{\*}/cancel endpoint/client integration. POST /orders/{id}/cancel id · Implement request\_parameter support: Required path id on POST /orders/{id}/cancel. Verify auth schemes, PHP error-body handling, responses, auth, endpoints, parameters, request, required headers, constraints before expanding scope.

2 implementation steps and 36 investigations. See the review record for exact scope and any human deferrals.

Based on Gap Analysis v1.

Matcher gap-rules-1.15 · Spec v1 · Code Map v1 Repository SHA-256 · 4bb5ad3b323f7d9c84e5a388bc39b730195a311aedcdd51273b96121614dd5e9 Documentation bundle · 196b3e86f574d38af29085bd864f19b487f3486a0a589c1e0d580082f6bb0acd

Effort estimate · Not estimated. Advisory estimate only; actual effort depends on developer clarifications and runtime integration environment.

### Operation coverage

An outbound match confirms transport only. Evaluate the method, route, inputs, response and tests separately. Static evidence does not establish runtime compliance.

### POST /orders

Transport present · method confirmed · route shape confirmed. Check actual ID substitution separately.

Auth · Needs checking / Headers · Already covered, New work / Parameters · No separate finding / Body · Needs improvement

Responses · Needs checking / Error bodies · Needs checking / Behavioral tests · execution unverified

### GET /orders/{id}

Found a candidate for GET /orders/{\*} on an unverified call path.

Auth · Needs checking / Headers · No separate finding / Parameters · Needs checking / Body · No separate finding

Responses · Needs checking / Error bodies · No separate finding / Behavioral tests · execution unverified

### POST /shipments

Found a candidate for POST /shipments on an unverified call path.

Auth · Needs checking / Headers · No separate finding / Parameters · No separate finding / Body · Needs checking

Responses · Needs checking / Error bodies · No separate finding / Behavioral tests · execution unverified

### GET /stock

Found a candidate for GET /stock on an unverified call path.

Auth · Needs checking / Headers · Needs checking / Parameters · Needs checking / Body · No separate finding

Responses · Needs checking / Error bodies · Needs checking / Behavioral tests · execution unverified

### GET /suppliers/{id}

Found a candidate for GET /suppliers/{\*} on an unverified call path.

Auth · Needs checking / Headers · No separate finding / Parameters · Needs checking / Body · No separate finding

Responses · Needs checking / Error bodies · No separate finding / Behavioral tests · execution unverified

### POST /suppliers

Found a candidate for POST /suppliers on an unverified call path.

Auth · Needs checking / Headers · No separate finding / Parameters · No separate finding / Body · Needs checking

Responses · Needs checking / Error bodies · No separate finding / Behavioral tests · execution unverified

### POST /orders/{id}/cancel

No matching PHP implementation evidence found for endpoint POST /orders/{\*}/cancel across clean AST coverage.

Auth · Needs checking / Headers · No separate finding / Parameters · New work / Body · No separate finding

Responses · New work / Error bodies · No separate finding / Behavioral tests · execution unverified

### POST /returns

Found name-similar PHP class(es) without an observed POST /returns route or HTTP call; refusing to claim implementation from naming alone.

Auth · Needs checking / Headers · No separate finding / Parameters · No separate finding / Body · Needs checking

Responses · Needs checking / Error bodies · No separate finding / Behavioral tests · execution unverified

## Application and technology

PHP · laravel · Code Map v1

- REQ-EP-3AFE61BCDD · GET /orders/{id} · Provider description (untrusted) · Located

- REQ-EP-882C8702CE · POST /shipments · Provider description (untrusted) · Only complete the order on complete state. Partial quantities leave the order open.

- REQ-EP-882C8702CE · POST /shipments · Candidate only. App\\Services\\Purchasing::fulfill (app/Services/Purchasing.php:23) calls save. Test rejection and malformed success. Reload state and verify no premature success or duplicate writes.

- REQ-EP-50147DBC52 · GET /stock · Provider description (untrusted) · Follow next\_cursor with cursor until absent. Limit 60 requests per minute. Respect Retry-After on 429.

- REQ-EP-50147DBC52 · GET /stock · Candidate only. Job caller App\\Jobs\\SyncStock::handle (app/Jobs/SyncStock.php:8). Test redelivery after timeout and inputs bypassing HTTP checks.

- REQ-EP-50147DBC52 · GET /stock · Candidate only. Existing test candidate Tests\\Feature\\DepotTest::test\_stock\_empty (tests/Feature/DepotTest.php:15). Inspect assertions and extend if relevant. Execution unverified.

- REQ-EP-6B41028ABD · GET /suppliers/{id} · Provider description (untrusted) · Supplier

- REQ-EP-F59FEAE7DE · POST /suppliers · Provider description (untrusted) · Created

- REQ-EP-A9BCE26694 · POST /orders/{id}/cancel · Provider description (untrusted) · Cancelled

- REQ-EP-07C3E67DB1 · POST /returns · Provider description (untrusted) · Received

- Parsed 17/17 eligible PHP files in 11 modules. Inventory includes 18 files, including 0 exclusions. Parsing does not verify runtime dispatch or behavior.

- 17 method sites lack a local target or are dynamic. External libraries and dynamic dispatch may hide consumers.

- Of 25 repository-wide unresolved method sites, 18 have framework-style names. Other sites: 7. Names do not prove receiver identity or missing integration paths.

- app/Services/Purchasing.php:10–18 · App\\Services\\Purchasing::place · sets state=placed. calls save; verify rejection leaves saved state unchanged

- Mapped 8 operation keys in the gap analysis. The contract contains 8 endpoint records. Check investigations for incomplete evidence.

## External API integration

Depot · Spec v1

POST /orders · GET /orders/{id} · POST /shipments · GET /stock · GET /suppliers/{id} · POST /suppliers · POST /orders/{id}/cancel · POST /returns

## Existing implementation

Operation evidence is static. The plan records verified call mapping, payload fields and validation guards separately. Runtime behavior remains unverified.

- POST /orders · App\\Clients\\Depot::submit sends POST https://depot.test/orders. Only the HTTP method and route shape are confirmed.

- GET /orders/{id} · Found a candidate for GET /orders/{\*} on an unverified call path.

- POST /shipments · Found a candidate for POST /shipments on an unverified call path.

- GET /stock · Found a candidate for GET /stock on an unverified call path.

- GET /suppliers/{id} · Found a candidate for GET /suppliers/{\*} on an unverified call path.

- POST /suppliers · Found a candidate for POST /suppliers on an unverified call path.

- POST /orders/{id}/cancel · No matching PHP implementation evidence found for endpoint POST /orders/{\*}/cancel across clean AST coverage.

- POST /returns · Found name-similar PHP class(es) without an observed POST /returns route or HTTP call; refusing to claim implementation from naming alone.

- Module app/Clients · App\\Clients\\Depot::submit · declaration app/Clients/Depot.php:7–16

- app/Clients/Depot.php:8–15 · App\\Clients\\Depot::submit · POST https://depot.test/orders · laravel\_http

- Method inputs · $ref, $warehouse, $bin, $qty

- Observed body fields · location, location.warehouse, quantity, reference

- Observed header names · Authorization, X-Warehouse

POST /orders · Existing PHP mappings from the snapshot

    'reference' => $ref,
    'location' => ['warehouse' => $warehouse],
    'quantity' => $qty,

## Requirement traceability

| Requirement | Contract | Finding | Disposition |
| --- | --- | --- | --- |
| REQ-AUTH-479DCDE05F | DepotOAuth | Needs checking | Investigation |
| REQ-CFG-BASEURL-D27D871E8A | https://depot.test | Already covered | Preserve |
| REQ-EP-418FFF5DC0 | POST /orders | Already covered | Preserve |
| REQ-PARAM-9FF37936DC | POST /orders X-Warehouse | Already covered | Preserve |
| REQ-PARAM-022A8C801F | POST /orders Idempotency-Key | New work | STEP-01 |
| REQ-REQ-307330F721 | POST /orders request | Needs improvement | STEP-02 |
| REQ-ERRBODY-49D5B9F094 | POST /orders 409 application/json | Needs checking | Investigation |
| REQ-ERRBODY-0A0BAB9065 | POST /orders 422 application/json | Needs checking | Investigation |
| REQ-RESP-2C4C4C1BCC | POST /orders responses | Needs checking | Investigation |
| REQ-EPAUTH-F7AE39AFFA | POST /orders auth | Needs checking | Investigation |
| REQ-EP-3AFE61BCDD | GET /orders/{id} | Needs checking | Investigation |
| REQ-PARAM-A59FE42B75 | GET /orders/{id} id | Needs checking | Investigation |
| REQ-RESP-49CBC6CDDA | GET /orders/{id} responses | Needs checking | Investigation |
| REQ-EPAUTH-4500C9153B | GET /orders/{id} auth | Needs checking | Investigation |
| REQ-EP-882C8702CE | POST /shipments | Needs checking | Investigation |
| REQ-REQ-C687B665D6 | POST /shipments request | Needs checking | Investigation |
| REQ-RESP-C567CD3376 | POST /shipments responses | Needs checking | Investigation |
| REQ-EPAUTH-0B6B0FB6CB | POST /shipments auth | Needs checking | Investigation |
| REQ-EP-50147DBC52 | GET /stock | Needs checking | Investigation |
| REQ-PARAM-5F04394754 | GET /stock X-Warehouse | Needs checking | Investigation |
| REQ-PARAM-355E0C3A74 | GET /stock cursor | Needs checking | Investigation |
| REQ-ERRBODY-0BC8C3F3AE | GET /stock 429 application/json | Needs checking | Investigation |
| REQ-RESP-AA047C8B57 | GET /stock responses | Needs checking | Investigation |
| REQ-EPAUTH-90C46FF199 | GET /stock auth | Needs checking | Investigation |
| REQ-EP-6B41028ABD | GET /suppliers/{id} | Needs checking | Investigation |
| REQ-PARAM-093C2DC127 | GET /suppliers/{id} id | Needs checking | Investigation |
| REQ-RESP-D2527C0FAB | GET /suppliers/{id} responses | Needs checking | Investigation |
| REQ-EPAUTH-B8F6366176 | GET /suppliers/{id} auth | Needs checking | Investigation |
| REQ-EP-F59FEAE7DE | POST /suppliers | Needs checking | Investigation |
| REQ-REQ-B1EDE9B664 | POST /suppliers request | Needs checking | Investigation |
| REQ-RESP-7B1A8BE4FB | POST /suppliers responses | Needs checking | Investigation |
| REQ-EPAUTH-5804B027B8 | POST /suppliers auth | Needs checking | Investigation |
| REQ-EP-A9BCE26694 | POST /orders/{id}/cancel | New work | Investigation |
| REQ-PARAM-7C4CCCFC9B | POST /orders/{id}/cancel id | New work | Investigation |
| REQ-RESP-7E0A0920D0 | POST /orders/{id}/cancel responses | New work | Investigation |
| REQ-EPAUTH-F9F22D3ADC | POST /orders/{id}/cancel auth | Needs checking | Investigation |
| REQ-EP-07C3E67DB1 | POST /returns | Needs checking | Investigation |
| REQ-REQ-58EEACAA63 | POST /returns request | Needs checking | Investigation |
| REQ-RESP-CEE85B1CCE | POST /returns responses | Needs checking | Investigation |
| REQ-EPAUTH-80E2D1C972 | POST /returns auth | Needs checking | Investigation |
| REQ-CON-16F0C50FDF | callback | Needs checking | Investigation |

## Architecture and call flow

- POST /orders · Route (documented) POST /purchase → App\\Controllers\\OrderController::store  · routes/api.php:5

- POST /orders · Static call (inferred) App\\Controllers\\OrderController::store → App\\Services\\Purchasing::place  · app/Controllers/OrderController.php:9

- POST /orders · Static call (inferred) App\\Jobs\\Resubmit::handle → App\\Clients\\Depot::submit  · app/Jobs/Resubmit.php:9

- POST /orders · Static call (inferred) App\\Services\\Purchasing::place → App\\Clients\\Depot::submit  · app/Services/Purchasing.php:13

- POST /orders · Shared App\\Clients\\Depot::submit · 2 potential production callers. Regression-test the affected consumers.

- POST /orders · routes/api.php:5–5 · App\\Controllers\\OrderController::store

- POST /orders · app/Controllers/OrderController.php:9–9 · App\\Controllers\\OrderController::store

- POST /orders · app/Services/Purchasing.php:13–13 · App\\Services\\Purchasing::place

- GET /orders/{id} · Found a candidate for GET /orders/{\*} on an unverified call path. Caller chain unconfirmed.

- POST /shipments · Found a candidate for POST /shipments on an unverified call path. Caller chain unconfirmed.

- GET /stock · Found a candidate for GET /stock on an unverified call path. Caller chain unconfirmed.

- GET /suppliers/{id} · Found a candidate for GET /suppliers/{\*} on an unverified call path. Caller chain unconfirmed.

- POST /suppliers · Found a candidate for POST /suppliers on an unverified call path. Caller chain unconfirmed.

- POST /orders/{id}/cancel · No matching PHP implementation evidence found for endpoint POST /orders/{\*}/cancel across clean AST coverage. Caller chain unconfirmed.

- POST /returns · Found name-similar PHP class(es) without an observed POST /returns route or HTTP call; refusing to claim implementation from naming alone. Caller chain unconfirmed.

## File-by-file changes

### STEP-01 · Modify app/Clients/Depot.php

    App\Clients\Depot::submit

REQ-PARAM-022A8C801F · Evidence CAP-HTTP-0-laravel\_http-POST

### STEP-02 · Modify app/Clients/Depot.php

    App\Clients\Depot::submit

REQ-REQ-307330F721 · Evidence CAP-HTTP-0-laravel\_http-POST

## Ordered implementation steps

### STEP-01 · Include and validate header 'Idempotency-Key'.

POST /orders · App\\Clients\\Depot::submit. Set Idempotency-Key on the consuming request. Confirm its value source and lifetime. Keep the header separate from body fields. Provider description (untrusted) · Reuse the order reference as Idempotency-Key on each retry. Only mark placed after 201 and a valid id.

Depends on · No prerequisites

REQ-PARAM-022A8C801F · medium risk · No matching PHP implementation evidence found for required header 'Idempotency-Key' across clean AST coverage.

See REQ-PARAM-022A8C801F in Gap Analysis for source locations.

Acceptance criteria

- Verify the documented Idempotency-Key source. Reuse the key across retries of one logical operation, use a distinct key for another and never log it. Check duplicate side effects and preserve unrelated headers.

### STEP-02 · Map missing request fields: location.bin.

POST /orders · App\\Clients\\Depot::submit. Map location.bin into the outbound body before sending. Use the caller's value for each request. Preserve the other mapped fields. Trace each input to its guard. Reject invalid values before transport where required. Preserve existing response handling and verify the caller still receives the result. Extend location in place. Preserve location.warehouse, quantity, reference. Reuse existing validation before transport. Keep other object keys. Provider description (untrusted) · Reuse the order reference as Idempotency-Key on each retry. Only mark placed after 201 and a valid id.

Depends on · No prerequisites

REQ-REQ-307330F721 · medium risk · Observed outbound payload fields \[location, quantity, reference\]. Applicable request body validation was not verified on every matching call. Missing nested mappings: location.bin.

See REQ-REQ-307330F721 in Gap Analysis for source locations.

Proposed mapping · verify the input source before editing

    'location' => ['warehouse' => $warehouse, 'bin' => $bin],

Acceptance criteria

- The request body meets these documented constraints: $ type object, $.reference required, $.quantity required, $.location required, $.location type object, $.location.warehouse required, $.location.bin required, $.location.bin type string, $.location.warehouse type string, $.note type string, $.quantity type integer, $.quantity minimum 1, $.reference type string. Verify any input guards separately before the consuming call. Verify fields location.bin.

## Request and response examples

### REQ-PARAM-022A8C801F · POST /orders

- HTTP 201 · application/json · id

- HTTP 409 · application/json · code

- HTTP 422 · application/json · code

### REQ-REQ-307330F721 · POST /orders

Missing fields · location.bin

### GET /orders/{id}

GET /orders/{id} has no verified call path. Absence cannot be inferred here.

GET /orders/{id} has no verified call path. Absence cannot be inferred here. Check the documented outcomes 200. Establish the operation and caller before proposing dependent changes.

### POST /shipments

Request · Validate and map request inputs for POST /shipments: reference, units · The candidate request has an unverified entry or branch.

POST /shipments has no verified call path. Absence cannot be inferred here. Check the documented outcomes 202. Establish the operation and caller before proposing dependent changes.

### GET /stock

GET /stock has no verified call path. Absence cannot be inferred here.

GET /stock has no verified call path. Absence cannot be inferred here. Check the documented outcomes 200, 429. Establish the operation and caller before proposing dependent changes.

### GET /suppliers/{id}

GET /suppliers/{id} has no verified call path. Absence cannot be inferred here.

GET /suppliers/{id} has no verified call path. Absence cannot be inferred here. Check the documented outcomes 200. Establish the operation and caller before proposing dependent changes.

### POST /suppliers

Request · Validate and map request inputs for POST /suppliers: name, region · The candidate request has an unverified entry or branch.

POST /suppliers has no verified call path. Absence cannot be inferred here. Check the documented outcomes 201. Establish the operation and caller before proposing dependent changes.

### POST /orders/{id}/cancel

No matching PHP implementation evidence found for request\_parameter requirement 'POST /orders/{id}/cancel id' across clean AST coverage.

No matching PHP implementation evidence found for response handling for POST /orders/{\*}/cancel across clean AST coverage. Implement response and error handling for POST /orders/{\*}/cancel.

### POST /returns

Request · Validate and map request inputs for POST /returns: lines · POST /returns has no verified call path. Absence cannot be inferred here.

POST /returns has no verified call path. Absence cannot be inferred here. Check the documented outcomes 200. Establish the operation and caller before proposing dependent changes.

- POST /orders · Documented error bodies · 409 → code / 422 → code. See investigations for PHP parsing evidence.

- GET /stock · Documented error bodies · 429 → code. See investigations for PHP parsing evidence.

## Authentication and security

- POST /orders · DepotOAuth

- GET /orders/{id} · Enforce auth scheme(s) \[DepotOAuth\] on GET /orders/{id} · The contract references OAuth2. A header alone cannot establish token acquisition, refresh, scope or correct injection on each request.

- POST /shipments · Enforce auth scheme(s) \[DepotOAuth\] on POST /shipments · The contract references OAuth2. A header alone cannot establish token acquisition, refresh, scope or correct injection on each request.

- GET /stock · Enforce auth scheme(s) \[DepotOAuth\] on GET /stock · The contract references OAuth2. A header alone cannot establish token acquisition, refresh, scope or correct injection on each request.

- GET /stock · Required header X-Warehouse on GET /stock · The candidate request has an unverified entry or branch.

- GET /suppliers/{id} · Enforce auth scheme(s) \[DepotOAuth\] on GET /suppliers/{id} · The contract references OAuth2. A header alone cannot establish token acquisition, refresh, scope or correct injection on each request.

- POST /suppliers · Enforce auth scheme(s) \[DepotOAuth\] on POST /suppliers · The contract references OAuth2. A header alone cannot establish token acquisition, refresh, scope or correct injection on each request.

- POST /orders/{id}/cancel · Enforce auth scheme(s) \[DepotOAuth\] on POST /orders/{id}/cancel · The contract references OAuth2. A header alone cannot establish token acquisition, refresh, scope or correct injection on each request.

- POST /returns · Enforce auth scheme(s) \[DepotOAuth\] on POST /returns · The contract references OAuth2. A header alone cannot establish token acquisition, refresh, scope or correct injection on each request.

## Testing strategy

Keep existing regressions. Proposed cases below are not test run results.

### POST /orders

- Trace the caller for POST /orders and verify the response with HTTP fakes.

- Assert X-Warehouse, Idempotency-Key on this request. Check authentication independently with dummy credentials.

### GET /orders/{id}

- Establish the operation and caller before proposing dependent changes.

### POST /shipments

- Establish the operation and caller before proposing dependent changes.

### GET /stock

- Establish the operation and caller before proposing dependent changes.

- Assert X-Warehouse on this request. Check authentication independently with dummy credentials.

### GET /suppliers/{id}

- Establish the operation and caller before proposing dependent changes.

### POST /suppliers

- Establish the operation and caller before proposing dependent changes.

### POST /orders/{id}/cancel

- Implement response and error handling for POST /orders/{\*}/cancel.

### POST /returns

- Establish the operation and caller before proposing dependent changes.

### STEP-01

REQ-PARAM-022A8C801F · Fake a retry and a distinct operation on POST /orders.

- App\\Clients\\Depot::submit (app/Clients/Depot.php:8) calls retry. Fake a transient failure then success. Check attempt count, request identity and duplicate effects.

- Job caller App\\Jobs\\Resubmit::handle (app/Jobs/Resubmit.php:9). Test redelivery after timeout and inputs bypassing HTTP checks.

- Existing test candidate Tests\\Feature\\DepotTest::test\_order\_reference (tests/Feature/DepotTest.php:9). Inspect assertions and extend if relevant. Execution unverified.

- App\\Services\\Purchasing::place (app/Services/Purchasing.php:15) calls save. Test rejection and malformed success. Reload state and verify no premature success or duplicate writes.

- App\\Controllers\\OrderController::store (app/Controllers/OrderController.php:8) calls validated. Inspect App\\Requests\\OrderRequest::rules (app/Requests/OrderRequest.php:5) before duplicating validation. Verify paths bypassing the HTTP handler separately.

- Shared client file. Regression-test unchanged requests for GET https://depot.test/stock, POST https://depot.test/shipments, POST https://depot.test/suppliers.

- Capture POST /orders with a dummy Idempotency-Key value. Verify the header is sent on this request and the body stays unchanged. Check an unrelated operation for accidental propagation.

- Repeat the same logical operation. Assert the same key on retry and a distinct key for a different operation. Never log the key.

### STEP-02

REQ-REQ-307330F721 · Capture the outbound body for POST /orders with a fake transport.

- Capture POST /orders and inspect location.bin in every required object or array element. Reject invalid nested input before sending and preserve sibling fields.

- Verify request/response schemas against ServiceSpec.

## Configuration and database

- No database change is scoped. Confirm existing configuration before editing.

## Dependencies and risks

- POST /returns · 4 open findings. Check shared callers.

- POST /orders/{id}/cancel · 4 open findings. Check shared callers.

- POST /suppliers · 4 open findings. Check shared callers.

- GET /suppliers/{id} · 4 open findings. Check shared callers.

- GET /stock · 6 open findings. Check shared callers.

- POST /shipments · 4 open findings. Check shared callers.

- GET /orders/{id} · 4 open findings. Check shared callers.

- POST /orders · 6 open findings. Check shared callers.

- REQ-ERRBODY-49D5B9F094 depends on REQ-RESP-2C4C4C1BCC · response status

- REQ-ERRBODY-0A0BAB9065 depends on REQ-RESP-2C4C4C1BCC · response status

- REQ-PARAM-A59FE42B75 depends on REQ-EP-3AFE61BCDD · outbound operation

- REQ-RESP-49CBC6CDDA depends on REQ-EP-3AFE61BCDD · outbound operation

- REQ-EPAUTH-4500C9153B depends on REQ-EP-3AFE61BCDD · outbound operation

- REQ-REQ-C687B665D6 depends on REQ-EP-882C8702CE · outbound operation

- REQ-RESP-C567CD3376 depends on REQ-EP-882C8702CE · outbound operation

- REQ-EPAUTH-0B6B0FB6CB depends on REQ-EP-882C8702CE · outbound operation

- REQ-PARAM-5F04394754 depends on REQ-EP-50147DBC52 · outbound operation

- REQ-PARAM-355E0C3A74 depends on REQ-EP-50147DBC52 · outbound operation

- REQ-ERRBODY-0BC8C3F3AE depends on REQ-EP-50147DBC52 · outbound operation

- REQ-ERRBODY-0BC8C3F3AE depends on REQ-RESP-AA047C8B57 · response status

- REQ-RESP-AA047C8B57 depends on REQ-EP-50147DBC52 · outbound operation

- REQ-EPAUTH-90C46FF199 depends on REQ-EP-50147DBC52 · outbound operation

- REQ-PARAM-093C2DC127 depends on REQ-EP-6B41028ABD · outbound operation

- REQ-RESP-D2527C0FAB depends on REQ-EP-6B41028ABD · outbound operation

- REQ-EPAUTH-B8F6366176 depends on REQ-EP-6B41028ABD · outbound operation

- REQ-REQ-B1EDE9B664 depends on REQ-EP-F59FEAE7DE · outbound operation

- REQ-RESP-7B1A8BE4FB depends on REQ-EP-F59FEAE7DE · outbound operation

- REQ-EPAUTH-5804B027B8 depends on REQ-EP-F59FEAE7DE · outbound operation

- REQ-PARAM-7C4CCCFC9B depends on REQ-EP-A9BCE26694 · outbound operation

- REQ-RESP-7E0A0920D0 depends on REQ-EP-A9BCE26694 · outbound operation

- REQ-EPAUTH-F9F22D3ADC depends on REQ-EP-A9BCE26694 · outbound operation

- REQ-REQ-58EEACAA63 depends on REQ-EP-07C3E67DB1 · outbound operation

- REQ-RESP-CEE85B1CCE depends on REQ-EP-07C3E67DB1 · outbound operation

- REQ-EPAUTH-80E2D1C972 depends on REQ-EP-07C3E67DB1 · outbound operation

- REQ-PARAM-022A8C801F · Missing required header 'Idempotency-Key' causes integration failure or incomplete contract compliance.

- REQ-REQ-307330F721 · The provider may reject missing or incorrectly typed values.

## Manual developer checklist

- POST /returns · Preserve behavior and verify evidence.

- POST /orders/{id}/cancel · Preserve behavior and verify evidence.

- POST /suppliers · Preserve behavior and verify evidence.

- GET /suppliers/{id} · Preserve behavior and verify evidence.

- GET /stock · Preserve behavior and verify evidence.

- POST /shipments · Preserve behavior and verify evidence.

- GET /orders/{id} · Preserve behavior and verify evidence.

- POST /orders · STEP-01, STEP-02.

- STEP-01 · Include and validate header 'Idempotency-Key'. · app/Clients/Depot.php

- STEP-02 · Map missing request fields: location.bin. · app/Clients/Depot.php

## Final verification checklist

- POST /returns · Capture request and persisted result.

- POST /orders/{id}/cancel · Capture request and persisted result.

- POST /suppliers · Capture request and persisted result.

- GET /suppliers/{id} · Capture request and persisted result.

- GET /stock · Capture request and persisted result.

- POST /shipments · Capture request and persisted result.

- GET /orders/{id} · Capture request and persisted result.

- POST /orders · Capture request and persisted result.

- Compare the final diff with the approved files and methods.

- Capture requests offline and check each step's acceptance criteria.

- Run the affected tests and regression suite. Record failures and untested outcomes.

- Verify the delivery commit matches the sandbox receipt before accepting.

## Investigations, deferrals and out-of-scope requirements

36 investigations. Source and offline tests can establish client behavior. Only a provider sandbox or documented clarification can confirm live outcomes. Do not infer retry permission from a successful fake.

### REQ-AUTH-479DCDE05F · investigation

DepotOAuth · The contract references OAuth2. A header alone cannot establish token acquisition, refresh, scope or correct injection on each request.

Trace the configured grant and scopes. Fake an expired token and verify refresh and replay safety without exposing credentials.

Static evidence · Trace the cited source and confirm the result with a focused test.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-ERRBODY-49D5B9F094 · investigation

POST /orders 409 application/json · HTTP 409 · Provider documents application/json with required fields \[code\]. PHP error-body parsing not established. Error propagation unverified.

POST /orders: fake 409 with and without code. Verify parsing and the failure path without advancing local state.

Error parsing · Compare a conforming and malformed error with a fake. Record what reaches the caller and reload the record. Close when parsing and the persisted failure outcome are established.

No direct step prerequisite. Verify locally with fakes.

Inspect · app/Clients/Depot.php:8 App\\Clients\\Depot::submit / routes/api.php:5 App\\Controllers\\OrderController::store / app/Controllers/OrderController.php:9 App\\Controllers\\OrderController::store / app/Services/Purchasing.php:13 App\\Services\\Purchasing::place

### REQ-ERRBODY-0A0BAB9065 · investigation

POST /orders 422 application/json · HTTP 422 · Provider documents application/json with required fields \[code\]. PHP error-body parsing not established. Error propagation unverified.

POST /orders: fake 422 with and without code. Verify parsing and the failure path without advancing local state.

Error parsing · Compare a conforming and malformed error with a fake. Record what reaches the caller and reload the record. Close when parsing and the persisted failure outcome are established.

No direct step prerequisite. Verify locally with fakes.

Inspect · app/Clients/Depot.php:8 App\\Clients\\Depot::submit / routes/api.php:5 App\\Controllers\\OrderController::store / app/Controllers/OrderController.php:9 App\\Controllers\\OrderController::store / app/Services/Purchasing.php:13 App\\Services\\Purchasing::place

### REQ-RESP-2C4C4C1BCC · investigation

POST /orders responses · The outbound call is verified, but the analyzer could not link a caller to handling of documented HTTP statuses 201, 409, 422.

POST /orders: Verify distinct handling for HTTP 201 Created; HTTP 409 Duplicate reference; HTTP 422 Invalid order.

Runtime behavior · Capture each documented result, exception and before/after state. Close when no failure is persisted as success.

No direct step prerequisite. Verify locally with fakes.

Inspect · app/Clients/Depot.php:8 App\\Clients\\Depot::submit

### REQ-EPAUTH-F7AE39AFFA · investigation

POST /orders auth · The contract references OAuth2. A header alone cannot establish token acquisition, refresh, scope or correct injection on each request.

Trace the configured grant and scopes. Fake an expired token and verify refresh and replay safety without exposing credentials.

Static evidence · Trace the cited source and confirm the result with a focused test.

No direct step prerequisite. Verify locally with fakes.

Inspect · app/Clients/Depot.php:8 App\\Clients\\Depot::submit

### REQ-EP-3AFE61BCDD · investigation

GET /orders/{id} · Found a candidate for GET /orders/{\*} on an unverified call path.

Trace this call from an entry point and verify any branch conditions.

Static evidence · Trace the cited source and confirm the result with a focused test.

No direct step prerequisite. Verify locally with fakes.

Inspect · app/Clients/Depot.php:19 App\\Clients\\Depot::find

### REQ-PARAM-A59FE42B75 · investigation

GET /orders/{id} id · GET /orders/{id} has no verified call path. Absence cannot be inferred here.

Establish the operation and caller before proposing dependent changes.

Dynamic parameter · Inspect the value source and capture the actual URL with valid, empty and reserved-character inputs. Confirm encoding and guards.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-RESP-49CBC6CDDA · investigation

GET /orders/{id} responses · GET /orders/{id} has no verified call path. Absence cannot be inferred here. Check the documented outcomes 200.

GET /orders/{id}: Verify distinct handling for HTTP 200 Located.

Runtime behavior · Capture each documented result, exception and before/after state. Close when no failure is persisted as success.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-EPAUTH-4500C9153B · investigation

GET /orders/{id} auth · The contract references OAuth2. A header alone cannot establish token acquisition, refresh, scope or correct injection on each request.

Trace the configured grant and scopes. Fake an expired token and verify refresh and replay safety without exposing credentials.

Static evidence · Trace the cited source and confirm the result with a focused test.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-EP-882C8702CE · investigation

POST /shipments · Found a candidate for POST /shipments on an unverified call path.

Trace this call from an entry point and verify any branch conditions.

Static evidence · Trace the cited source and confirm the result with a focused test.

No direct step prerequisite. Verify locally with fakes.

Inspect · app/Clients/Depot.php:23 App\\Clients\\Depot::ship

### REQ-REQ-C687B665D6 · investigation

POST /shipments request · The candidate request has an unverified entry or branch.

Verify the call path before assessing request mapping.

Test coverage · Compare the validator and captured body with each schema constraint, including invalid input. Record any paths bypassing validation.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-RESP-C567CD3376 · investigation

POST /shipments responses · POST /shipments has no verified call path. Absence cannot be inferred here. Check the documented outcomes 202.

POST /shipments: Verify distinct handling for HTTP 202 Accepted.

Runtime behavior · Capture each documented result, exception and before/after state. Close when no failure is persisted as success.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-EPAUTH-0B6B0FB6CB · investigation

POST /shipments auth · The contract references OAuth2. A header alone cannot establish token acquisition, refresh, scope or correct injection on each request.

Trace the configured grant and scopes. Fake an expired token and verify refresh and replay safety without exposing credentials.

Static evidence · Trace the cited source and confirm the result with a focused test.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-EP-50147DBC52 · investigation

GET /stock · Found a candidate for GET /stock on an unverified call path.

Trace this call from an entry point and verify any branch conditions.

Static evidence · Trace the cited source and confirm the result with a focused test.

No direct step prerequisite. Verify locally with fakes.

Inspect · app/Clients/Depot.php:29 App\\Clients\\Depot::stock

### REQ-PARAM-5F04394754 · investigation

GET /stock X-Warehouse · The candidate request has an unverified entry or branch.

GET /stock: Confirm the entry point, consuming request and destination, then verify the source and outbound propagation of X-Warehouse.

Static evidence · Trace the cited source and confirm the result with a focused test.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-PARAM-355E0C3A74 · investigation

GET /stock cursor · GET /stock has no verified call path. Absence cannot be inferred here.

Establish the operation and caller before proposing dependent changes.

Dynamic parameter · Inspect the value source and capture the actual URL with valid, empty and reserved-character inputs. Confirm encoding and guards.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-ERRBODY-0BC8C3F3AE · investigation

GET /stock 429 application/json · GET /stock has no verified call path. Absence cannot be inferred here.

Establish the operation and caller before proposing dependent changes.

Error parsing · Compare a conforming and malformed error with a fake. Record what reaches the caller and reload the record. Close when parsing and the persisted failure outcome are established.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-RESP-AA047C8B57 · investigation

GET /stock responses · GET /stock has no verified call path. Absence cannot be inferred here. Check the documented outcomes 200, 429.

GET /stock: Verify distinct handling for HTTP 200 Inventory page; HTTP 429 Respect Retry-After.

Runtime behavior · Capture each documented result, exception and before/after state. Close when no failure is persisted as success.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-EPAUTH-90C46FF199 · investigation

GET /stock auth · The contract references OAuth2. A header alone cannot establish token acquisition, refresh, scope or correct injection on each request.

Trace the configured grant and scopes. Fake an expired token and verify refresh and replay safety without exposing credentials.

Static evidence · Trace the cited source and confirm the result with a focused test.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-EP-6B41028ABD · investigation

GET /suppliers/{id} · Found a candidate for GET /suppliers/{\*} on an unverified call path.

Trace this call from an entry point and verify any branch conditions.

Static evidence · Trace the cited source and confirm the result with a focused test.

No direct step prerequisite. Verify locally with fakes.

Inspect · app/Clients/Depot.php:34 App\\Clients\\Depot::supplier

### REQ-PARAM-093C2DC127 · investigation

GET /suppliers/{id} id · GET /suppliers/{id} has no verified call path. Absence cannot be inferred here.

Establish the operation and caller before proposing dependent changes.

Dynamic parameter · Inspect the value source and capture the actual URL with valid, empty and reserved-character inputs. Confirm encoding and guards.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-RESP-D2527C0FAB · investigation

GET /suppliers/{id} responses · GET /suppliers/{id} has no verified call path. Absence cannot be inferred here. Check the documented outcomes 200.

GET /suppliers/{id}: Verify distinct handling for HTTP 200 Supplier.

Runtime behavior · Capture each documented result, exception and before/after state. Close when no failure is persisted as success.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-EPAUTH-B8F6366176 · investigation

GET /suppliers/{id} auth · The contract references OAuth2. A header alone cannot establish token acquisition, refresh, scope or correct injection on each request.

Trace the configured grant and scopes. Fake an expired token and verify refresh and replay safety without exposing credentials.

Static evidence · Trace the cited source and confirm the result with a focused test.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-EP-F59FEAE7DE · investigation

POST /suppliers · Found a candidate for POST /suppliers on an unverified call path.

Trace this call from an entry point and verify any branch conditions.

Static evidence · Trace the cited source and confirm the result with a focused test.

No direct step prerequisite. Verify locally with fakes.

Inspect · app/Clients/Depot.php:38 App\\Clients\\Depot::onboard

### REQ-REQ-B1EDE9B664 · investigation

POST /suppliers request · The candidate request has an unverified entry or branch.

Verify the call path before assessing request mapping.

Test coverage · Compare the validator and captured body with each schema constraint, including invalid input. Record any paths bypassing validation.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-RESP-7B1A8BE4FB · investigation

POST /suppliers responses · POST /suppliers has no verified call path. Absence cannot be inferred here. Check the documented outcomes 201.

POST /suppliers: Verify distinct handling for HTTP 201 Created.

Runtime behavior · Capture each documented result, exception and before/after state. Close when no failure is persisted as success.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-EPAUTH-5804B027B8 · investigation

POST /suppliers auth · The contract references OAuth2. A header alone cannot establish token acquisition, refresh, scope or correct injection on each request.

Trace the configured grant and scopes. Fake an expired token and verify refresh and replay safety without exposing credentials.

Static evidence · Trace the cited source and confirm the result with a focused test.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-EP-A9BCE26694 · investigation

POST /orders/{id}/cancel · No matching PHP implementation evidence found for endpoint POST /orders/{\*}/cancel across clean AST coverage.

Trace POST /orders/{id}/cancel to its outbound call. Verify the receiver, effective HTTP method, target, and source file, location and PHP method or helper.

Static evidence · Trace the cited source and confirm the result with a focused test.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-PARAM-7C4CCCFC9B · investigation

POST /orders/{id}/cancel id · No matching PHP implementation evidence found for request\_parameter requirement 'POST /orders/{id}/cancel id' across clean AST coverage.

Trace POST /orders/{id}/cancel to its outbound call. Verify the receiver, effective HTTP method, target, and source file, location and PHP method or helper.

Dynamic parameter · Inspect the value source and capture the actual URL with valid, empty and reserved-character inputs. Confirm encoding and guards.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-RESP-7E0A0920D0 · investigation

POST /orders/{id}/cancel responses · No matching PHP implementation evidence found for response handling for POST /orders/{\*}/cancel across clean AST coverage.

POST /orders/{id}/cancel: Verify distinct handling for HTTP 200 Cancelled.

Runtime behavior · Capture each documented result, exception and before/after state. Close when no failure is persisted as success.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-EPAUTH-F9F22D3ADC · investigation

POST /orders/{id}/cancel auth · The contract references OAuth2. A header alone cannot establish token acquisition, refresh, scope or correct injection on each request.

Trace the configured grant and scopes. Fake an expired token and verify refresh and replay safety without exposing credentials.

Static evidence · Trace the cited source and confirm the result with a focused test.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-EP-07C3E67DB1 · investigation

POST /returns · Found name-similar PHP class(es) without an observed POST /returns route or HTTP call; refusing to claim implementation from naming alone.

Inspect candidate classes and wire explicit POST /returns endpoint logic.

Static evidence · Trace the cited source and confirm the result with a focused test.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-REQ-58EEACAA63 · investigation

POST /returns request · POST /returns has no verified call path. Absence cannot be inferred here.

Establish the operation and caller before proposing dependent changes.

Test coverage · Compare the validator and captured body with each schema constraint, including invalid input. Record any paths bypassing validation.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-RESP-CEE85B1CCE · investigation

POST /returns responses · POST /returns has no verified call path. Absence cannot be inferred here. Check the documented outcomes 200.

POST /returns: Verify distinct handling for HTTP 200 Received.

Runtime behavior · Capture each documented result, exception and before/after state. Close when no failure is persisted as success.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-EPAUTH-80E2D1C972 · investigation

POST /returns auth · The contract references OAuth2. A header alone cannot establish token acquisition, refresh, scope or correct injection on each request.

Trace the configured grant and scopes. Fake an expired token and verify refresh and replay safety without exposing credentials.

Static evidence · Trace the cited source and confirm the result with a focused test.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.

### REQ-CON-16F0C50FDF · investigation

callback · Callback documented. Handler wiring and delivery guarantees unknown.

Locate the inbound route and verify authentication and event identity. Replay duplicate deliveries and assert one committed side effect. Test rollback and redelivery after failure before proposing edits.

Static evidence · Trace the cited source and confirm the result with a focused test.

No direct step prerequisite. Verify locally with fakes.

Inspect · See the matching Gap Analysis evidence or ask the provider.
