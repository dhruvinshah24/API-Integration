# Phase 3.3 — Extended Generic PHP Analysis Quality and Hardening: Implementation Plan

**Status:** Completed (Milestones 3.3A–3.3E Implemented & Verified)  
**Worktree:** `integration-automation-platform-phase2`  
**Branch:** `feature/phase-2-doc-ingestion`  
**Baseline:** Phase 1 (Platform Foundation), Phase 2 (Documentation Intelligence & Unified `ServiceSpec`), Milestone 3.1 (Hardened ZIP Ingestion), Milestone 3.2 (Restricted `nikic/php-parser` Sandbox, `GenericPhpAdapter`, `CapabilityMap`, Readiness Reconciliation)  
**Out of Scope:** Do not implement Laravel or Symfony framework-specific adapters (`LaravelAdapter` / `SymfonyAdapter` remain Milestone 3.4); do not modify `ServiceSpec` or frontend code; do not introduce target PHP runtime execution or a general symbolic PHP interpreter.

---

## 1. Executive Summary

Milestones 3.1 and 3.2 established a secure, strictly isolated pipeline for ingesting untrusted PHP ZIP archives and converting parsed `nikic/php-parser` AST output into an evidence-backed `CapabilityMap`. Across controlled synthetic fixtures (`samples/php/01..10`), the baseline engine already detects flat router registrations, constructor type-hints, literal PDO/MySQLi calls, simple cURL/Guzzle calls, header checks, built-in validation functions, JSON responses, config references, syntax errors, and PHP version mismatches.

Direct code inspection of `docker/php-ast-parser/bin/parse_repo.php`, `backend/app/services/analysis/adapters/generic_php.py`, `composer_inspector.py`, `redaction.py`, `zip_security.py`, and `ast_runner.py` exposes **significant false positives, false negatives, cross-file linking gaps, and AST record/redaction weaknesses** that limit accuracy on real-world generic PHP applications:

1. **False Positives:** Stub `return null;` methods promote empty classes to `explicitly_implemented`; substring matching (`$approvalService->get()`, `$clientRepo->get()`, `$req->query()` inside any file mentioning `PDO`) fabricates routes, outbound HTTP calls, and dynamic SQL; file-scoped crypto/throw checks promote unrelated auth header reads; custom `$_SERVER['HTTP_X_*']` headers are misclassified as config variables.
2. **False Negatives & Unlinked Context:** Cross-file `[OrderController::class, 'store']` drops `use` namespaces (`OrderController` vs `App\Controller\OrderController`); `group()` prefixes, `map(['GET','POST'], ...)`, PHP 8 attribute routes, inline closures, constant/variable-prefix routes (`$prefix . '/orders'`), and `preg_match` regex routes produce `<dynamic>` or empty capabilities; PSR-18 HTTP (`sendRequest`/`createRequest`), `curl_setopt_array`, same-file SQL string variables (`$sql = 'SELECT ...'; $pdo->prepare($sql)`), `JOIN` tables, PDO/MySQLi bound fields (`columns_or_fields`), `getallheaders()` / session / RBAC guards, `response_statuses`, `error_payload_keys`, traits, interfaces, inheritance, and top-level functions are lost or unlinked.
3. **Budget & Redaction Hardening:** Unbounded `return`/`use` node records consume AST scan budgets; nested `isset($a['x'], $b['y'])` drops `vars[1..]`; bracketed multi-namespace files leak namespace state; container `parse_repo.php` `redactSnippet()` lacks inline header masking and misses hardcoded HMAC secret arguments (`hash_hmac` arg 3), `CURLOPT_USERPWD` inside `all_str_args`, and `mysqli_connect` credentials.

Phase 3.3 addresses these systematically using **bounded intra-file AST context resolution + deterministic cross-file symbol tables** inside the existing Docker parser and Python adapter architecture—keeping uncertain dynamic constructs honestly marked `inferred` or `unknown`.

---

## 2. Current Architecture Assessment

### 2.1 Pipeline & Isolation Boundary (Verified Intact)

- **ZIP Preflight & Safe Snapshot Extraction (`backend/app/services/repository/zip_security.py`):** Enforces magic signature, POSIX/Windows path traversal, drive letters, UNC paths, duplicate & case-insensitive path collisions, POSIX symlinks (`S_IFLNK`), Windows reparse points (`0x0400`), special files, encrypted entries, configurable streamed decompression byte caps, and `.env*` / key / `vendor/` / `.git/` exclusions before touching disk. Currently permits `.php`, `.phtml`, `.inc`, `.yaml`, `.yml`, `.xml`, `composer.json`, `composer.lock`, `.htaccess`, and `config/*.json` / `routes/*.json`.
- **Ephemeral Docker AST Container (`docker/php-ast-parser/` + `backend/app/services/analysis/ast_runner.py`):** Runs `php:8.3-cli-alpine` (pinned digest) + `nikic/php-parser` `5.10.0` with `--network=none --read-only --tmpfs /tmp:rw,noexec,nosuid,size=16m --user 65532:65532 --cap-drop=ALL --security-opt=no-new-privileges:true --memory=256m --cpus=0.5 --pids-limit=32`, `:ro` snapshot bind mount, no `docker.sock`, `open_basedir=/repo:/app`, `disable_functions`, and `run_bounded_subprocess` concurrent chunked pipe readers with immediate `docker kill`.
- **Static Composer Inspector (`backend/app/services/analysis/composer_inspector.py`):** Parses `composer.json` safely as JSON (no Composer execution), resolving `require.php` / `config.platform.php` and Composer dependencies with `CodeEvidenceRef`.
- **Generic Capability Builder (`backend/app/services/analysis/adapters/generic_php.py`):** Two-pass transformation from validated `PhpAstScannerResult` (`capability_map.py`) to versioned `CapabilityMap` (`routes`, `controllers`, `services`, `persistence_models`, `external_http_clients`, `auth_and_middleware`, `validation_rules`, `responses_and_errors`, `config_references`, `relationships`, `coverage`), followed by `reconcile_case_readiness` inside `AnalyseRepoHandler`.

### 2.2 Schema Capabilities Already Defined Yet Under-Populated

Inspection of `backend/app/schemas/capability_map.py` shows several fields already modeled in Pydantic `CapabilityMap` v1.0 that `GenericPhpAdapter` currently leaves empty or unused:
- `CodeRouteCapability.middleware`, `auth_guards`, `request_params`, `response_statuses`
- `PersistenceCapability.columns_or_fields` (never populated)
- `ResponseErrorCapability.error_payload_keys` (never populated)
- `ComponentRelationship.relation == "calls"` (never emitted)
- `CodeExtractionMethod == "config_file"` (never emitted; non-PHP config/route files unzipped by `zip_security.py` are not inspected)

---

## 3. Identified Limitations (False Positives, False Negatives & Edge Cases)

### 3.1 Dynamic Route Declarations, Route Prefixes & Closures
- **False Negatives:**
  - Route groups & prefix chaining (`$router->group('/api/v1', ...)`, `$router->prefix('/v1')->group(...)`) lose prefix context because `FileAstCollector` records isolated `MethodCall` nodes with no lexical group stack.
  - Multi-method registration `$router->map(['GET', 'POST'], '/webhooks', ...)` puts `'array(GET,POST)'` into `first_str_arg` and `'/webhooks'` into `second_str_arg`; `GenericPhpAdapter` checks `arg0.startswith("/")`, turning `/webhooks` into `method="MAP", path="<dynamic>"`.
  - Simple constant / local-variable path assembly (`const API_BASE = '/v1'; $router->get(API_BASE . '/charges', ...)` or `$prefix = '/api/v1'; $router->get($prefix . '/invoices', ...)`) returns `null` from `extractStringLiteral()`, marking deterministic routes as `<dynamic>`.
  - PHP 8 attributes (`#[Route('/orders', methods: ['POST'])]`) lose named arguments in `extractAttributes()` (`$arg->name` dropped) and are ignored by `GenericPhpAdapter`.
  - Regex routing (`samples/php/09-dynamic-routes/routes.php`: `preg_match('#^/tenants/([a-z0-9]+)/status$#', $uri)`) logs `DynamicConstructRecord` only, omitting an `inferred` route entry (`/tenants/{param}/status`).
  - Closure route handlers (`$router->get('/ping', function () { return ...; })`) leave `symbolStack` at parent scope instead of scoping calls/responses to the route.
- **False Positives:**
  - `GenericPhpAdapter::_collect_file_routes` matches any `$obj->get(...)` / `->post(...)` / `->delete(...)` where `obj_expr` contains `"router"`, `"route"`, or `"app"` (e.g., `$this->approvalService->get($id)`, `$applicationConfig->get('env')`, `$this->routeCache->delete($key)`), producing bogus HTTP routes!

### 3.2 Controller & Handler Resolution
- `[OrderController::class, 'index']` (`samples/php/02-static-routes/routes.php`) is summarized by `summarizeCallArgs()` as `'array(OrderController::class,index)'`, stripping the resolved namespace from `use App\Controller\OrderController;`. Thus routes link to `OrderController::index` while `OrderController.php` registers `App\Controller\OrderController`, causing namespace collisions and broken cross-file correlation.
- Invokable classes (`$router->post('/pay', CreateChargeAction::class)`) stop at class FQN without checking whether `__invoke()` exists on that class.
- String controller refs (`'OrderController@store'`) never resolve against declared `App\*\OrderController` candidates (`inferred`).

### 3.3 Dependency Injection & Service Relationships
- Constructors without PHP type hints (`public function __construct($gateway)` relying on `@param PaymentGateway $gateway` or `$this->gateway = $gateway;`) yield empty `dependencies` / `injected_dependencies`.
- Typed properties initialized via setters/factories or direct `new Service()` instantiations inside service methods do not emit `"calls"` or `"injects"` relationships.
- Interface-to-concrete resolution (`OrderService` injects `PaymentGatewayInterface`, implemented by `StripeGateway`) is unlinked (`implements` stored on AST, unused in `relationships`).
- **False Positive (`explicitly_implemented`):** In `generic_php.py:595`, `has_real_behavior = total_body_stmts > 0 and concrete_action_count > 0` counts `return_statements` in `concrete_action_count`. Consequently, `class StubController { public function store() { return null; } }` is flagged `explicitly_implemented` (`documented`)!

### 3.4 Namespaces, Inheritance, Traits, Interfaces & Functions
- `FileAstCollector::leaveNode()` never pops/resets `$this->namespace` on leaving bracketed `Stmt\Namespace_` blocks, allowing namespace/imports from block 1 to bleed into block 2 or global code.
- `GenericPhpAdapter` skips `interface` and `trait` declarations (`if decl.kind != "class": continue`) and ignores top-level `file_ast.functions`, missing behavioral traits (`use AuthGuardTrait;`), inheritance (`class OrderController extends BaseJsonController`), and procedural function entrypoints.
- Aliased `use Foo\Bar as Baz;` imports are not normalized when resolving `new Baz()`, `extends Baz`, `implements Baz`, or parameter/property types.

### 3.5 Authentication & Authorization Patterns
- **False Positive:** `GenericPhpAdapter::_collect_auth_and_middleware` evaluates `has_crypto_verify` and `bool(file_ast.throw_statements)` at **file level** rather than per-method/symbol, wrongly upgrading passive header reads in other methods to `explicitly_implemented`.
- **False Negatives:** Misses `apache_request_headers()` / `getallheaders()`, session auth (`session_start()`, `$_SESSION['user_id']`, `session_regenerate_id()`), `password_verify()`, JWT helpers (`JWT::decode`), custom signature headers (`X-Signature`, `Stripe-Signature`, dynamic `$_SERVER['HTTP_...']`), role/authorization guards (`403` / `AccessDenied`), `http_response_code(401)` + `exit`/`die`, and route group middleware propagation (`auth_guards` on `CodeRouteCapability`).

### 3.6 Request Validation & Input Extraction
- `isset($a['x'], $b['y'])` only inspects `$node->vars[0]`, silently dropping subsequent validated fields (`$b['y']`).
- Nested array keys (`$payload['customer']['email']`) collapse into `{expr:Expr_ArrayDimFetch}` -> fallback `'input'`.
- `empty($rows)` or `isset($this->cache[$k])` on non-request variables triggers false-positive `ValidationCapability` entries.
- Length/type/validator checks (`strlen`, `mb_strlen`, `ctype_*`, `filter_var_array`, `$request->getQueryParams()`, `$request->getParsedBody()`) and mapping validated/superglobal fields into `CodeRouteCapability.request_params` are missing.

### 3.7 PDO, MySQLi & SQL Query Construction
- **False Positive (`dynamic_sql`):** File-level `has_pdo_hint` / `has_mysqli_hint` plus broad object tokens (`"db"`, `"conn"`) plus `"query"`/`"prepare"`/`"exec"` causes `$request->query('page')`, `$cache->exec(...)`, or `$httpClient->prepare(...)` in any file referencing `PDO` to emit bogus `PersistenceCapability` + `dynamic_sql` records!
- **False Negatives:**
  - Multiline/assigned/concatenated SQL (`$sql = 'SELECT * FROM orders ...'; $pdo->prepare($sql)` or `'INSERT INTO ' . $table . ...`) loses both SQL operation and table literal (`mc.first_str_arg` is `None`).
  - `JOIN`ed tables (`FROM orders JOIN payments ON ...`) only extract the first matched table via `re.search`.
  - OOP MySQLi (`$mysqli->prepare(...)`, `$stmt->bind_param(...)`), PDO transactions (`beginTransaction`, `commit`, `rollBack`), `mysqli_connect()`, SQL column parsing (`INSERT INTO tbl (col1, col2)`), and bound parameter keys (`$stmt->execute(['ref' => ...])`, `bindParam(':id', ...)`) are unextracted (`columns_or_fields` remains `[]`).

### 3.8 External HTTP Clients (cURL, Guzzle, PSR-18 & Streams)
- **False Positive:** `looks_http_obj` checks `tok in obj_low` for `("http", "client", "guzzle", "api")` paired with `get`/`post`/`send`, flagging `$redisClient->get('k')`, `$clientRepo->get($id)`, `$serviceContainer->get(...)`, and `$this->apiMapper->postProcess(...)` as outbound HTTP requests!
- **False Negatives:**
  - `_CurlGroup` keys by caller symbol alone, overwriting handles when a method creates `$ch1` and `$ch2`; `curl_setopt_array($ch, [CURLOPT_URL => ...])` fails because `CURLOPT_URL` is a `ConstFetch` key skipped by `extractArrayStringKeys()`; string interpolation `"https://api.example.com/{$id}"` (`Expr\Encapsed`) drops URL context; `CURLOPT_HTTPHEADER` literal headers (`X-API-Key`, `Authorization`) don't extract header hint names cleanly.
  - PSR-18 `$httpClient->sendRequest($request)` + `$requestFactory->createRequest('POST', 'https://...')` is missed (`sendRequest` absent from `_GUZZLE_METHODS`).
  - Guzzle `new Client(['base_uri' => 'https://...'])` + relative path `$client->post('/charges', ['headers' => [...]])` neither correlates `base_uri` nor inspects request `headers` array keys; `file_get_contents('https://...', false, $ctx)` / `stream_context_create` outbound HTTP calls are ignored.

### 3.9 Error Handling & Response Generation
- PSR-7 `$response->withStatus(201)`, `$response->withHeader('Content-Type', 'application/json')`, `header('HTTP/1.1 404 Not Found')`, and `new Response(..., 200)` are ignored for HTTP status/content-type extraction.
- `json_encode(['ok' => false, 'error' => ..., 'code' => ...])` already carries `array_keys`, yet `ResponseErrorCapability.error_payload_keys` is never populated.
- `exit;` / `die()` (`Expr\Exit_`) error exits are uncaptured in AST, and controller response statuses never flow into `CodeRouteCapability.response_statuses`.

### 3.10 Configuration Access & Non-PHP Files
- **False Positive:** `GenericPhpAdapter` filters only 19 hardcoded keys from `$_SERVER`, classifying `$_SERVER['HTTP_X_SIGNATURE']`, `$_SERVER['HTTP_X_REQUEST_ID']`, `$_SERVER['REMOTE_HOST']`, etc. as `ConfigReferenceCapability`.
- **False Negatives:** Dynamic config keys (`getenv($key)`), `ini_get('...')`, class/file constants (`const GATEWAY_URL = 'https://...'`), config PHP arrays (`config/*.php` returning associative arrays), `.htaccess` rewrites/auth directives, and YAML/XML files permitted by `zip_security.py` remain unanalyzed.

### 3.11 PHP Version Compatibility
- `composer_inspector.py`:
  - Composite constraints like `">=8.0 <8.3"` only inspect `matches[0]` (`>=8.0`), resolving to `8.4` and silently ignoring the `<8.3` upper bound.
  - Upper/exact bounds like `<8.2` fall through into `"ambiguous"`.
  - Does not inspect `.php-version` or `composer.lock` `platform.php` fallback metadata.
- `parse_repo.php`:
  - Does not strip UTF-8 BOM or capture short-tag (`<? `) / encoding warnings clearly; cannot surface PHP 8.x deprecations vs hard syntax failures.

### 3.12 Dynamic Constructs, Budget Exhaustion, Determinism & Redaction
- **Record Budget Exhaustion:** Every `return` statement creates a record in `FileAstCollector`, risking premature `DEFAULT_MAX_RECORDS_PER_FILE` (`2000`) / `DEFAULT_MAX_RECORDS_TOTAL` (`50000`) truncation on verbose legacy files before lower classes/calls are visited.
- **Unresolved Dynamic Constructs Missed:** Dynamic variable calls (`$this->$method()`, `$cb()`, `call_user_func(...)`), dynamic instantiations (`new $cls()`), and `include`/`require` expressions are not explicitly logged in `unresolved_dynamic_constructs`.
- **CapabilityMap Noise:** Lack of signature deduplication on routes/persistence/auth/HTTP entries emits duplicate records within a class.
- **Secret Redaction Gaps (`parse_repo.php` & `redaction.py`):**
  - `parse_repo.php::redactSnippet()` lacks `_INLINE_SECRET_RE` (so unquoted `X-API-Key: secret` or `Authorization: CustomSecret` inside strings reaches stdout before Python redaction).
  - Hardcoded 3rd argument secrets in `hash_hmac('sha256', $body, 'hardcoded_secret')`, `mysqli_connect($h, $u, 'db_pass')`, and `curl_setopt($ch, CURLOPT_USERPWD, 'user:pass')` leak into `all_str_args` / `second_str_arg` (`AstFunctionCall`) because `summarizeCallArgs` doesn't index-redact them cleanly.

---

## 4. Detailed Proposed Improvements

Below are **8 prioritized, high-impact improvements** structured cleanly across `parse_repo.php`, `composer_inspector.py`, `redaction.py`, `capability_map.py`, and `generic_php.py`.

---

### Improvement 1 — AST Hardening, Budget Hygiene, Namespace/Closure Scoping & Redaction (`parse_repo.php` + `redaction.py`)

1. **Current Behaviour:** `FileAstCollector` leaves `$this->namespace` set after bracketed `Namespace_`, omits `Closure`/`ArrowFunction` symbols, truncates `isset` to `vars[0]`, loses nested `$a['b']['c']` keys, drops `ConstFetch` array keys (`[CURLOPT_URL => ...]`) and `Named` attribute args, logs every `return` as a budget record, and only redacts `define()`/`new PDO`/`new mysqli` positional args in `summarizeCallArgs()`.
2. **Actual Limitation:** Multi-namespace files corrupt FQNs; route closures lose body attribution; `isset($a['x'], $b['y'])` and `curl_setopt_array` lose arguments; huge functions exhaust AST record caps on trivial `return` nodes; `hash_hmac(..., ..., 'secret')`, `mysqli_connect(..., ..., 'pass')`, `curl_setopt(..., CURLOPT_USERPWD, 'u:p')`, and `X-API-Key: secret` literals can leak into raw `all_str_args`.
3. **Example PHP Code:**
   ```php
   curl_setopt_array($ch, [CURLOPT_URL => 'https://api.example.com/v1', CURLOPT_USERPWD => 'u:s3cr3t']);
   $sig = hash_hmac('sha256', $raw, 'whsec_hardcoded_999');
   if (isset($payload['order_id'], $payload['customer']['email'])) { /* ... */ }
   ```
4. **Expected Improved Behaviour:**
   - Track lexical stack cleanly: reset `$this->namespace` & per-block `$this->useImports` on `leaveNode(Stmt\Namespace_)`; push closure symbol labels (`{closure}@lineN`) for `Expr\Closure` / `Expr\ArrowFunction` so calls inside route/callback closures stay linked to their enclosing line span.
   - Support bounded string/constant resolution in AST collector (`Expr\ConstFetch` class/global constants, `Scalar\Encapsed` -> interpolated template like `"https://.../orders/{$id}"` + `has_dynamic_arg=True`, `Stmt\Const_` / `Stmt\ClassConst` table per file, simple same-file local literal variable assignments `$prefix = '/api'; $sql = 'SELECT ...'`, bounded depth = 1–2 hops, zero loops/eval!).
   - Expand `summarizeCallArgs()` & `extractArrayKeys()`: preserve `ConstFetch` keys (`CURLOPT_URL` -> `'CURLOPT_URL'`), capture all `isset(...)` vars, capture nested array key chains (`$payload['customer']['email']` -> `'customer.email'`), capture `Named` `Arg` & `Attribute` names (`methods: ['POST']`), capture `include`/`require`/`exit`/`die` nodes safely, and aggregate `has_return_statement` / `return_kinds` summary per method/function instead of burning global AST record slots per `return`.
   - Harden `redactSnippet()` + `summarizeCallArgs()` + `redaction.py`: redact arg index >= 2 for `hash_hmac`/`mysqli_connect`, arg index >= 2 when arg 1 matches `CURLOPT_USERPWD`/`CURLOPT_XOAUTH2_BEARER` in `curl_setopt`, inline `X-API-Key: ...` / `X-Auth-Token: ...` / `hash_hmac(..., '...')` inside strings, and sensitive `CURLOPT_HTTPHEADER` entries while keeping header key hints (`Authorization`, `X-API-Key`).
5. **Target Module(s):** `docker/php-ast-parser/bin/parse_repo.php`, `backend/app/schemas/capability_map.py` (additive fields on AST transport DTOs with defaults so existing unit fixtures remain backward-compatible), `backend/app/services/analysis/redaction.py`.
6. **Security & Performance Implications:** Strict AST walk only; zero PHP execution or autoloading; capped constant map (`<= 128` entries/file) & local variable map (`<= 64` entries/scope) keeps memory `O(1)` inside existing 256 MB / 192 MB PHP container limits and reduces total emitted AST JSON size by stopping per-`return` bloat.
7. **Required Regression Tests:** Unit + Docker tests verifying `curl_setopt_array` extraction, `hash_hmac` / `mysqli_connect` / `CURLOPT_USERPWD` / `X-API-Key` redaction across BOTH `Ast*` fields and `CapabilityMap`, bracketed multi-namespace reset, closure symbol attribution, multi-arg `isset`, and non-regression of `canary` execution block.

---

### Improvement 2 — Symbol Table, FQN Resolution, Traits, Interfaces & Inheritance (`generic_php.py`)

1. **Current Behaviour:** `routes.php` emits unresolved `OrderController::store`, `decl.kind != "class"` skips all interfaces and traits, aliases (`use Foo\Bar as Baz`) aren't mapped to FQNs, standalone top-level functions are ignored, and stub methods containing only `return null;` count as `explicitly_implemented`.
2. **Actual Limitation:** Broken cross-file edges (`routes_to`, `injects`), invisible auth/response helpers inherited from base classes or traits, invisible functional entrypoints, and false-positive `explicitly_implemented` classifications on empty/stub classes.
3. **Example PHP Code:**
   ```php
   namespace Api\V1;
   use App\Security\BearerAuthTrait;
   use App\Http\BaseController;
   final class ChargeController extends BaseController {
       use BearerAuthTrait;
       public function __construct(private $gateway) {} // untyped, @var GatewayInterface
   }
   ```
4. **Expected Improved Behaviour:**
   - Build a repository-wide **Symbol Resolver** pass before Capability extraction:
     - Resolve every file's `use_imports` (`alias -> FQN`) and current `namespace` onto controller handler hints (`[OrderController::class, 'index']` -> `App\Controller\OrderController::index`, `CreateAction::class` -> `...::__invoke` when `__invoke` exists), DI dependencies, `extends`, `implements`, and `traits_used`. Record `confidence="documented"` when resolved via exact `use`/same-namespace declaration, `"inferred"` for ambiguous/unimported string names.
     - Propagate inherited/trait signals (methods, auth checks, responses, throws) onto concrete implementing/extending classes with preserved origin `file_path:line` evidence (marking inherited facts accurately without pretending they were re-written inline).
     - Index non-empty `interface` / `trait` metadata cleanly (abstract/interface definitions stay `inferred` / architectural contracts rather than `explicitly_implemented`), extract top-level procedural functions into `services` or route targets when referenced, and extract docblock `@param`/`@var` dependency hints (`confidence="inferred"`).
     - Emit `"calls"` `ComponentRelationship` edges when a method invokes methods on a typed injected property (`$this->orders->createOrder(...)` -> `OrderController::store calls App\Service\OrderService::createOrder`).
     - Tighten controller/service `has_real_behavior`: non-void bare stub `return null;` / `return [];` without any side-effecting call/query/control logic stays `partially_implemented` or `inferred`, NEVER `explicitly_implemented`.
5. **Target Module(s):** `backend/app/services/analysis/adapters/generic_php.py` (new modular helper module `backend/app/services/analysis/symbol_table.py`).
6. **Security & Performance Implications:** Pure Python `O(files + declarations)` dict lookup; zero execution; reduces false confidence prior to Phase 4 Gap Analysis.
7. **Required Regression Tests:** Unit + integration tests for aliased `use`, cross-namespace same-name controllers, trait auth inheritance, `BaseController` response inheritance, interface `implements` relationship, `calls` edge emission, and stub `return null;` anti-false-positive check.

---

### Improvement 3 — Precision Routing Engine: Prefix Groups, `map()`, Attributes & Noise Removal (`parse_repo.php` + `generic_php.py`)

1. **Current Behaviour:** `obj_low` substring match `("router", "route", "app")` flags non-router objects (`$approvalService->get()`), `group()`/`prefix()`/closures lose prefixes, `map(['GET','POST'], '/x', ...)` turns into `MAP <dynamic>`, `preg_match` regex routes produce zero `CodeRouteCapability` items, and `CodeRouteCapability.middleware` / `auth_guards` / `request_params` / `response_statuses` stay empty.
2. **Actual Limitation:** Real PHP micro-routers (FastRoute, Slim-style, custom routers, Switch/Match dispatchers, PHP 8 route attributes) produce missing prefixes, `<dynamic>` routes, false-positive routes, and disconnected handler metadata.
3. **Example PHP Code:**
   ```php
   $router->group('/api/v1', function ($r) {
       $r->map(['GET', 'POST'], '/webhooks', [WebhookController::class, 'handle']);
   });
   $router->get($prefix . '/orders', [OrderController::class, 'index']); // $prefix = '/api/v2'
   $this->approvalService->get($orderId); // Must NOT become GET route!
   ```
4. **Expected Improved Behaviour:**
   - Track lexical route prefix stack inside `parse_repo.php` (for `group('/prefix', Closure)` / `prefix('/v1')->group(...)` patterns) + attribute routes `#[Route('/path', methods: [...])]` cleanly as structured route-registration signals (strictly framework-neutral; full Laravel `Route::apiResource` / Symfony YAML conventions wait for Milestone 3.4).
   - Resolve `map(['GET', 'POST'], '/path', ...)` by expanding methods safely and pulling the literal path from `arg1`.
   - Resolve bounded intra-file string concatenation (`'/api/' . 'v1'`, `$prefix . '/orders'` when `$prefix` has a single deterministic literal assignment in file -> `"documented"` or `"inferred"` with `is_dynamic_path=False`, vs runtime `$version ?? 'v1'` -> stays `is_dynamic_path=True`, `"inferred"`).
   - Convert clear `preg_match('#^/tenants/([^/]+)/status$#', $_SERVER['REQUEST_URI'])` route branches into normalized path patterns (`/tenants/{param_1}/status`) marked `is_dynamic_path=True`, `confidence="inferred"` alongside `DynamicConstructRecord`.
   - Eliminate `$approvalService->get()` false positive by tightening router object matching (segment/identifier matching `router|route|routes|app|fastroute` instead of arbitrary substring `app` in `approval`/`mapper`, plus requiring first arg to look like a route path/group/expression or router variable in `use_imports`/`file`).
   - Enrich each resolved `CodeRouteCapability` by correlating its resolved `handler_symbol`: populate `middleware`, `auth_guards`, `request_params`, and `response_statuses` from per-symbol auth/validation/response extractions!
5. **Target Module(s):** `parse_repo.php`, `capability_map.py`, `generic_php.py`.
6. **Security & Performance Implications:** Bounded lexical depth (`<= 8` nested groups); zero regex ReDoS risk inside Python normalization.
7. **Required Regression Tests:** Router group prefix composition, `map(['GET','POST'], ...)`, `$prefix` concatenation (both literal and uncertain runtime), `preg_match` route normalization, attribute routes, non-router `$approvalService->get()` negative test, and route-to-handler correlation assertions.

---

### Improvement 4 — Symbol-Scoped Auth/Authorization & PHP Auth Patterns (`parse_repo.php` + `generic_php.py`)

1. **Current Behaviour:** Auth verification (`has_crypto_verify`, `throw_statements`) is evaluated file-wide rather than inside the checking symbol; omits `getallheaders()`/`apache_request_headers()`, session checks (`$_SESSION`), RBAC role guards, `password_verify()`, `exit`/`die`, and middleware->route propagation.
2. **Actual Limitation:** False-positive `explicitly_implemented` when unrelated methods in the same file call `hash_equals` or `throw`; misses real session/custom-header/authorization enforcement.
3. **Example PHP Code:**
   ```php
   $headers = array_change_key_case(getallheaders(), CASE_LOWER);
   if (empty($_SESSION['user_id']) || ($_SESSION['role'] ?? '') !== 'admin') {
       http_response_code(403);
       exit;
   }
   ```
4. **Expected Improved Behaviour:**
   - Scope verification evidence (`hash_equals`, `hash_hmac`, `password_verify`, `openssl_verify`, `str_starts_with`, `throw`, or `http_response_code(401|403)` + `exit`/`throw`/`return`) to the **same `symbol_name`** (or trait/middleware attached to it) before assigning `explicitly_implemented`; keep passive header reads cleanly `partially_implemented` (`documented` that the header is read, NOT falsely verified).
   - Detect `getallheaders()` / `apache_request_headers()` header access, `session_start()` / `$_SESSION` auth state & role checks (`kind="session"` or `"custom"`), `password_verify` (`basic`/`custom`), and custom signature headers (`X-Webhook-Signature`, `X-Signature`, `Authorization`).
   - Correlate file/group/handler middleware strings (`->middleware(...)`) into `CodeRouteCapability.auth_guards` / `middleware` when recognized.
5. **Target Module(s):** `parse_repo.php` (capture `Exit_`), `generic_php.py`.
6. **Security & Performance Implications:** Prevents false claims in Gap Analysis that an endpoint enforces auth when it only reads a header or relies on another method's check; zero execution.
7. **Required Regression Tests:** Method A has `hash_equals`, Method B merely reads `$_SERVER['HTTP_AUTHORIZATION']` -> Method B MUST remain `partially_implemented`; test `getallheaders()`, `$_SESSION` + `403` + `exit`, and `auth_guards` linkage.

---

### Improvement 5 — Precision PDO / MySQLi Persistence, SQL Correlation & Zero False DB Positives (`parse_repo.php` + `generic_php.py`)

1. **Current Behaviour:** Any `->prepare()` / `->query()` / `->exec()` inside a file referencing `PDO` or an object matching `db|conn|pdo|mysqli` emits `PersistenceCapability` + `dynamic_sql` (even `$request->query('page')`!); SQL strings assigned to `$sql` vars before `prepare($sql)` drop table & operation; `JOIN` queries drop 2nd+ tables; `mysqli` OOP `$stmt->bind_param()` & `mysqli_connect()` fallback are missed; `columns_or_fields` is empty.
2. **Actual Limitation:** High false-positive rate in controllers that both read request queries and use PDO helpers; missing table/column/operation facts in real multi-line repository methods.
3. **Example PHP Code:**
   ```php
   public function findWithItems(Request $req, int $id): array {
       $page = $req->query('page'); // NOT SQL! False positive today if PDO is imported!
       $sql = 'SELECT o.id, o.total_cents FROM orders o JOIN order_items i ON i.order_id = o.id WHERE o.id = :id';
       $stmt = $this->pdo->prepare($sql);
       $stmt->execute(['id' => $id]);
   }
   ```
4. **Expected Improved Behaviour:**
   - Restrict DB method detection: exclude known HTTP request expressions (`$req->query`, `$request->query`) and non-SQL receiver names unless the receiver expression (`$this->pdo`, `$pdo`, `$db`, `$mysqli`, `$conn`) OR enclosing class property type hint matches `PDO`/`mysqli` (`\PDO`, `\mysqli`, `mysqli_stmt`, `PDOStatement`) OR the first argument literally parses as a SQL statement (`SELECT|INSERT|UPDATE|DELETE|REPLACE|CREATE|ALTER`).
   - Capture same-scope literal SQL string assignments (including heredoc/nowdoc and concatenation with literal prefix `'SELECT ... FROM orders WHERE ' . $filter` -> extract table `'orders'`, op `'SELECT'`, mark `is_dynamic_query=True`, `inferred` for concatenated dynamic `WHERE`!).
   - Extract ALL referenced tables (`FROM`, `INTO`, `UPDATE`, `JOIN`) via `re.findall`, parse column/bind lists (`INSERT INTO t (a, b)`, `UPDATE t SET a = ...`, `execute(['ref' => ...])`, `bindParam(':id', ...)`) into `PersistenceCapability.columns_or_fields`, support OOP `$mysqli->prepare()` + `mysqli_connect()` fallback, and deduplicate repeated operations on the same `(style, table, symbol)`.
5. **Target Module(s):** `parse_repo.php` (bounded local SQL var tracking), `generic_php.py`.
6. **Security & Performance Implications:** Continues redacting `new PDO`/`new mysqli`/`mysqli_connect` passwords and DSN credentials (`password=...`); prevents false dynamic SQL alarms in controllers.
7. **Required Regression Tests:** Controller calling `$request->query('page')` alongside PDO class -> zero false `dynamic_sql`; same-file `$sql = <<<SQL ... JOIN ...` extraction; `columns_or_fields` populated from `INSERT` + `execute([...])`; `mysqli` OOP + `mysqli_connect`; dynamic concatenated SQL preserves table literal with `is_dynamic_query=True`.

---

### Improvement 6 — Accurate Outbound HTTP Clients (cURL Handles, `curl_setopt_array`, Guzzle, PSR-18, Anti-False-Positive) (`parse_repo.php` + `generic_php.py`)

1. **Current Behaviour:** `_CurlGroup` groups solely by `caller_symbol`; `curl_setopt_array` is ignored; `sendRequest`/`createRequest` (PSR-18) is ignored; `tok in ("http", "client", "guzzle", "api")` marks `$redisClient->get('k')`, `$clientRepo->get($id)`, and `$container->get(...)` as outbound HTTP; `file_get_contents('https://...')` is ignored; Guzzle `base_uri` and nested `'headers'` options are missed.
2. **Actual Limitation:** False-positive external API calls from Redis/Repo/DI container variables; missed PSR-18 & `curl_setopt_array` outbound integrations; wrong URL merging across two cURL handles in one function.
3. **Example PHP Code:**
   ```php
   $ch = curl_init();
   curl_setopt_array($ch, [
       CURLOPT_URL => 'https://api.partner.example/v1/payouts',
       CURLOPT_POST => true,
       CURLOPT_HTTPHEADER => ['Authorization: Bearer ...', 'X-Idempotency-Key: 123'],
   ]);
   $req = $this->requestFactory->createRequest('POST', 'https://api.stripe.com/v1/charges');
   $res = $this->psrClient->sendRequest($req);
   $val = $redisClient->get('session:123'); // Must NOT emit HTTP call!
   ```
4. **Expected Improved Behaviour:**
   - Key `_CurlGroup` by `(caller_symbol, handle_expr)` (normalized e.g. `$ch`, `$curl`) instead of just `caller_symbol`, and parse BOTH `curl_setopt($ch, OPT, val)` and `curl_setopt_array($ch, [OPT => val, ...])`. Extract auth header keys (`Authorization`, `X-API-Key`, etc.) while keeping values scrubbed.
   - Recognize **PSR-18** (`ClientInterface` / `RequestFactoryInterface` imports or property types + `sendRequest` / `createRequest('POST', 'https://...')`, `client_library="psr18"`), **Guzzle** (`use GuzzleHttp\...` or typed `GuzzleHttp\Client` property/instantiation + `base_uri` correlation inside class constructor + `'headers'` keys), and **`file_get_contents('http(s)://...')`** (ignoring `'php://input'` or local file paths!).
   - **Eliminate false positives:** Do NOT treat generic `$fooClient->get(...)` as HTTP `client_library="unknown"` unless either: (a) a URL literal `http://` / `https://` is present, (b) an HTTP client library (`guzzlehttp`, `psr/http-client`, `symfony/http-client`) is imported / typed on the receiver, or (c) the target method is explicitly HTTP-typed. Ambiguous `$client->get($key)` without HTTP evidence stays ignored (or if URL-like, recorded conservatively as `unknown`/`inferred`).
5. **Target Module(s):** `parse_repo.php` (capture array key-value map for `curl_setopt_array` / Guzzle options cleanly with redaction!), `generic_php.py`.
6. **Security & Performance Implications:** Every extracted header array drops secret values immediately at AST level, preserving only header names + scrubbed URLs.
7. **Required Regression Tests:** Multi-handle cURL in one method; `curl_setopt_array` + secret header redaction; PSR-18 `createRequest` + `sendRequest`; Guzzle `Client(['base_uri' => ...])` + `$this->http->post('/v1/orders')`; negative test proving `$redisClient->get()` / `$container->get()` / `$clientRepo->get()` emit zero HTTP calls.

---

### Improvement 7 — Request Input Validation, Response Keys & Config Filtering (`generic_php.py` + `parse_repo.php`)

1. **Current Behaviour:** `empty($rows)` / `isset($this->cache[$k])` emit false-positive `ValidationCapability`; `$_SERVER['HTTP_CUSTOM']` emits false-positive `ConfigReferenceCapability`; `ResponseErrorCapability.error_payload_keys` and `CodeRouteCapability.request_params` / `response_statuses` remain empty; PSR-7 `withStatus(201)` & `header('HTTP/1.1 404 ...')` status codes and `config/*.php` / `.yaml` / `.xml` / `.htaccess` files are ignored.
2. **Actual Limitation:** Validation & config sections contain noisy internal-variable artifacts while missing real JSON error keys, PSR-7 status codes, and framework-neutral static config/route definitions.
3. **Example PHP Code:**
   ```php
   if (empty($dbResults)) { return []; } // NOT request input validation!
   $sig = $_SERVER['HTTP_X_WEBHOOK_SIGNATURE'] ?? ''; // HTTP header, NOT env config!
   return $response->withStatus(422)->withHeader('Content-Type', 'application/json');
   ```
4. **Expected Improved Behaviour:**
   - Filter validation targets strictly to request-derived variables/superglobals (`$_GET`, `$_POST`, `$_REQUEST`, variables assigned from `json_decode(file_get_contents('php://input'))`, `$request->getParsedBody()`, `$request->getQueryParams()`, `$req->input()`), plus `filter_input`, `array_key_exists` on payload arrays, `strlen`/`mb_strlen`/`ctype_*` guards; exclude `$this->...` cache/property checks and non-request variables (`$rows`, `$results`) unless traceably input-bound.
   - Exclude ALL `$_SERVER` keys starting with `HTTP_` or in an expanded standard CGI set (`REQUEST_TIME*`, `DOCUMENT_ROOT`, `HTTP_*`, `SERVER_*`, `REMOTE_*`, `SCRIPT_*`) from `config_references` (routing `HTTP_*` cleanly to header/auth inspection when auth-related!).
   - Populate `ResponseErrorCapability.error_payload_keys` from `json_encode([...])` / `new JsonResponse([...])` array keys when status >= 400 or error keys (`error`, `errors`, `message`, `code`, `detail`) appear; capture `withStatus(N)` and `header('HTTP/... N ...')` status codes; correlate responses & params back onto `CodeRouteCapability`.
   - Add a lightweight, safe **Python-side static config/route inspector** (`backend/app/services/analysis/config_inspector.py`, zero YAML code tags `yaml.safe_load`, strict `defusedxml` or `xml.etree` safe parse / size-bounded PHP config AST array keys only) for `config/*.php` (AST key extraction inside container), `config/*.yml|yaml`, `config/*.xml`, `.htaccess` Rewrite/Auth lines, emitting `ConfigReferenceCapability` (`extraction_method="config_file"`) cleanly with strict redaction.
5. **Target Module(s):** `parse_repo.php`, `generic_php.py`, new bounded `config_inspector.py`.
6. **Security & Performance Implications:** Never execute `config/*.php` (scanned as AST inside Docker container); XML/YAML parsed with safe non-executing loaders (`yaml.safe_load` with size bound, no arbitrary YAML tags, XML entity expansion blocked); config *values* for sensitive keys are NEVER stored in `CapabilityMap`.
7. **Required Regression Tests:** Negative test (`empty($dbRows)` and `$_SERVER['HTTP_X_CUSTOM']` zero false positives); `error_payload_keys` extracted; PSR-7 `withStatus(422)` captured; YAML/XML route & config keys extracted with secret values masked.

---

### Improvement 8 — Accurate PHP Version Constraint Resolution (`composer_inspector.py` + `parse_repo.php`)

1. **Current Behaviour:** Composite constraints like `">=8.0 <8.3"` evaluate only the first token (`>=8.0 -> 8.4`), silently missing upper-bound constraints; `<8.2` returns `ambiguous`; `composer.lock` `platform.php` and `.php-version` are unused; UTF-8 BOM can trip top-of-file parsing.
2. **Actual Limitation:** False-negative compatibility reporting when code uses PHP 8.3/8.4 syntax under a constrained `">=8.0 <8.3"` target.
3. **Expected Improved Behaviour:**
   - Parse bounded single-major interval constraints (`>=8.0 <8.3`, `8.0 - 8.2`, `<8.2`) to resolve the highest allowed concrete minor (`8.2`) cleanly (`range_resolved`) so syntax exceeding `<8.3` triggers `version_mismatch_files`! Keep genuine cross-major disjunctions (`^7.4 || ^8.2`) as `ambiguous` + `newest` fallback cleanly.
   - Check `.php-version` (static 1-line file) and `composer.json -> config.platform.php` as documented fallbacks when `require.php` is absent.
   - Strip UTF-8 BOM safely in `parse_repo.php` before tokenizing.
4. **Target Module(s):** `backend/app/services/analysis/composer_inspector.py`, `parse_repo.php`.
5. **Security & Performance Implications:** Pure bounded regex/JSON/1-line read (`<= 512 KB`); zero Composer invocation.
6. **Required Regression Tests:** Unit tests in `test_php_ast_and_capability_map.py` for `>=8.0 <8.3`, `8.0 - 8.2`, `<8.2`, `.php-version`, and PHP 8.3 typed class constant detected against `<8.3`.

---

## 5. Conservative Analysis & Uncertainty Rules

All Phase 3.3 enhancements must uphold these strict classification invariants:

| Certainty Level | Permitted Conditions | Strictly Forbidden |
| :--- | :--- | :--- |
| **`explicitly_implemented`** (`documented`) | Concrete literal route registration/branch + resolved or inline handler; concrete SQL query or HTTP URL/client call; symbol-scoped auth check (`hash_equals`/`hash_hmac`/`password_verify`/status exit/throw) inside enforcing symbol/attached middleware; validated request param check. | Naming alone (`class StripeClient`), empty methods, `return null;` stubs, or file-wide unrelated `throw`/`hash_equals`. |
| **`partially_implemented`** (`documented`) | Connection instantiation without SQL queries (`new PDO(...)`); passive header read without verification logic; route declaration without concrete handler target (`arg1 is None`); non-empty abstract base helper/trait. | Fabricating complete endpoint support from partial scaffolding. |
| **`inferred`** (`inferred`) | Concatenated/constant-resolved dynamic path (`$prefix . '/x'`), regex `preg_match` route, `@method` unimported string handler, dynamic SQL literal concatenation, dynamic HTTP target URL (`is_dynamic_target=True`), docblock `@param`/`@var` DI hints, `interface`-only contracts. | Assigning `"documented"` confidence to any heuristic or unimported name match. |
| **`unknown`** (`unknown`) | Dynamic `$this->$method()`, `$fn()`, `call_user_func($cb)`, `new $cls()`, dynamic `include $path`, unresolvable variable URL/SQL expressions — always logged in `coverage.unresolved_dynamic_constructs`! | Guessing concrete runtime targets for variable-driven dispatch. |

---

## 6. Security & Sandbox Considerations

- **Zero PHP Execution:** Never invoke `php` on uploaded files, never call `include`/`require`/`eval`/`Reflection` on target code, never run Composer (`composer install` or scripts), and never run `php -l` outside the container.
- **Zero Container Weakening:** Keep `--network=none --read-only --tmpfs /tmp:rw,noexec,nosuid,size=16m --user 65532:65532 --cap-drop=ALL --security-opt=no-new-privileges:true --memory=256m --cpus=0.5 --pids-limit=32`, `:ro` snapshot mount, `open_basedir=/repo:/app`, `disable_functions`, and zero `docker.sock`.
- **Safe Host Parsing of Non-PHP Configs:** `yaml.safe_load` only (explicit size cap `<= 256 KB`), XML parsed via `defusedxml` (or strict entity-disabling guard rejecting `<!DOCTYPE` / `<!ENTITY`), PHP config files parsed ONLY via `nikic/php-parser` AST inside Docker container.
- **Double-Layer Secret Scrubbing:** Scrub secrets both inside `parse_repo.php` (before emitting JSON on stdout) AND inside Python (`redact_php_evidence` across `excerpt`, URLs, `all_str_args`, `DynamicConstructRecord`, and `ConfigReferenceCapability`).
- **Deterministic Bounds:** Preserve `max_files`, `max_file_bytes`, `max_records_per_file`, `max_records_total`, `max_output_bytes`, `max_ast_stderr_bytes`, and wall-clock `docker kill` cleanup. Removing per-`return` AST rows frees capacity so larger generic PHP repos complete cleanly under the 50k record / 10 MB limits.

---

## 7. Prioritized Implementation Milestones & Files Likely to Change

| Sub-Milestone | Scope | Primary Files |
| :--- | :--- | :--- |
| **3.3A — AST Collector, Scoping & Redaction Hardening** | Multi-namespace reset, closures, `isset` all args, nested array keys, `ConstFetch` array keys (`curl_setopt_array`), named attribute args, `Exit_`, local literal const/var propagation, return aggregation, PHP-side secret redaction (`hash_hmac`, `CURLOPT_USERPWD`, inline headers) | [parse_repo.php](../docker/php-ast-parser/bin/parse_repo.php), [capability_map.py](../backend/app/schemas/capability_map.py), [redaction.py](../backend/app/services/analysis/redaction.py) |
| **3.3B — Symbol Table, Cross-File DI, Traits & Anti-False-Positive Behavior** | `SymbolResolver` (`use` aliases, namespaces, `[Cls::class, 'm']`, `__invoke`), trait/parent inheritance inheritance, interfaces/functions, `calls` edge emission, non-stub `return null;` guard | New `backend/app/services/analysis/symbol_table.py`, [generic_php.py](../backend/app/services/analysis/adapters/generic_php.py) |
| **3.3C — Precision Routing, Auth, PDO/SQL & HTTP Clients** | Route group prefixes, `map()`, `$prefix` concat, `preg_match` normalized paths, `$approvalService` anti-FP; symbol-scoped auth + `getallheaders()` + `$_SESSION`/RBAC; `$request->query()` anti-FP on PDO, SQL var + `JOIN` + `columns_or_fields`; cURL per-handle groups + `curl_setopt_array` + PSR-18 + Guzzle `base_uri` + `$redisClient` anti-FP | [generic_php.py](../backend/app/services/analysis/adapters/generic_php.py), [parse_repo.php](../docker/php-ast-parser/bin/parse_repo.php) |
| **3.3D — Validation, Responses, Config & PHP Version Ranges** | Input-scoped validation (`empty($rows)` anti-FP), `$_SERVER['HTTP_*']` config exclusion, `error_payload_keys`, PSR-7 `withStatus()`, static safe config/route inspector (`config/*.php|yaml|xml`, `.htaccess`), interval Composer PHP constraints (`>=8.0 <8.3`) | New `backend/app/services/analysis/config_inspector.py`, [composer_inspector.py](../backend/app/services/analysis/composer_inspector.py), [analyse_repo.py](../backend/app/worker/handlers/analyse_repo.py) |
| **3.3E — Fixtures, Docker Image Rebuild & Documentation** | Add synthetic fixtures `samples/php/11..18`, rebuild & test `iap-php-ast-parser`, update `CapabilityMap` parser version (`php-repo-1.1`), unit + PostgreSQL integration verification, update `PROJECT_PROGRESS.md` | `samples/php/11-*`..`18-*`, unit & integration test files, `docs/` |

*(Zero database schema/Alembic changes required — `capability_maps.map_json` is JSONB and `CapabilityMap` schema extensions remain backward-compatible `1.0` with defaults!)*

---

## 8. Proposed Synthetic PHP Fixtures & Testing Strategy

### 8.1 Additional Synthetic PHP Repositories (`samples/php/11..18`)

Keep existing fixtures `01`–`10` intact and add dedicated synthetic edge-case repositories:
1. **`11-false-positive-decoys`**: Contains `$approvalService->get()`, `$redisClient->get('k')`, `$clientRepo->get(1)`, `$request->query('page')` inside a class importing `PDO`, `empty($dbRows)`, `$_SERVER['HTTP_X_CUSTOM_HEADER']`, stub `return null;` controller methods, and unrelated `hash_equals()` alongside unverified header reads — asserting **zero false positives** and strict `inferred`/`partially_implemented` bounds.
2. **`12-route-groups-and-psr18`**: Tests `$router->group('/api/v1', ...)`, `map(['GET','POST'], '/webhooks', ...)`, constant/local prefix concat, cross-file aliased `[OrderCtrl::class, 'store']`, invokable handler `__invoke()`, PSR-18 `createRequest` + `sendRequest`, and `curl_setopt_array` with multiple cURL handles + Guzzle `base_uri`.
3. **`13-sql-joins-mysqli-oop-and-columns`**: Tests `$sql = 'SELECT ... FROM orders JOIN order_items ...'` local SQL var assignment, `INSERT` + `$stmt->execute([...])` extracting `columns_or_fields`, dynamic concatenated `WHERE` flagged `is_dynamic_query=True`, OOP `$mysqli->prepare()` + `mysqli_connect()`, and transaction boundaries.
4. **`14-traits-inheritance-and-namespaces`**: Tests bracketed multi-namespace file, `BaseJsonController` response/status inheritance (`withStatus(201)`, `error_payload_keys`), `BearerAuthTrait`, `implements PaymentGatewayInterface`, and `calls` DI relationships.
5. **`15-session-auth-rbac-and-nested-validation`**: Tests `getallheaders()`, `session_start()` + `$_SESSION['role']` + `http_response_code(403)` + `exit`, nested `$payload['customer']['email']`, multi-arg `isset($a, $b)`, and `strlen`/`ctype_digit`.
6. **`16-dynamic-and-unresolvable-constructs`**: Tests `$this->$dynamicMethod()`, `call_user_func($fn)`, `new $className()`, dynamic `include $path`, `getenv($dynKey)` — verifying `unknown`/`inferred` + `unresolved_dynamic_constructs` entries without crash or fabrication.
7. **`17-php-version-interval-and-config-files`**: Declares `"require": {"php": ">=8.0 <8.3"}` alongside PHP 8.3 typed class constant (verifying interval detection flags mismatch cleanly), plus static `config/app.yaml`, `config/services.php`, `.htaccess`, and `XML` config.
8. **`18-secret-redaction-stress`**: Contains hardcoded `hash_hmac` secret arg 3, `CURLOPT_USERPWD` `'user:pass'`, `curl_setopt_array` `X-API-Key: secret` header, `mysqli_connect(..., 'pw')`, `define('API_SECRET', '...')`, and PEM private key — asserting **zero leaked literal characters** in stdout JSON, `CapabilityMap`, or `AuditEvent`.

### 8.2 Verification Matrix
- **Unit Suites (`pytest tests/unit`):** AST schema validation, PHP-version interval edge cases, `SymbolResolver` FQN/alias resolution, safe YAML/XML config inspection (including XXE / YAML tag rejection), false-positive suppression guards, confidence classification invariants, and full secret scrubbing across AST & CapabilityMap.
- **Docker Container & Canary Tests (`pytest tests/integration`):** Rebuild `iap-php-ast-parser`, run over all 18 synthetic repos + canary execution check (`file_put_contents` / `shell_exec` never run), syntax-error partial recovery, UTF-8 BOM handling, AST output/stderr limit kills, and timeout `docker kill` cleanup.
- **Worker & PostgreSQL Integration:** `AnalyseRepoHandler` retries (`TransientJobError` vs `PermanentJobError`), independent docs-first / repo-first `reconcile_case_readiness`, RBAC/workspace isolation, and zero secrets stored in PostgreSQL JSONB columns (`capability_maps.map_json`, `repository_sources.coverage_json`, `audit_events.details_json`).
- **Static Quality Gates:** `ruff check app tests alembic`, `mypy app tests`, `bandit -r app -c pyproject.toml`, `pip-audit --local`.

---

## 9. Acceptance Criteria

Phase 3.3 is complete only when all criteria pass:
1. All 8 sub-areas of false positives identified in Section 3 produce **0 false capabilities** on fixture `11-false-positive-decoys`.
2. Empty/stub/name-only classes, unverified auth reads, and dynamic calls never promote to `explicitly_implemented` (`documented`).
3. Cross-file route handlers (`[Controller::class, 'method']`, `__invoke`), DI `calls` relationships, trait/base-class behaviors, `columns_or_fields`, `error_payload_keys`, `request_params`, `response_statuses`, and `auth_guards` populate accurately with `file_path:line` evidence.
4. `composer_inspector.py` accurately resolves single-major intervals (`>=8.0 <8.3`) and flags newer PHP syntax mismatches cleanly.
5. `hash_hmac`, `CURLOPT_USERPWD`, `mysqli_connect`, `X-API-Key` header strings, bearer tokens, DSNs, and private keys leave zero plaintext secret values in `parse_repo.php` stdout, `CapabilityMap`, or DB logs/events.
6. Restricted Docker container isolation (`--network=none --read-only --cap-drop=ALL --user 65532`) and canary zero-execution guarantees remain 100% intact.
7. All existing tests plus newly added Phase 3.3 unit/integration suites pass alongside clean `ruff`, `mypy`, `bandit`, and `alembic check`.

---

## 10. Dependencies and Risks

| Dependency / Risk | Impact | Mitigation |
| :--- | :--- | :--- |
| **JSON AST schema backward compatibility** | Existing unit tests construct minimal `PhpAstScannerResult` payloads. | Make all new fields on `PhpParsedFileAst` / `AstClassLike` / `AstMethodCall` optional with backward-compatible defaults (`Field(default=...)` / `None`). |
| **Container rebuild required in dev/CI** | Modifying `docker/php-ast-parser/bin/parse_repo.php` requires rebuilding `iap-php-ast-parser`. | Bump image/parser version cleanly and verify container build & pinned digest reproducibility in tests before committing. |
| **Scope creep into runtime dataflow or Laravel/Symfony DSLs** | Building full inter-procedural taint/dataflow or framework sugar slows delivery and blurs 3.4 boundary. | Limit Phase 3.3 resolution strictly to 1–2 hop intra-file literal variables/constants + static class/use/trait symbol tables; defer `Route::apiResource`, Eloquent, Blade, and Symfony DI container compilation to Milestone 3.4. |
| **Verbose legacy files hitting AST record caps** | Large repositories might still truncate after removing `return` bloat. | Sort files deterministically, emit per-file cap notices into `coverage.limitations`, and enforce Python `AstOutputLimitExceededError` memory safety. |
