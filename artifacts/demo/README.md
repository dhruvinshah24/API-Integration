# Phase 4 End-to-End Demo Recording (`artifacts/demo`)

- **Video File:** `phase4-full-workflow-demo.webm`
- **Format / Codec:** WebM (`VP9` / `libvpx-vp9`), `1280x800`, `25 fps`
- **Duration:** `00:01:13.52` (73.52 seconds)
- **File Size:** `14,426,784` bytes (~13.76 MiB)
- **Environment Disclosure:** Recorded live in headless Chromium (Playwright) against local FastAPI (`127.0.0.1:8000`), PostgreSQL 16, `ExecutionWorker` with ephemeral `--network=none` Docker PHP AST container (`iap-php-ast-parser:1.0.0`), Vite (`127.0.0.1:5173`), and offline `MockAIProvider` (`mock-planner-v1`). Zero external AI calls, zero plaintext credentials displayed.

## Recording Sequence Outline

1. **Step 1 (Login & Overview):** Developer authentication on `/login` -> `Workspace Overview` (`dev-workspace`, `API Health: ok`).
2. **Step 2 (Case Creation):** Create `Payments API Integration Demo` (`Stage 1 / 10` intake).
3. **Step 3 (Documentation & Unified ServiceSpec):** Upload `demo/manual-e2e/payments-api-openapi.yaml` -> Run Documentation Analysis -> inspect `Acme Payments Gateway API` (`5` endpoints, `BearerAuth`, headers, error formats).
4. **Step 4 (PHP Repository & CapabilityMap):** Upload `demo/manual-e2e/sample-php-application.zip` -> Run PHP AST Analysis -> verify `laravel` framework detection, routes, controllers, `Payment` model, outbound HTTP client, and auth guards.
5. **Step 5 (Deterministic GapMatrix):** Run Gap Analysis -> verify `GapMatrix v1` summary counts (`26` requirements: `4` already implemented, `8` partially implemented, `1` missing, `1` conflicting, `12` requires investigation) and expand rule/evidence panels.
6. **Step 6 (IntegrationPlan Generation):** Generate plan (`MockAIProvider`) -> review 15 structured sections, `10` dependency steps (`STEP-01`..`STEP-10`), blocking open question `Q-01`, and advisory complexity disclaimer.
7. **Step 7 (Human Review & Approval):** Submit `Plan v1` for review (`awaiting approval`) -> record approval decision -> inspect `approved`, `Applicable to current inputs`, `Self-approved (same user)` badge, immutable ledger, and `Overview -> Plan v1 Approved`.
8. **Step 8 (Stale Invalidation Demo):** On a separate secondary verification case (`Payments API Stale Verification Demo`), upload `demo/manual-e2e/payments-api-update.md` after plan approval -> verify **`Plan v1 is STALE`** and historical approval becomes **`Not applicable to current inputs`**.
