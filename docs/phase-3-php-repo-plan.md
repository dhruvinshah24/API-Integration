# Phase 3 — PHP Repository Intelligence: Architecture & Implementation Plan

**Status:** Milestone 3.1 Completed; Proceeding with Milestone 3.2 (3.3–3.4 Pending)

**Branch:** `feature/phase-2-doc-ingestion` (Worktree: `integration-automation-platform-phase2`)

**Scope:** Target PHP Codebase Ingestion (`ZIP`), Restricted `nikic/php-parser` Static Analysis, Language-Neutral `CapabilityMap`, Generic PHP First (`3.1–3.3`) + Framework Adapters (`3.4`)
**Strict Boundaries:** Platform backend remains **Python 3.12 + FastAPI**; target repositories analysed by the platform are **PHP codebases**. Documentation analysis (`ServiceSpec`) and repository analysis (`CapabilityMap`) run as independent pipelines (`Gap Analysis` requires both).

---

## 1. Phase 3 Architecture Proposal

Phase 3 reuses the existing Python 3.12 + FastAPI modular monolith (`backend/app`), PostgreSQL 16 dual-role database (`iap_migrator` + `iap_app`), root-jailed `StorageService`, idempotent `JobService`, `ExecutionWorker` (`SELECT ... FOR UPDATE SKIP LOCKED` + leases + heartbeats), and append-only `AuditService`.

Rather than executing PHP natively inside the Python web/worker runtime or standing up a persistent PHP microservice, Phase 3 treats uploaded target repositories as untrusted static artifacts and runs a short-lived, pinned **ephemeral PHP AST parser container** (`php:8.3-cli-alpine` + verified `nikic/php-parser` v5.x PHAR/locked vendor) invoked on demand by the trusted `ExecutionWorker`.

```text
[ Developer / Admin ]
       |
       |  1. POST /api/v1/integrations/{case_id}/repository (multipart ZIP)
       v
+----------------------------------------------------------------------+
| FastAPI API (Python 3.12)                                            |
| - JWT + Workspace RBAC (`admin`, `developer`)                        |
| - Bounded Stream Upload + ZIP Preflight (magic, counts, paths, size) |
| - StorageService (`workspaces/{ws_id}/repos/{sha256}.zip`)           |
| - DB: `repository_sources` row + `audit_events` (`repo.uploaded`)    |
+----------------------------------------------------------------------+
       |
       |  2. POST /api/v1/integrations/{case_id}/analyse-repo (+ Idempotency-Key)
       v
+----------------------------------------------------------------------+
| ExecutionWorker (`job_type = "analyse_repo"`, `AnalyseRepoHandler`)  |
| - Claims job via `FOR UPDATE SKIP LOCKED`, renews heartbeats         |
| - Safe ZIP extraction -> canonical temp snapshot dir                 |
|   (excludes `.env*`, keys, secrets, `.git`, `vendor/`, tests opt.)   |
| - Reads `composer.json` safely as static JSON (no Composer execution)|
| - Spawns ephemeral restricted Docker parser (`--network=none`, `:ro`) |
+----------------------------------------------------------------------+
       |
       |  3. Read-only mount `/workspace/repo:ro` -> JSON over stdout
       v
+----------------------------------------------------------------------+
| Ephemeral Restricted Container (`iap-php-ast-parser:<pinned-tag>`)   |
| - Non-root UID/GID (`65532`), `--cap-drop=ALL`, `--read-only` rootfs |
| - `--network=none`, `--pids-limit=64`, `--memory=256m`, `--cpus=0.5` |
| - Runs `nikic/php-parser` over `*.php` ONLY (NEVER executes target)  |
| - Emits bounded deterministic JSON AST summary (`nodes`, `symbols`)  |
+----------------------------------------------------------------------+
       |
       |  4. Strict Pydantic validation in Python (`PhpParserRawOutput`)
       v
+----------------------------------------------------------------------+
| Python Analysis Normalizer (`backend/app/services/analysis/`)        |
| - Framework evidence detection (Generic PHP first + optional adapter)|
| - Builds language-neutral `CapabilityMap` with provenance & certainty|
| - Persists `capability_maps` (versioned JSONB) + `repo_files` stats  |
| - Transitions case `spec_ready -> repo_analysed` + `audit_events`    |
+----------------------------------------------------------------------+
```

### Key Reuse Decisions
- **Storage:** Reuse `StorageService` (`backend/app/services/storage/service.py`) canonical root-jail & symlink checks rather than writing a second file store.
- **Jobs & Idempotency:** Reuse `JobService.create_job_idempotent` with new `JobType.ANALYSE_REPO = "analyse_repo"` (no `jobs` table DDL change needed because `job_type` is `String(64)`).
- **Worker & Leases:** Register `AnalyseRepoHandler` in `build_default_registry` (`backend/app/worker/runner.py`) using existing `JobExecutionContext` abort/progress checks and `PermanentJobError` vs `TransientJobError` retry handling.
- **Audit & RBAC:** Reuse `require_developer_or_admin`, `get_current_actor`, case workspace ownership checks, and `AuditService`.
- **No Unnecessary Services:** No standalone always-on PHP daemon, Redis queue, or microservices.

---

## 2. CapabilityMap Schema Proposal (Language-Neutral, Evidence-Backed)

### Core Certainty & Evidence Taxonomy
Every extracted capability carries:
- `implementation_status`: `"explicitly_implemented"` | `"partially_implemented"` | `"inferred"` | `"unknown"`
- `confidence`: `"documented"` (verified deterministic AST/config structure) | `"inferred"` (heuristic convention or unresolved dynamic expression) | `"unknown"`
- `evidence: list[CodeEvidenceRef]`:
  - `repo_source_id: str`
  - `file_path: str` (workspace-relative POSIX path, e.g. `"src/Controller/OrderController.php"`)
  - `line_start: int` (`>= 1`)
  - `line_end: int` (`>= line_start`)
  - `symbol_name: str | None` (e.g. `"App\\Controller\\OrderController::store"`)
  - `extraction_method: Literal["php_ast", "composer_manifest", "route_config_ast", "framework_adapter_laravel", "framework_adapter_symfony"]`
  - `confidence: FactConfidence` (`"documented" | "inferred" | "unknown"`)
  - `excerpt: str | None` (redacted snippet `<= 300` chars)

Notice the strict accuracy invariant: **never mark a capability `"explicitly_implemented"` solely because of a class or method name** (e.g. an empty `class BillingClient {}` is `"inferred"` or `"partially_implemented"` unless concrete HTTP calls/routes/logic are observed in the AST!).

### Proposed Pydantic Schema Structure
Top-level `CapabilityMap` (`extra="forbid"`):
- `schema_version: str = "1.0"`
- `repo_source_id: str`
- `snapshot_hash: str` (SHA-256 of raw archive / analyzed file tree)
- `commit_sha: str | None` (synthetic snapshot digest for ZIP, Git SHA for future Git support)
- `framework_detection: FrameworkDetectionSummary`
  - `primary_framework: str` (`"generic_php"`, `"laravel"`, `"symfony"`, `"slim"`, `"laminas"`, `"unknown"`)
  - `php_version_constraint: str | None` (from `composer.json` `"require.php"`)
  - `detected_frameworks: list[DetectedFrameworkRecord]` (`name`, `version_constraint`, `confidence`, `evidence`)
  - `composer_packages: list[ComposerPackageRef]` (`name`, `version_constraint`, `section`: `"require" | "require-dev"`)
- `coverage: AnalysisCoverageSummary`
  - `total_files_in_archive: int`
  - `analyzed_php_files: int`
  - `excluded_files_count: int`
  - `syntax_error_files: list[SkippedFileRecord]` (`file_path`, `reason`)
  - `unresolved_dynamic_constructs: list[DynamicConstructRecord]` (`file_path`, `line`, `kind`, `reason`)
  - `limitations: list[str]`
- `routes: list[CodeRouteCapability]` (`method`, `path`, `is_dynamic_path`, `handler_symbol`, `middleware`, `auth_guards`, `request_params`, `response_statuses`, `implementation_status`, `confidence`, `evidence`)
- `controllers: list[ControllerCapability]` (`class_fqn`, `file_path`, `methods`, `dependencies`, `implementation_status`, `evidence`)
- `services: list[ServiceCapability]` (`class_fqn`, `injected_dependencies`, `public_methods`, `implementation_status`, `evidence`)
- `persistence_models: list[PersistenceCapability]` (`entity_name`, `table_or_collection`, `persistence_style`: `"eloquent" | "doctrine" | "pdo" | "mysqli" | "custom"`, `columns_or_fields`, `implementation_status`, `evidence`)
- `external_http_clients: list[ExternalHttpCallCapability]` (`client_library`: `"guzzle" | "symfony_http_client" | "curl" | "laravel_http" | "psr18" | "unknown"`, `http_method`, `target_url_or_expr`, `is_dynamic_target`, `caller_symbol`, `auth_header_hints`, `implementation_status`, `evidence`)
- `auth_and_middleware: list[AuthMiddlewareCapability]` (`kind`: `"bearer" | "api_key" | "basic" | "session" | "oauth2" | "hmac" | "custom"`, `name`, `header_or_mechanism`, `enforcement_scope`, `implementation_status`, `evidence`)
- `validation_rules: list[ValidationCapability]` (`target_symbol`, `rules_by_field`, `implementation_status`, `evidence`)
- `responses_and_errors: list[ResponseErrorCapability]` (`handler_symbol`, `status_codes`, `content_types`, `error_payload_keys`, `implementation_status`, `evidence`)
- `config_references: list[ConfigReferenceCapability]` (`config_key`, `source_file`, `access_pattern`: `"getenv" | "$_ENV" | "config()" | "env()" | "define"`, `implementation_status`, `evidence`)
- `relationships: list[ComponentRelationship]` (`source_symbol`, `relation`: `"routes_to" | "injects" | "calls" | "persists" | "protected_by"`, `target_symbol`, `evidence`)
- `analysis_warnings: list[str]`

### Example `CapabilityMap` JSON Fragment
```json
{
  "schema_version": "1.0",
  "repo_source_id": "550e8400-e29b-41d4-a716-446655440000",
  "snapshot_hash": "a3f1...9b02",
  "commit_sha": "a3f1...9b02",
  "framework_detection": {
    "primary_framework": "generic_php",
    "php_version_constraint": "^8.2",
    "detected_frameworks": [
      {
        "name": "slim/slim",
        "version_constraint": "^4.12",
        "confidence": "documented",
        "evidence": [
          {
            "repo_source_id": "550e8400-e29b-41d4-a716-446655440000",
            "file_path": "composer.json",
            "line_start": 4,
            "line_end": 7,
            "symbol_name": "slim/slim",
            "extraction_method": "composer_manifest",
            "confidence": "documented",
            "excerpt": "\"slim/slim\": \"^4.12\""
          }
        ]
      }
    ]
  },
  "routes": [
    {
      "method": "POST",
      "path": "/api/orders",
      "is_dynamic_path": false,
      "handler_symbol": "App\\Controller\\OrderController::create",
      "middleware": ["App\\Middleware\\AuthMiddleware"],
      "auth_guards": ["BearerAuth"],
      "request_params": ["customer_id", "amount_cents"],
      "response_statuses": ["201", "422"],
      "implementation_status": "explicitly_implemented",
      "confidence": "documented",
      "evidence": [
        {
          "repo_source_id": "550e8400-e29b-41d4-a716-446655440000",
          "file_path": "public/index.php",
          "line_start": 18,
          "line_end": 20,
          "symbol_name": null,
          "extraction_method": "php_ast",
          "confidence": "documented",
          "excerpt": "$app->post('/api/orders', [OrderController::class, 'create']);"
        }
      ]
    }
  ],
  "external_http_clients": [
    {
      "client_library": "guzzle",
      "http_method": "POST",
      "target_url_or_expr": "$this->baseUrl . '/v1/charges'",
      "is_dynamic_target": true,
      "caller_symbol": "App\\Service\\BillingGateway::charge",
      "auth_header_hints": ["Authorization"],
      "implementation_status": "inferred",
      "evidence": [
        {
          "repo_source_id": "550e8400-e29b-41d4-a716-446655440000",
          "file_path": "src/Service/BillingGateway.php",
          "line_start": 34,
          "line_end": 42,
          "symbol_name": "App\\Service\\BillingGateway::charge",
          "extraction_method": "php_ast",
          "confidence": "inferred",
          "excerpt": "$this->http->request('POST', $this->baseUrl . '/v1/charges', ...)"
        }
      ]
    }
  ]
}
```

---

## 3. PHP Parser Integration Design (`nikic/php-parser`)

### Packaging & Pinned Integrity
- Build a minimal project image defined under `docker/php-ast-parser/` (`Dockerfile`, `composer.json`, `composer.lock`, `bin/parse_repo.php`):
  - Base image: `php:8.3-cli-alpine` (explicit digest or pinned minor tag + minimal runtime).
  - Install `nikic/php-parser` pinned to an exact version in `composer.json` + `composer.lock` at **image build time** (MIT/BSD-3-Clause licensed: `nikic/php-parser` is BSD-3-Clause). Run `composer install --no-dev --no-scripts --no-interaction --prefer-dist` during image build ONLY — never at runtime on user repositories!
  - Dedicated entrypoint script `bin/parse_repo.php` is **read-only rootfs** owned by root, executed as non-root `nobody`/`65532`.

### Container Execution Security Boundary
When `AnalyseRepoHandler` spawns `docker run --rm ...`:
- `--network=none`: Zero egress or host-bridge networking.
- `--read-only`: Immutable container filesystem; optional tiny `--tmpfs /tmp:rw,noexec,nosuid,size=16m` (no execution from tmpfs).
- `--user 65532:65532` (unprivileged non-root UID/GID).
- `--cap-drop=ALL` and `--security-opt=no-new-privileges:true`.
- `--memory=256m`, `--memory-swap=256m`, `--cpus=0.5`, `--pids-limit=32`.
- `--mount type=bind,src=<canonical_sanitized_snapshot>,dst=/repo,readonly` (only safe `.php` files extracted after ZIP security checks and secret exclusion).
- **Hard Python subprocess wall-clock timeout & streaming bounded output:** `DockerPhpAstRunner` spawns `subprocess.Popen(..., stdin=DEVNULL, stdout=PIPE, stderr=PIPE, shell=False)` (never `capture_output=True`) with concurrent chunked stdout/stderr reader threads capping memory while the container runs (`max_ast_output_bytes`, `max_ast_stderr_bytes`). Exceeding either stream limit or wall-clock `repo_parse_timeout_seconds` triggers immediate `docker kill <name>` + `proc.kill()` + temp snapshot removal in `finally` (output-limit violation maps to `PermanentJobError`; container timeouts/daemon unavailability map to `TransientJobError`).
- **Reproducible versions & target PHP compatibility:** Container PHP `8.3` runtime and pinned `nikic/php-parser` (`v5.x`) versions are locked in `docker/php-ast-parser/` (`composer.json` + `composer.lock`) independently of the uploaded repository's declared `"require.php"` constraint. Python statically resolves `"require.php"` / `"config.platform.php"` from `composer.json` and configures `nikic/php-parser` via `PhpVersion::fromComponents(...)` (falling back to `createForNewestSupportedVersion()` with explicit `coverage.limitations` notes when missing, ambiguous, unsupported, or when newer syntax succeeds cleanly under newest PHP instead of misclassifying valid code).
- **Secret redaction in AST & CapabilityMap evidence:** Neither `parse_repo.php` nor `CapabilityMap` stores full PHP source code. Extracted snippets and config/DSN/auth arguments pass through secret-redaction patterns (API keys, Bearer tokens, passwords, private keys, DB DSN credentials, inline secrets) while preserving relative file paths, symbol names, config key names, and line ranges.
- **NO `/var/run/docker.sock` inside the parser container.** (Only the trusted host `ExecutionWorker` triggers `docker run` using strict argument lists — never shell interpolation.)
- **Environment Variable Hygiene (`php.ini` + `-d`):** Run `php -d open_basedir=/repo:/app/bin -d memory_limit=192M -d max_execution_time=55 /app/bin/parse_repo.php /repo`. Target PHP files are parsed strictly with `ParserFactory::createForHostVersion()->parse($code)` into AST tokens in memory — **`eval`, `include`, `require`, `shell_exec`, `Reflection` loading target files are NEVER called!**

### Deterministic JSON AST Contract (`parse_repo.php` stdout)
- Python sets a bounded stdout ceiling (`max_ast_output_bytes`, e.g., `20_000_000`) and parses stdout via strict Pydantic model `PhpAstScannerResult` (`extra="forbid"`).
- `parse_repo.php` iterates files sorted deterministically by relative POSIX path and emits one JSON document:
  - `parser_version`, `nikic_version`
  - `files`: per-file `relative_path`, `namespace`, `use_imports`, `parse_errors`, `attributes`, `classes` (`name`, `fqn`, `extends`, `implements`, `properties`, `methods` with params, return type, visibility, start/end lines, docblock summary, AST call sites, array/route/DB/HTTP/config/auth/validation signals), `top_level_functions`, `top_level_calls`, `config_keys`.
- Any file with a `PhpParser\Error` syntax error is recorded in `parse_errors` cleanly without aborting the entire repo scan (unless > configured malformed ratio or total parse failure).

---

## 4. ZIP Security Model & Repository Ingestion Pipeline

### Intake Validation & Storage (`POST /api/v1/integrations/{case_id}/repository`)
1. Stream upload bytes bounded by `max_repo_upload_bytes` (e.g., `25_000_000` bytes / ~25 MiB compressed). Verify ZIP magic signature (`PK\x03\x04` or empty archive `PK\x05\x06`) and parse central directory safely with Python `zipfile.ZipFile` before persisting.
2. **ZIP Security & Anti-Bomb Rules (enforced BOTH at preflight AND extraction in worker):**
   - **ZIP Slip / Path Traversal (POSIX & Windows):** Normalize `/` and `\` segments and reject entries containing `..` (e.g. `..\..\etc\passwd`), null bytes `\x00`, leading `/`, leading `\\` UNC paths, or Windows drive-letter prefixes (`C:\...`, `D:/...`); assert canonical `dest.resolve(strict=False).is_relative_to(extract_root.resolve())`.
   - **Duplicate & Collision Guards:** Reject duplicate normalized archive paths and case-insensitive path collisions (e.g. `src/Order.php` and `src/order.php`).
   - **Symlink & Special File Rejection:** Inspect `ZipInfo.external_attr`: reject any POSIX symlink (`stat.S_ISLNK`), FIFO, character/block device, socket, or non-regular entry (`mode != 0 and not is_dir() and not S_ISREG(mode)`), and verify parent directories are never symlinks.
   - **Malformed & Encrypted Entries:** Reject corrupted ZIP headers/CRCs (`BadZipFile`, `zlib.error`, `EOFError`) and encrypted entries (`flag_bits & 0x1`).
   - **Independent Compressed & Streamed Decompressed Limits:** Enforce `max_repo_upload_bytes` (compressed) independently from `max_repo_single_file_bytes` and `max_repo_total_uncompressed_bytes` using **actual streamed chunk reads** (never trusting spoofed `ZipInfo.file_size` headers alone), plus `max_repo_archive_entries` and `max_repo_extracted_files` caps.
   - **Configurable Limits & Safe Evidence Paths:** All upload/extraction bounds are configurable in `Settings` and sanitized POSIX relative paths are preserved for `CapabilityMap` evidence.
   - **Directory Depth Limit:** `max_repo_dir_depth = 16` segments.
3. **Exclusion Policy (Applied BEFORE writing to parser workspace):**
   - **Secrets & Env Files (Never Extracted or Stored in Workspace Snapshot):** `.env`, `.env.*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks`, `id_rsa*`, `id_ed25519*`, `*credentials*.json`, `*secrets*.yml`, `.npmrc`, `.pypirc`, `auth.json` (Composer auth tokens). Record count & excluded relative filenames (without contents!) in coverage audit metadata.
   - **Vendor / Build / Irrelevant Directories:** `.git/`, `vendor/`, `node_modules/`, `storage/logs/`, `bootstrap/cache/`, `.idea/`, `.vscode/`.
   - **Non-Text Binaries:** Images, archives inside ZIP, `.phar`, `.so`, `.dll`, `.exe`, compiled artifacts excluded cleanly from parser mount.
   - **Allowed Safe Extracts for Analysis:** `*.php`, `composer.json`, `composer.lock` (top-level/subpackage manifests only), `.htaccess`, framework route/config YAML/XML/JSON (`routes/*.php`, `config/*.php`, `config/*.yaml`) bounded by size limits.
4. **Never Execute PHP / Composer:** No `composer install`, no `composer dump-autoload`, no Composer scripts (`post-install-cmd`), no `php -l` outside container!
5. **Future Git Repository Support (Deferred Design Hook):**
   - `RepositorySource.origin_kind` accepts `'zip_upload'` now and reserves `'git_local_sample'` / `'git_remote_https'` (with future shallow `--depth=1` non-hooked clone, SSRF controls, `.git/hooks` ignored). Do NOT implement remote Git cloning in Phase 3.

---

## 5. Extraction & Framework Strategy

### Evidence-Based Framework Detection
1. Inspect `composer.json` (`require` and `require-dev`) + directory layout + AST imports:
   - `"laravel/framework"` or `"laravel/lumen-framework"` + `artisan` / `routes/api.php` -> **`laravel`**
   - `"symfony/framework-bundle"` or `"symfony/routing"` + `config/routes.yaml` / `#[Route(...)]` attributes -> **`symfony`**
   - `"slim/slim"` -> **`slim`**
   - Fallback when none match cleanly (or plain `index.php` + custom router/PSR-7/PDO): **`generic_php`**!
2. **Adapter Pattern (`backend/app/services/analysis/adapters/`):**
   - `BasePhpFrameworkAdapter` protocol implementing `enrich_capabilities(ast_result, manifest) -> FrameworkEnrichment`
   - Milestone 3.2 implements **`GenericPhpAdapter`** first cleanly!
   - Optional lightweight framework adapters (`LaravelAdapter`, `SymfonyAdapter`) plug into the exact same registry for Laravel `Route::*` facades / FormRequests / Eloquent models (`extends Model`) / `Http::post` / Middleware and Symfony `#[Route]` attributes / `Route` annotations / `AbstractController` / Doctrine `#[ORM\Entity]` / `HttpClientInterface`!

### How AST + Manifest + Config Work Together
| Target Capability | AST Signals (`nikic/php-parser`) | Cross-File / Config Needed & Limitations |
| :--- | :--- | :--- |
| **Routes & HTTP Methods** | `$router->get('/x', ...)`, `Route::post(...)`, `#[Route('/x', methods: ['POST'])]`, `switch ($_SERVER['REQUEST_METHOD'])` on `$_SERVER['REQUEST_URI']` | Dynamic path expressions (`$prefix . '/x'`), `Route::apiResource(...)`, middleware route groups, or YAML/XML Symfony route configs require config/group expansion or remain `is_dynamic_path=true`, `inferred`. |
| **Controllers & Handlers** | Classes ending/registered via router callbacks, `[OrderController::class, 'store']`, closure AST bodies, `__invoke()` | String controller mappings `'OrderController@store'` without `use` statements require namespace inference (`App\Http\Controllers\...`) marked `inferred`. |
| **Request Parameters & Validation** | `$request->input('k')`, `$request->query('k')`, `$_GET['k']`, `$_POST['k']`, `json_decode(file_get_contents('php://input'))`, `$request->validate([...])`, `FormRequest::rules()`, Symfony `Assert\*` attributes | External custom Validator service classes may hide rules behind helper methods (`inferred` / unresolved call recorded in coverage). |
| **Auth & Middleware** | `->middleware([...])`, `#[IsGranted(...)]`, reading `$_SERVER['HTTP_AUTHORIZATION']` / `getHeaderLine('Authorization')` / `X-API-Key`, `hash_hmac('sha256', ...)` | Global HTTP middleware kernels (`app/Http/Kernel.php`, `bootstrap/app.php`) or Apache/Nginx `.htaccess` auth sit outside single controller files and need dedicated middleware/config pass. |
| **Services & DI** | Constructor parameter type-hints (`__construct(private BillingClient $billing)`), `new Service(...)`, static calls | Container bindings (`App::bind(Interface::class, Impl::class)`) only resolve statically when binding provider files are present; interface-to-impl stays `inferred` otherwise. |
| **Database Persistence** | `$pdo->prepare('SELECT ...')`, `mysqli_query(...)`, Eloquent `extends Model` (`$table`, `$fillable`), Doctrine `#[ORM\Entity]` / `EntityManager::persist()` | Raw dynamic SQL built across variables keeps exact SQL unknown; AST still records table hints from static SQL string literals when unambiguous. |
| **External HTTP Clients** | Guzzle `$client->request('POST', ...)`, `$client->get(...)`, `Http::withToken(...)->post(...)`, `curl_init(...)` + `curl_setopt($ch, CURLOPT_URL, ...)` | Base URLs read from `getenv('API_URL')` / `config('services.stripe.url')` link AST client calls to `config_references` (`is_dynamic_target=true`, `inferred`) instead of claiming concrete URLs. |
| **Responses & Errors** | `return response()->json(..., 201)`, `new JsonResponse(..., 422)`, `http_response_code(400)`, `throw new HttpException(...)` | Shared custom responder traits/helpers require inter-procedural inspection or fallback to controller return types + warnings. |

---

## 6. Database & API Design Changes

### ORM & Migration (`alembic` revision after `9c2e8a4f1b0d`)
Add **2 clean tables** mirroring our exact Milestone 2.1 `documentation_sources` + `service_specifications` pattern (with `REVOKE ALL FROM PUBLIC` + `GRANT SELECT, INSERT, UPDATE, DELETE TO iap_app`):
1. **`repository_sources`**
   - `id` (`UUID` PK), `case_id` (`UUID` FK `integration_cases.id` CASCADE), `created_by` (`UUID` FK `users.id` RESTRICT)
   - `origin_kind`: `'zip_upload'` (future: `'git_sample'`, `'git_https'`)
   - `original_filename` (`String(255)`), `archive_sha256` (`String(64)`), `byte_size` (`BigInteger`), `storage_rel_path` (`String(500)`)
   - `analysis_status`: `'uploaded' | 'analysing' | 'analysed' | 'failed'`
   - `file_count` (`Integer`), `excluded_files_json` (`JSONB` — list/summary of excluded sensitive/vendor paths only, zero file contents), `coverage_json` (`JSONB`), `error_json` (`JSONB` nullable)
   - `parser_version` (`String(32)`), `created_at` (`DateTime(tz)`)
   - `UniqueConstraint("case_id", "archive_sha256", name="uq_repo_sources_case_sha256")` (enables instant SHA-256 deduplication identical to `documentation_sources`!)
2. **`capability_maps`**
   - `id` (`UUID` PK), `case_id` (`UUID` FK CASCADE), `repository_source_id` (`UUID` FK `repository_sources.id` CASCADE), `created_by_job_id` (`UUID` FK `jobs.id` SET NULL)
   - `version` (`Integer >= 1`), `snapshot_hash` (`String(64)`), `primary_framework` (`String(64)`), `map_json` (`JSONB`), `created_at` (`DateTime(tz)`)
   - `UniqueConstraint("case_id", "version", name="uq_capability_maps_case_version")`
3. **Independent Documentation & Repository Pipelines (`IntegrationCase` Readiness):**
   - `integration_cases.active_commit_sha` (`String(64)`) stores `snapshot_hash` on repo analysis (keeping stale-plan binding ready for Phase 5!).
   - `integration_cases.repo_source_path` (`String(500)`) stores safe internal archive reference while API responses never leak server filesystem paths.
   - Documentation (`DocumentationSource.parse_status` + `ServiceSpecification`) and Repository (`RepositorySource.analysis_status` + `CapabilityMapRecord`) execute independently in **any order**; `POST /analyse-repo` does **not** require `case.status == 'spec_ready'`.
   - Both `AnalyseDocsHandler` and `AnalyseRepoHandler` invoke a shared transactional `reconcile_case_readiness` service locking `IntegrationCase` (`SELECT ... FOR UPDATE`): the case transitions `spec_ready -> repo_analysed` (Stage 4, unlocking future Gap Analysis) **only once both** a valid `ServiceSpecification` and a valid `CapabilityMapRecord` exist, preventing invalid jumps, duplicate transitions, or concurrent worker races in either execution order (docs-first or repo-first).

### API Endpoints (Matching `docs/api-contracts.md`)
All routes under `/api/v1/integrations/{case_id}`, gated by workspace membership & `X-Workspace-Id`:
1. **`POST /api/v1/integrations/{case_id}/repository`** (`developer`, `admin` -> `201 Created`):
   - Upload multipart `.zip` PHP repository archive; preflight ZIP security checks (slip/symlink/bomb/size); store via `StorageService` by SHA-256 (`X-Repository-Deduplicated: true|false`); audit `repo.uploaded` / `repo.upload_deduplicated`.
2. **`GET /api/v1/integrations/{case_id}/repository`** (`viewer`, `developer`, `admin` -> `200 OK`):
   - Inspect uploaded repository metadata, excluded sensitive file counts, syntax warnings, and analysis status.
3. **`POST /api/v1/integrations/{case_id}/analyse-repo`** (`developer`, `admin`, requires `Idempotency-Key` -> `202 Accepted` + `JobResponse`):
   - Verify a `RepositorySource` exists for the case, enforce workflow pre-check (if `spec_ready` required or configurable), enqueue `JobType.ANALYSE_REPO` atomically, audit `job.created`.
4. **`GET /api/v1/integrations/{case_id}/capability-map`** (`viewer`, `developer`, `admin` -> `200 OK`):
   - Return latest or `?version=` versioned `CapabilityMap` with framework detection, capabilities, coverage, and file:line evidence.

*(All heavy extraction & Docker `nikic/php-parser` invocation execute exclusively inside `ExecutionWorker`, NEVER inside FastAPI request handlers!)*

---

## 7. Milestone Breakdown & Recommended Implementation Order

Split Phase 3 into **4 verifiable milestones**:

1. **Milestone 3.1 — Secure ZIP Ingestion, Database, Storage, API & Malicious Archive Tests**
   - `repository_sources` + `capability_maps` Alembic migration + `iap_app` role grants.
   - `StorageService` repository archive storage + hardened `SafeZipInspector` (POSIX & Windows traversal, drive letters, duplicate & case-insensitive path collisions, symlinks/special files, streaming anti-bomb, configurable bounds, `.env`/secret/vendor exclusion).
   - `RepositoryService`, `POST/GET /integrations/{case_id}/repository`, RBAC, deduplication, audit events, and comprehensive malicious-ZIP unit & PostgreSQL integration tests.
2. **Milestone 3.2 — Restricted PHP AST Parser, `GenericPhpAdapter` & `CapabilityMap`** *(Dependencies: 3.1)*
   - `docker/php-ast-parser/` reproducible Dockerfile (`php:8.3-cli-alpine` + locked `nikic/php-parser` BSD-3-Clause), `parse_repo.php` JSON AST CLI, zero-network/non-root/read-only runner (`PhpAstRunner`) with bounded stdout/stderr, host timeout & `docker kill` cleanup.
   - `GenericPhpAdapter` + `CapabilityMap` Pydantic models + `AnalyseRepoHandler` (`JobType.ANALYSE_REPO`) + `POST /analyse-repo` + `GET /capability-map` independent of `spec_ready`.
3. **Milestone 3.3 — Generic PHP Analysis Quality, Synthetic Repos, Evidence Accuracy & Reliability** *(Dependencies: 3.2)*
   - Synthetic generic PHP sample repositories (`samples/`), worker retry/failure/timeout tests (`TransientJobError` vs `PermanentJobError`), syntax error resilience, dynamic route/call `inferred`/`unknown` accuracy validation.
4. **Milestone 3.4 — Laravel & Symfony Framework Adapters** *(Dependencies: 3.3 validated)*
   - Evidence-based `LaravelAdapter` and `SymfonyAdapter` plugged into the verified generic adapter registry without contaminating core AST parsing.

---

## 8. Comprehensive Testing Strategy

Use **controlled synthetic PHP repositories** under `samples/` and test fixtures — never real proprietary repos:
- **ZIP Security Tests (`unit`):** Path traversal (`../../etc/passwd`, `C:\...`), POSIX symlink ZIP entries (`S_IFLNK`), spoofed `ZipInfo.file_size` decompression bombs, excessive file counts, excessive directory nesting, `.env` / `*.pem` / `*.key` / `vendor/` exclusion assertions (zero secrets persisted).
- **Restricted PHP Parser Execution Tests (`unit` + `integration`):** Valid multi-file PHP 8.x AST parsing, invalid PHP syntax recovery (partial `CapabilityMap` + `syntax_error_files`), container resource limits/timeout enforcement (`docker kill` cleanup), and **canary execution proof** (malicious PHP `file_put_contents` / `shell_exec` / `exec` inside target `.php` NEVER runs during AST parsing!).
- **Capability Accuracy & Framework Tests:** Generic plain PHP router + PDO + Guzzle/curl fixture; Laravel fixture (`routes/api.php`, `Controller`, `FormRequest`, `Eloquent`, `Http::post`); Symfony fixture (`#[Route]`, `AbstractController`, `#[IsGranted]`); dynamic/concatenated routes flagged `is_dynamic_path=true` + `"inferred"`; named-only decoy classes (`class StripeClient {}` with empty body) NOT promoted to `"explicitly_implemented"`.
- **PostgreSQL + Worker Pipeline Tests (`integration`):** Upload, SHA-256 deduplication, idempotent `analyse-repo` (`202` + replay), `ExecutionWorker` execution, transient Docker error retry (`TransientJobError`) vs corrupted ZIP permanent failure (`PermanentJobError`), workspace isolation (`404` outsider), RBAC (`403` viewer upload/trigger), workflow transition (`spec_ready -> repo_analysed`), and `audit_events` completeness (`repo.uploaded`, `repo.upload_deduplicated`, `repo.analysed`, `repo.analysis_failed`, `capability_map.generated`, `case.state_transitioned`).

---

## 9. Risks & Mitigations

| Risk | Severity | Mitigation |
| :--- | :--- | :--- |
| **PHP target code execution during analysis** | Critical | Strict AST-only parsing (`ParserFactory` tokenization + AST walk only; no `include`/`require`/`eval`, no `composer install`, no scripts); container runs `--network=none --read-only --cap-drop=ALL --user 65532`. |
| **Container runtime unavailable or slow on dev/CI Windows** | High | Abstract `PhpAstRunner` behind a clean Python interface so fast unit tests can test normalizers deterministically alongside real Docker container tests, and raise `TransientJobError` when Docker daemon transiently fails. |
| **ZIP bombs / spoofed archive headers / symlinks** | High | Streamed byte counter during `zipfile` read (ignoring spoofed headers), explicit `S_IFLNK` mode bit check, canonical `is_relative_to()` check, strict file/depth/size limits. |
| **Over-claiming dynamic PHP frameworks/magic (`__call`, reflection, dynamic routes)** | Medium | Strict certainty classifier (`explicitly_implemented` vs `inferred` vs `unknown`), record `unresolved_dynamic_constructs` in `coverage`, and validate all extracted facts back to `file:line`. |
| **Host Docker CLI latency across many small PHP files** | Medium | Spawn **one** container per repository snapshot (scanning all extracted safe `*.php` files in one pass via single JSON stdout payload) instead of one container per file. |

---

*Awaiting user review and explicit approval before starting Milestone 3.1 implementation.*
