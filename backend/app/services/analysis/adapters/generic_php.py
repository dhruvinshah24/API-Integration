"""Framework-neutral PHP CapabilityMap extractor from validated nikic/php-parser AST."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Literal

from app.schemas.capability_map import (
    AnalysisCoverageSummary,
    AstMethodCall,
    AstStaticCall,
    AuthMiddlewareCapability,
    CapabilityMap,
    CodeEvidenceRef,
    CodeExtractionMethod,
    CodeRouteCapability,
    ComponentRelationship,
    ConfigReferenceCapability,
    ControllerCapability,
    ControllerMethodSummary,
    DetectedFrameworkRecord,
    DynamicConstructRecord,
    ExternalHttpCallCapability,
    FactConfidence,
    FrameworkDetectionSummary,
    HttpFakeTestCandidate,
    ImplementationStatus,
    PersistenceCapability,
    PhpAstScannerResult,
    PhpParsedFileAst,
    ResponseErrorCapability,
    ServiceCapability,
    SkippedFileRecord,
    ValidationCapability,
    is_phpunit_test_path,
)
from app.services.analysis.composer_inspector import ComposerInspectionResult
from app.services.analysis.config_inspector import StaticConfigInspectionResult
from app.services.analysis.laravel_bindings import FACTORY, LaravelBindings
from app.services.analysis.provider_work import ProviderWork
from app.services.analysis.receiver_urls import ReceiverIndex
from app.services.analysis.redaction import is_sensitive_identifier, redact_php_evidence
from app.services.analysis.symbol_table import SymbolResolver

_ROUTE_METHODS = frozenset(
    {"get", "post", "put", "patch", "delete", "options", "head", "any", "map"}
)


def _http_fake_tests(ast: PhpAstScannerResult) -> list[HttpFakeTestCandidate]:
    tests = []
    for file in ast.files:
        if not is_phpunit_test_path(file.relative_path) or file.parse_errors:
            continue
        calls = [
            call for call in file.static_calls
            if call.class_name == r"Illuminate\Support\Facades\Http"
            and call.dispatch_path == "direct"
        ]
        for declaration in file.declarations:
            if (
                declaration.kind != "class"
                or declaration.is_abstract
                or declaration.extends not in {r"Tests\TestCase", r"PHPUnit\Framework\TestCase"}
            ):
                continue
            for method in declaration.methods:
                if method.visibility != "public" or not method.name.startswith("test"):
                    continue
                symbol = f"{declaration.fqn}::{method.name}"
                own = [call for call in calls if call.symbol_name == symbol]
                if not {"preventstrayrequests", "assertsent"} <= {
                    call.method_name.lower() for call in own
                }:
                    continue
                fakes = [call for call in own if call.method_name.lower() == "fake"]
                if len(fakes) != 1 or len(fakes[0].array_keys) != 1 or fakes[0].has_dynamic_arg:
                    continue
                url = fakes[0].array_keys[0]
                assertions = [call for call in own if call.method_name.lower() == "assertsent"]
                if len(assertions) != 1 or not re.fullmatch(r"https?://[\w.:-]+/[\w./~-]+", url):
                    continue
                verb = re.search(
                    r"->method\(\)\s*===\s*['\"](GET|POST|PUT|PATCH|DELETE)['\"]",
                    assertions[0].excerpt or "",
                )
                asserted_url = re.search(
                    r"->url\(\)\s*===\s*(['\"])(.*?)\1", assertions[0].excerpt or ""
                )
                if verb and asserted_url and asserted_url[2] == url and len(url) <= 300:
                    tests.append(HttpFakeTestCandidate(
                        file_path=file.relative_path, test_class=declaration.fqn,
                        method=method.name, url=url, http_method=verb[1],
                    ))
    return tests


_ROUTER_OBJ_RE = re.compile(
    r"(?:^|->|\$)(?:router|route|routes|app|fastroute)\b",
    re.IGNORECASE,
)
_ROUTER_FALSE_POSITIVE_RE = re.compile(
    r"(?:approval|mapper|cache|repo|repository|service|config|container|application)\b",
    re.IGNORECASE,
)
_AUTH_MIDDLEWARE_RE = re.compile(
    r"(auth|jwt|bearer|hmac|token|api[-_]?key|session|basic|oauth|guard)",
    re.IGNORECASE,
)
_GUZZLE_METHODS = frozenset(
    {
        "request",
        "get",
        "post",
        "put",
        "patch",
        "delete",
        "head",
        "send",
        "sendrequest",
        "createrequest",
    }
)
_SQL_OP_RE = re.compile(r"\b(SELECT|INSERT|UPDATE|DELETE|REPLACE)\b", re.IGNORECASE)
_SQL_TABLE_RE = re.compile(
    r"\b(?:FROM|INTO|UPDATE|JOIN)\s+[`\"\[]?([A-Za-z_][A-Za-z0-9_]*)[`\"\]]?",
    re.IGNORECASE,
)
_SQL_INSERT_COLS_RE = re.compile(
    r"\bINSERT\s+INTO\s+[`\"\[]?[A-Za-z_][A-Za-z0-9_]*[`\"\]]?\s*\(([^)]+)\)",
    re.IGNORECASE,
)
_SQL_UPDATE_SET_RE = re.compile(r"\bSET\s+(.+?)(?:\bWHERE\b|$)", re.IGNORECASE | re.DOTALL)
_FIELD_KEY_RE = re.compile(r"\$_(?:POST|GET|REQUEST|SERVER)\['([^']+)'\]")
_ARRAY_KEY_CHAIN_RE = re.compile(r"\['([^']+)'\]")
_STATUS_CODE_RE = re.compile(r"\b([1-5][0-9]{2})\b")
_HEADER_HTTP_STATUS_RE = re.compile(r"HTTP/\d(?:\.\d)?\s+([1-5][0-9]{2})\b", re.IGNORECASE)
_REGEX_ROUTE_RE = re.compile(r"\^(/[^$]+)\$?")
_NON_INPUT_VAR_NAMES = frozenset(
    {"rows", "results", "result", "records", "items", "list", "cache", "config", "errors"}
)
_CGI_SERVER_KEYS = frozenset(
    {
        "REQUEST_METHOD",
        "REQUEST_URI",
        "QUERY_STRING",
        "CONTENT_TYPE",
        "CONTENT_LENGTH",
        "REMOTE_ADDR",
        "REMOTE_PORT",
        "REMOTE_HOST",
        "SERVER_NAME",
        "SERVER_PORT",
        "SERVER_ADDR",
        "SERVER_PROTOCOL",
        "SERVER_SOFTWARE",
        "DOCUMENT_ROOT",
        "HTTPS",
        "SCRIPT_NAME",
        "SCRIPT_FILENAME",
        "PHP_SELF",
        "PATH_INFO",
        "REQUEST_TIME",
        "REQUEST_TIME_FLOAT",
        "PHP_AUTH_USER",
        "PHP_AUTH_PW",
    }
)


@dataclass(slots=True)
class _CurlGroup:
    url: str | None = None
    is_dynamic: bool = False
    method: str | None = None
    auth_hints: list[str] = field(default_factory=list)
    ev: CodeEvidenceRef | None = None
    line: int = 1


@dataclass(slots=True)
class _ResponseGroup:
    statuses: list[str] = field(default_factory=list)
    content_types: list[str] = field(default_factory=list)
    exceptions: list[str] = field(default_factory=list)
    error_payload_keys: list[str] = field(default_factory=list)
    ev: list[CodeEvidenceRef] = field(default_factory=list)


def _ev(
    *,
    repo_source_id: str,
    file_path: str,
    line_start: int,
    line_end: int,
    symbol_name: str | None,
    confidence: FactConfidence,
    excerpt: str | None,
    extraction_method: CodeExtractionMethod = "php_ast",
) -> CodeEvidenceRef:
    return CodeEvidenceRef(
        repo_source_id=repo_source_id,
        file_path=file_path,
        line_start=max(1, line_start),
        line_end=max(max(1, line_start), line_end),
        symbol_name=symbol_name,
        extraction_method=extraction_method,
        confidence=confidence,
        excerpt=redact_php_evidence(excerpt, max_length=300),
    )


def _join_route_prefix(prefix: str | None, path: str) -> str:
    if not prefix:
        return path
    p = "/" + prefix.strip("/")
    if p == "/":
        return path
    sub = "/" + path.lstrip("/")
    if sub.startswith(p + "/") or sub == p:
        return sub
    return f"{p}{sub}" if sub != "/" else p


def _normalize_url_or_text(raw: str | None) -> str | None:
    if raw is None:
        return None
    return redact_php_evidence(raw, max_length=250)


def _call_site_id(snapshot: str, path: str, offset: int | None) -> str | None:
    if offset is None:
        return None
    return sha256(f"{snapshot}\0{path}\0{offset}".encode()).hexdigest()


def _extract_sql_columns(sql_text: str) -> list[str]:
    cols: list[str] = []
    ins = _SQL_INSERT_COLS_RE.search(sql_text)
    if ins:
        for part in ins.group(1).split(","):
            col = part.strip().strip('`"[] ')
            if col and col not in cols:
                cols.append(col)
    upd = _SQL_UPDATE_SET_RE.search(sql_text)
    if upd:
        for assign in upd.group(1).split(","):
            col_part = assign.split("=", 1)[0].strip().strip('`"[] ')
            if (
                col_part
                and re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", col_part)
                and col_part not in cols
            ):
                cols.append(col_part)
    return cols[:24]


def _normalize_preg_route(pattern: str) -> str | None:
    m = _REGEX_ROUTE_RE.search(pattern)
    if not m:
        return None
    raw = m.group(1).rstrip("$")
    param_idx = 1
    while "(" in raw and ")" in raw:
        updated = re.sub(r"\([^)]+\)", f"{{param_{param_idx}}}", raw, count=1)
        if updated == raw:
            break
        raw = updated
        param_idx += 1
    raw = raw.replace("\\/", "/").replace("\\", "")
    return raw if raw.startswith("/") else None


class GenericPhpAdapter:
    """Framework-neutral PHP CapabilityMap builder (Milestone 3.3 hardened)."""

    name = "generic_php"
    provider_unit_limit = 4096

    def _primary_framework_name(
        self,
    ) -> Literal["generic_php", "laravel", "symfony", "slim", "laminas", "unknown"]:
        return "generic_php"

    def _collect_framework_routes(
        self,
        *,
        repo_source_id: str,
        ast_result: PhpAstScannerResult,
        resolver: SymbolResolver,
        routes: list[CodeRouteCapability],
        route_handler_classes: set[str],
        relationships: list[ComponentRelationship],
        dynamic_constructs: list[DynamicConstructRecord],
    ) -> None:
        return None

    def _apply_framework_intelligence(
        self,
        *,
        repo_source_id: str,
        ast_result: PhpAstScannerResult,
        composer: ComposerInspectionResult,
        config_result: StaticConfigInspectionResult | None,
        resolver: SymbolResolver,
        routes: list[CodeRouteCapability],
        route_handler_classes: set[str],
        controllers: list[ControllerCapability],
        services: list[ServiceCapability],
        persistence: list[PersistenceCapability],
        http_clients: list[ExternalHttpCallCapability],
        auth_items: list[AuthMiddlewareCapability],
        validation_items: list[ValidationCapability],
        responses_errors: list[ResponseErrorCapability],
        config_refs: list[ConfigReferenceCapability],
        relationships: list[ComponentRelationship],
        dynamic_constructs: list[DynamicConstructRecord],
        warnings: list[str],
    ) -> None:
        return None

    def _post_enrich_framework(
        self,
        *,
        repo_source_id: str,
        ast_result: PhpAstScannerResult,
        config_result: StaticConfigInspectionResult | None,
        resolver: SymbolResolver,
        routes: list[CodeRouteCapability],
        validation_items: list[ValidationCapability],
        auth_items: list[AuthMiddlewareCapability],
        responses_errors: list[ResponseErrorCapability],
        relationships: list[ComponentRelationship],
    ) -> None:
        return None

    def build_capability_map(
        self,
        *,
        repo_source_id: str,
        snapshot_hash: str,
        total_files_in_archive: int,
        excluded_files_count: int,
        ast_result: PhpAstScannerResult,
        composer: ComposerInspectionResult,
        config_result: StaticConfigInspectionResult | None = None,
    ) -> CapabilityMap:
        """Analyze validated AST, Composer metadata, and static configs into a CapabilityMap."""
        http_fake_tests = _http_fake_tests(ast_result) if not ast_result.truncated else []
        receivers = ReceiverIndex(ast_result)
        bindings = LaravelBindings(ast_result)
        # PHPUnit fixtures and fake HTTP clients are behavioral tests, not production evidence.
        ast_result = ast_result.model_copy(update={
            "files": [
                file for file in ast_result.files
                if not is_phpunit_test_path(file.relative_path)
            ]
        })

        resolver = SymbolResolver(ast_result)
        syntax_errors: list[SkippedFileRecord] = []
        version_mismatches: list[SkippedFileRecord] = []
        dynamic_constructs: list[DynamicConstructRecord] = []
        limitations: list[str] = []
        warnings: list[str] = []

        if composer.limitation_note:
            limitations.append(composer.limitation_note)
        if ast_result.truncated:
            limitations.extend(ast_result.truncation_reasons)
        if config_result and config_result.warnings:
            warnings.extend(config_result.warnings)

        routes: list[CodeRouteCapability] = []
        controllers: list[ControllerCapability] = []
        services: list[ServiceCapability] = []
        persistence: list[PersistenceCapability] = []
        http_clients: list[ExternalHttpCallCapability] = []
        auth_items: list[AuthMiddlewareCapability] = []
        validation_items: list[ValidationCapability] = []
        responses_errors: list[ResponseErrorCapability] = []
        config_refs: list[ConfigReferenceCapability] = []
        relationships: list[ComponentRelationship] = []

        route_handler_classes: set[str] = set()

        # Pass 1: Routes (code + static route config) & syntax/compatibility coverage
        for file_ast in ast_result.files:
            if file_ast.parse_errors:
                first_err = file_ast.parse_errors[0]
                syntax_errors.append(
                    SkippedFileRecord(
                        file_path=file_ast.relative_path,
                        reason=first_err.message,
                        line_start=first_err.line_start,
                    )
                )
            if file_ast.version_compatibility_mismatch:
                version_mismatches.append(
                    SkippedFileRecord(
                        file_path=file_ast.relative_path,
                        reason=file_ast.target_parse_error
                        or (
                            "Uses syntax newer than declared composer.json target; "
                            "parsed with newest supported PHP target."
                        ),
                        line_start=1,
                    )
                )

            self._collect_file_routes(
                file_ast=file_ast,
                repo_source_id=repo_source_id,
                resolver=resolver,
                routes=routes,
                route_handler_classes=route_handler_classes,
                relationships=relationships,
                dynamic_constructs=dynamic_constructs,
            )

        if config_result:
            for cfg_route in config_result.routes:
                routes.append(cfg_route)
                if cfg_route.handler_symbol:
                    cls_part = cfg_route.handler_symbol.split("::", 1)[0].lstrip("\\")
                    route_handler_classes.add(cls_part)

        self._collect_framework_routes(
            repo_source_id=repo_source_id,
            ast_result=ast_result,
            resolver=resolver,
            routes=routes,
            route_handler_classes=route_handler_classes,
            relationships=relationships,
            dynamic_constructs=dynamic_constructs,
        )

        if version_mismatches:
            limitations.append(
                f"{len(version_mismatches)} file(s) used PHP syntax newer than declared target "
                f"{ast_result.target_php_version}; analyzed via newest supported fallback."
            )

        # Pass 2: Extract classes, traits, functions, auth, validation, persistence, HTTP, config
        for file_ast in ast_result.files:
            self._collect_controllers_and_services(
                file_ast=file_ast,
                repo_source_id=repo_source_id,
                resolver=resolver,
                route_handler_classes=route_handler_classes,
                controllers=controllers,
                services=services,
                relationships=relationships,
                dynamic_constructs=dynamic_constructs,
                warnings=warnings,
            )
            self._collect_auth_and_middleware(
                file_ast=file_ast,
                repo_source_id=repo_source_id,
                auth_items=auth_items,
                relationships=relationships,
            )
            self._collect_validation(
                file_ast=file_ast,
                repo_source_id=repo_source_id,
                validation_items=validation_items,
            )
            self._collect_persistence(
                file_ast=file_ast,
                repo_source_id=repo_source_id,
                resolver=resolver,
                persistence=persistence,
                relationships=relationships,
                dynamic_constructs=dynamic_constructs,
            )
            self._collect_external_http(
                file_ast=file_ast,
                repo_source_id=repo_source_id,
                snapshot_hash=snapshot_hash,
                resolver=resolver,
                http_clients=http_clients,
                dynamic_constructs=dynamic_constructs,
            )
            self._collect_responses_and_errors(
                file_ast=file_ast,
                repo_source_id=repo_source_id,
                responses_errors=responses_errors,
            )
            self._collect_config_references(
                file_ast=file_ast,
                repo_source_id=repo_source_id,
                config_refs=config_refs,
            )

        forwarded = defaultdict(list)
        for source in ast_result.files:
            for invocation in source.method_calls:
                if invocation.forwarded:
                    flow = invocation.forwarded
                    forwarded[(flow.target.lower(), flow.position)].append(
                        (
                            flow.fields,
                            _ev(
                                repo_source_id=repo_source_id,
                                file_path=source.relative_path,
                                line_start=invocation.line_start,
                                line_end=invocation.line_end,
                                symbol_name=invocation.symbol_name,
                                excerpt=invocation.excerpt,
                                confidence="documented",
                            ),
                        )
                    )
        provider_work = ProviderWork(self.provider_unit_limit)
        for source in ast_result.files:
            calls: list[AstMethodCall | AstStaticCall] = [
                *source.static_calls,
                *source.method_calls,
            ]
            parameter_consumers = Counter(
                (call.symbol_name, call.outbound.payload_param)
                for call in calls if call.outbound and call.outbound.payload_param is not None
            )
            for call in calls:
                facts = call.outbound
                proof = call.transport_proof if isinstance(call, AstMethodCall) else None
                if proof and (
                    source.parse_errors or source.version_compatibility_mismatch
                    or bindings.blocked(source.relative_path, FACTORY)
                    or FACTORY.lower() in bindings.classes
                ):
                    continue
                if facts is None:
                    continue
                evidence = _ev(
                    repo_source_id=repo_source_id,
                    file_path=source.relative_path,
                    line_start=call.line_start,
                    line_end=call.line_end,
                    symbol_name=call.symbol_name,
                    excerpt=call.excerpt,
                    confidence="documented",
                )
                flows = (
                    forwarded.get(((call.symbol_name or "").lower(), facts.payload_param), [])
                    if facts.payload_param is not None
                    else []
                )
                allowed = provider_work.reserve(source.relative_path, call)
                outbound_flow = (
                    receivers.resolve(call.symbol_name, facts.flow) if allowed else facts.flow
                )
                payload_sources = outbound_flow.payload_sources if outbound_flow else {}
                guards = outbound_flow.payload_guards if outbound_flow else []
                payload_anchors = (*payload_sources.values(), *(guard.anchors for guard in guards))
                fields = set(facts.fields)
                fields.update(path for path in payload_sources if "." not in path)
                payload_evidence = [
                    evidence.model_copy(
                        update={
                            "line_start": start,
                            "line_end": end,
                            "excerpt": None,
                        }
                    )
                    for start, end in dict.fromkeys(
                        (anchor.line_start, anchor.line_end)
                        for anchors in payload_anchors
                        for anchor in anchors
                    )
                ]
                if (
                    call.source_offset is not None
                    and (
                        len(flows) != 1
                        or facts.payload_param is None
                        or parameter_consumers[call.symbol_name, facts.payload_param] != 1
                    )
                ):
                    flows = []
                if flows:
                    fields.update(set.intersection(*(set(names) for names, _ in flows)))
                response = []
                if facts.json_line:
                    response.append(
                        evidence.model_copy(
                            update={
                                "line_start": facts.json_line,
                                "line_end": facts.json_line,
                                "excerpt": None,
                            }
                        )
                    )
                target = _normalize_url_or_text(
                    outbound_flow.target if outbound_flow is not None else call.first_str_arg
                )
                if facts.base_url and target and target.startswith("/"):
                    target = _normalize_url_or_text(facts.base_url.rstrip("/") + target)
                if outbound_flow and "flow_budget_exhausted" in outbound_flow.uncertainty:
                    provider_work.exhaust(source.relative_path, call, "flow")
                http_clients.append(
                    ExternalHttpCallCapability(
                        client_library=facts.transport or "laravel_http",
                        http_method=facts.effective_method or call.method_name.upper(),
                        target_url_or_expr=target or "<dynamic>",
                        target_config_key=facts.target_config_key,
                        is_dynamic_target=not target
                        or not target.startswith(("https://", "http://"))
                        or "{dyn}" in target,
                        caller_symbol=call.symbol_name,
                        auth_header_hints=facts.headers,
                        bearer_token=facts.bearer,
                        payload_fields=sorted(fields),
                        payload_evidence=[*(ev for _, ev in flows), *payload_evidence],
                        json_response_evidence=response,
                        implementation_status=(
                            "inferred" if proof and proof.callback_offset is not None
                            else "explicitly_implemented"
                        ),
                        confidence=(
                            "inferred" if proof and proof.callback_offset is not None
                            else "documented"
                        ),
                        evidence=[evidence],
                        outbound_flow=outbound_flow,
                        php_method=call.method_name if call.source_offset is not None else None,
                        transport_proof=proof.model_copy() if proof else None,
                        receiver_identity=FACTORY if proof and proof.via != "facade" else (
                            (call.receiver_root_class if isinstance(call, AstMethodCall) else None)
                            or r"Illuminate\Support\Facades\Http"
                            if call.source_offset is not None else None
                        ),
                        call_site_id=_call_site_id(
                            snapshot_hash, source.relative_path, call.source_offset
                        ),
                        callable_reachability=(
                            "conditional" if (proof and proof.callback_offset is not None)
                            or call.dispatch_path in {"conditional", "unresolved"}
                            else None
                        ),
                    )
                )
                if not target or target == "<dynamic>":
                    dynamic_constructs.append(
                        DynamicConstructRecord(
                            file_path=source.relative_path,
                            line=call.line_start,
                            kind="dynamic_http_target",
                            reason=(
                                "Outbound data-flow uncertainty: "
                                + ", ".join(outbound_flow.uncertainty)
                                if outbound_flow
                                else "Outbound request path is unresolved."
                            ),
                        )
                    )

        if config_result:
            auth_items.extend(config_result.auth_items)
            config_refs.extend(config_result.config_refs)

        self._apply_framework_intelligence(
            repo_source_id=repo_source_id,
            ast_result=ast_result,
            composer=composer,
            config_result=config_result,
            resolver=resolver,
            routes=routes,
            route_handler_classes=route_handler_classes,
            controllers=controllers,
            services=services,
            persistence=persistence,
            http_clients=http_clients,
            auth_items=auth_items,
            validation_items=validation_items,
            responses_errors=responses_errors,
            config_refs=config_refs,
            relationships=relationships,
            dynamic_constructs=dynamic_constructs,
            warnings=warnings,
        )

        # Pass 3: Propagate inherited trait/base-class behaviors & enrich routes from handlers
        self._propagate_inheritance_and_enrich_routes(
            ast_result=ast_result,
            resolver=resolver,
            routes=routes,
            auth_items=auth_items,
            validation_items=validation_items,
            responses_errors=responses_errors,
            relationships=relationships,
        )

        self._post_enrich_framework(
            repo_source_id=repo_source_id,
            ast_result=ast_result,
            config_result=config_result,
            resolver=resolver,
            routes=routes,
            validation_items=validation_items,
            auth_items=auth_items,
            responses_errors=responses_errors,
            relationships=relationships,
        )

        # A compared upstream status belongs to its typed client call, not to
        # the controller's local response or every outbound request in that controller.
        outbound_by_symbol = Counter(
            (client.caller_symbol or "").casefold() for client in http_clients
        )
        for source in ast_result.files:
            for call in source.method_calls:
                check = call.upstream_status_check
                if (
                    not check
                    or not call.symbol_name
                    or outbound_by_symbol[check.target_symbol.casefold()] != 1
                ):
                    continue
                responses_errors.append(
                    ResponseErrorCapability(
                        handler_symbol=call.symbol_name,
                        upstream_client_symbol=check.target_symbol,
                        continuation_client_symbol=check.continuation_client_symbol,
                        rejects_other_status=check.rejects_other_status,
                        checked_json_fields=sorted(set(check.checked_json_fields)),
                        status_codes=[str(check.status_code)]
                        if check.status_code is not None
                        else [],
                        implementation_status="explicitly_implemented",
                        confidence="documented",
                        evidence=[
                            _ev(
                                repo_source_id=repo_source_id,
                                file_path=source.relative_path,
                                line_start=call.line_start,
                                line_end=check.guard_end or call.line_end,
                                symbol_name=call.symbol_name,
                                excerpt=call.excerpt,
                                confidence="documented",
                            )
                        ],
                    )
                )

        private_methods = {
            f"{declaration.fqn}::{method.name}".casefold()
            for source in ast_result.files
            for declaration in source.declarations
            for method in declaration.methods
            if method.visibility == "private"
        }
        edges: dict[str, set[str]] = defaultdict(set)
        callers: dict[str, list[ComponentRelationship]] = defaultdict(list)
        for relation in relationships:
            if relation.relation == "calls" and relation.dispatch_evidence == "bounded_local":
                edges[relation.source_symbol.casefold()].add(relation.target_symbol.casefold())
                callers[relation.target_symbol.casefold()].append(relation)
        constructed = {
            resolver.resolve_class_ref(inst.class_name, source)[0].casefold()
            for source in ast_result.files
            for inst in source.instantiations
            if not inst.is_dynamic_target
        }
        public_methods = {
            declaration.fqn.casefold(): [
                method.name.casefold() for method in declaration.methods
                if method.visibility == "public" and not method.name.startswith("__")
            ]
            for source in ast_result.files
            for declaration in source.declarations
        }
        roots = {
            f"{owner}::{methods[0]}" for owner, methods in public_methods.items()
            if len(methods) == 1 and owner not in constructed
        }
        roots.update(
            route.handler_symbol.lstrip("\\").casefold()
            for route in routes if route.handler_symbol and not route.is_dynamic_path
        )
        reachable = set(edges) - private_methods
        strict_reachable = set(roots)
        pending_strict = list(strict_reachable)
        while pending_strict:
            for target in edges.get(pending_strict.pop(), ()):
                if target not in strict_reachable:
                    strict_reachable.add(target)
                    pending_strict.append(target)
        pending = list(reachable)
        while pending:
            for target in edges.get(pending.pop(), ()):
                if target not in reachable:
                    reachable.add(target)
                    pending.append(target)
        unlinked = private_methods - reachable
        strict_unlinked = private_methods - strict_reachable
        for client in http_clients:
            symbol = (client.caller_symbol or "").casefold()
            if client.callable_reachability:
                continue
            if symbol in (strict_unlinked if client.call_site_id else unlinked):
                client.callable_reachability = "unverified_private"
            elif (
                client.call_site_id and "::" in symbol and symbol not in strict_reachable
            ):
                client.callable_reachability = "unverified_entry"
            elif client.call_site_id:
                current = symbol
                visited: set[str] = set()
                while current in callers:
                    edges_to_call = [
                        edge for edge in callers[current]
                        if edge.source_symbol.casefold() in strict_reachable
                    ]
                    if (
                        len(edges_to_call) != 1 or current in roots
                        or current in visited or len(visited) >= 16
                    ):
                        client.callable_reachability = "unverified_entry"
                        client.invocation_evidence.clear()
                        break
                    visited.add(current)
                    (edge,) = edges_to_call
                    client.invocation_evidence[0:0] = edge.evidence
                    current = edge.source_symbol.casefold()
        # A routed, first-use typed dependency may enter a final service even if it
        # was not constructed locally. Require a unique direct path through final
        # public methods. Never infer reachability from an advisory graph edge.
        self._link_route_dependencies(
            ast_result, repo_source_id, routes, http_clients, relationships
        )
        framework_detection = self._build_framework_detection(
            ast_result=ast_result,
            composer=composer,
        )
        if self.name == "generic_php" and framework_detection.detected_frameworks:
            limitations.append(
                "Generic PHP analysis fallback was used for detected framework packages; "
                "results reflect framework-neutral AST evidence."
            )

        budgets = provider_work.summary(http_clients)
        if any(b.exhausted for b in budgets):
            limitations.append("Outbound data-flow budget exhausted. See provider diagnostics.")
        coverage = AnalysisCoverageSummary(
            total_files_in_archive=total_files_in_archive,
            analyzed_php_files=ast_result.scanned_files_count,
            excluded_files_count=excluded_files_count,
            # Preserve aggregate incompleteness if no outbound owner finished.
            truncated=ast_result.truncated or bool(budgets and all(b.exhausted for b in budgets)),
            provider_budgets=budgets,
            syntax_error_files=syntax_errors,
            version_mismatch_files=version_mismatches,
            unresolved_dynamic_constructs=dynamic_constructs,
            limitations=list(dict.fromkeys(limitations)),
        )

        return CapabilityMap(
            schema_version="1.0",
            repo_source_id=repo_source_id,
            snapshot_hash=snapshot_hash,
            commit_sha=snapshot_hash,
            framework_detection=framework_detection,
            coverage=coverage,
            routes=routes,
            controllers=controllers,
            services=services,
            persistence_models=persistence,
            external_http_clients=http_clients,
            auth_and_middleware=auth_items,
            validation_rules=validation_items,
            responses_and_errors=responses_errors,
            config_references=config_refs,
            relationships=relationships,
            analysis_warnings=list(dict.fromkeys(warnings)),
            http_fake_tests=http_fake_tests,
        )

    @staticmethod
    def _link_route_dependencies(
        ast: PhpAstScannerResult, repo: str, routes: list[CodeRouteCapability],
        clients: list[ExternalHttpCallCapability],
        relationships: list[ComponentRelationship],
    ) -> None:
        if ast.truncated:
            return
        production = [f for f in ast.files if not is_phpunit_test_path(f.relative_path)]
        classes = [cls for f in production for cls in f.declarations]
        unique = Counter(c.fqn.casefold() for c in classes)
        concrete = {c.fqn for c in classes if c.is_final and not c.is_abstract
                    and unique[c.fqn.casefold()] == 1 and c.kind == "class"}
        public = {
            f"{c.fqn}::{m.name}" for c in classes if unique[c.fqn.casefold()] == 1
            for m in c.methods if m.visibility == "public" and not m.is_static
        }
        outgoing: dict[str, list[tuple[str, list[CodeEvidenceRef]]]] = defaultdict(list)
        callbacks: set[str] = set()
        for source in production:
            if source.parse_errors or source.version_compatibility_mismatch:
                continue
            for tx in source.transactions:
                if tx.source not in public and tx.source not in callbacks:
                    continue
                if unique[tx.source.split("::")[0].casefold()] != 1:
                    continue
                refs = [
                    _ev(repo_source_id=repo, file_path=source.relative_path,
                        line_start=start, line_end=end, symbol_name=symbol,
                        confidence="inferred", excerpt=None)
                    for (start, end), symbol in dict.fromkeys([
                        (tx.definition, tx.source),
                        (tx.transaction, tx.helper or tx.source),
                        (tx.invocation, tx.helper or tx.source),
                    ])
                ]
                callbacks.add(tx.target)
                outgoing[tx.source].append((tx.target, refs))
                relationships.append(ComponentRelationship(
                    source_symbol=tx.source, target_symbol=tx.target,
                    relation="transaction_callback", callback=tx,
                    confidence="inferred", evidence=refs,
                ))
            for call in source.method_calls:
                owner = call.symbol_name
                receiver = call.first_receiver or call.direct_receiver
                if (not owner or (owner not in public and owner not in callbacks)
                        or receiver not in concrete):
                    continue
                target = f"{receiver}::{call.method_name}"
                if (call.dispatch_path != "direct" or call.is_dynamic_target
                        or target not in public or not (
                            call.first_receiver or call.object_expr.startswith("$this->")
                        )):
                    continue
                ref = _ev(
                    repo_source_id=repo, file_path=source.relative_path,
                    line_start=call.line_start, line_end=call.line_end, symbol_name=owner,
                    confidence="inferred", excerpt=call.excerpt,
                )
                outgoing[owner].append((target, [ref]))
        paths: dict[str, list[CodeEvidenceRef]] = {}
        ambiguous: set[str] = set()
        pending = [
            (r.handler_symbol.lstrip("\\"), list(r.evidence)) for r in routes
            if r.handler_symbol and not r.is_dynamic_path and r.evidence
        ]
        while pending:
            owner, path = pending.pop()
            if owner in paths or len(path) > 16:
                ambiguous.add(owner)
                continue
            paths[owner] = path
            pending.extend((t, [*path, *refs]) for t, refs in outgoing.get(owner, ()))
        # Every descendant of a cycle or a multiply reached entry is unverified.
        blocked = list(ambiguous)
        while blocked:
            for target, _ in outgoing.get(blocked.pop(), ()):
                if target not in ambiguous:
                    ambiguous.add(target)
                    blocked.append(target)
        for client in clients:
            name = client.caller_symbol or ""
            if (client.callable_reachability == "unverified_entry" and name in paths
                    and name not in ambiguous
                    and (name.split("::")[0] in concrete or name in callbacks)
                    and len(paths[name]) >= 2):
                client.invocation_evidence = paths[name]
                client.callable_reachability = None

    def _build_framework_detection(
        self,
        *,
        ast_result: PhpAstScannerResult,
        composer: ComposerInspectionResult,
    ) -> FrameworkDetectionSummary:
        pkg_map = {pkg.name.lower(): pkg for pkg in composer.packages}
        detected: list[DetectedFrameworkRecord] = []

        for pkg_key, framework_label in (
            ("laravel/framework", "laravel"),
            ("laravel/lumen-framework", "laravel"),
            ("symfony/framework-bundle", "symfony"),
            ("slim/slim", "slim"),
            ("laminas/laminas-mvc", "laminas"),
        ):
            if pkg_key in pkg_map:
                pkg = pkg_map[pkg_key]
                ev = (
                    [composer.package_evidence[pkg.name]]
                    if pkg.name in composer.package_evidence
                    else []
                )
                detected.append(
                    DetectedFrameworkRecord(
                        name=framework_label,
                        version_constraint=pkg.version_constraint,
                        confidence="documented",
                        evidence=ev,
                    )
                )

        return FrameworkDetectionSummary(
            primary_framework=self._primary_framework_name(),
            php_version_constraint=composer.declared_php_constraint,
            parser_target_php_version=ast_result.target_php_version,
            parser_runtime_php_version=ast_result.php_runtime_version,
            nikic_parser_version=ast_result.nikic_version,
            php_version_resolution_status=composer.resolution_status,
            detected_frameworks=detected,
            composer_packages=composer.packages,
        )

    def _collect_file_routes(
        self,
        *,
        file_ast: PhpParsedFileAst,
        repo_source_id: str,
        resolver: SymbolResolver,
        routes: list[CodeRouteCapability],
        route_handler_classes: set[str],
        relationships: list[ComponentRelationship],
        dynamic_constructs: list[DynamicConstructRecord],
    ) -> None:
        # 1. Router object/static calls ($router->get('/x', ...), $router->map(['GET','POST'], ...))
        router_candidates: list[
            tuple[
                list[str],
                str | None,
                str | None,
                bool,
                bool,
                str | None,
                list[str],
                int,
                int,
                str,
                str | None,
            ]
        ] = []

        for mc in file_ast.method_calls:
            m_lower = mc.method_name.lower()
            if m_lower not in _ROUTE_METHODS:
                continue
            is_router_target = mc.is_group_router_var or bool(_ROUTER_OBJ_RE.search(mc.object_expr))
            if not is_router_target or _ROUTER_FALSE_POSITIVE_RE.search(mc.object_expr):
                continue
            if m_lower == "map" and mc.first_str_arg and mc.first_str_arg.startswith("array("):
                inner = mc.first_str_arg[6:-1]
                methods = [p.strip().upper() for p in inner.split(",") if p.strip()] or ["ANY"]
                path_arg = mc.second_str_arg
                handler_arg = mc.all_str_args[2] if len(mc.all_str_args) >= 3 else None
            else:
                methods = [m_lower.upper()]
                path_arg = mc.first_str_arg
                handler_arg = mc.second_str_arg
            router_candidates.append(
                (
                    methods,
                    mc.literal_route_path if mc.literal_route_path is not None else path_arg,
                    handler_arg,
                    mc.has_dynamic_arg and mc.literal_route_path is None,
                    mc.resolved_from_local,
                    mc.route_prefix,
                    mc.route_middleware,
                    mc.line_start,
                    mc.line_end,
                    mc.excerpt,
                    mc.symbol_name,
                )
            )

        for sc in file_ast.static_calls:
            m_lower = sc.method_name.lower()
            if m_lower not in _ROUTE_METHODS or "route" not in sc.class_name.lower():
                continue
            if m_lower == "map" and sc.first_str_arg and sc.first_str_arg.startswith("array("):
                inner = sc.first_str_arg[6:-1]
                methods = [p.strip().upper() for p in inner.split(",") if p.strip()] or ["ANY"]
                path_arg = sc.second_str_arg
                handler_arg = sc.all_str_args[2] if len(sc.all_str_args) >= 3 else None
            else:
                methods = [m_lower.upper()]
                path_arg = sc.first_str_arg
                handler_arg = sc.second_str_arg
            router_candidates.append(
                (
                    methods,
                    sc.literal_route_path if sc.literal_route_path is not None else path_arg,
                    handler_arg,
                    sc.has_dynamic_arg and sc.literal_route_path is None,
                    sc.resolved_from_local,
                    sc.route_prefix,
                    sc.route_middleware,
                    sc.line_start,
                    sc.line_end,
                    sc.excerpt,
                    sc.symbol_name,
                )
            )

        for (
            methods,
            raw_path,
            handler_arg,
            has_dyn,
            resolved_local,
            route_prefix,
            route_mw_list,
            ls,
            le,
            excerpt,
            caller_sym,
        ) in router_candidates:
            handler_sym, handler_cls, handler_conf = resolver.resolve_handler_hint(
                handler_arg, file_ast
            )
            if handler_cls:
                route_handler_classes.add(handler_cls.lstrip("\\"))

            clean_middlewares = [
                masked_mw
                for mw in route_mw_list
                if (masked_mw := (redact_php_evidence(mw, max_length=120) or "").strip())
            ]
            auth_mw_guards = [mw for mw in clean_middlewares if _AUTH_MIDDLEWARE_RE.search(mw)]

            joined_path = (
                _join_route_prefix(route_prefix, raw_path)
                if raw_path and raw_path.startswith("/")
                else raw_path
            )
            is_static_path = bool(
                joined_path
                and joined_path.startswith("/")
                and "{dyn}" not in joined_path
                and not has_dyn
            )

            for method_upper in methods:
                if is_static_path and joined_path is not None:
                    route_conf: FactConfidence = "documented"
                    ev = _ev(
                        repo_source_id=repo_source_id,
                        file_path=file_ast.relative_path,
                        line_start=ls,
                        line_end=le,
                        symbol_name=handler_sym or caller_sym,
                        confidence=route_conf,
                        excerpt=excerpt,
                    )
                    routes.append(
                        CodeRouteCapability(
                            method=method_upper,
                            path=joined_path,
                            is_dynamic_path=False,
                            handler_symbol=handler_sym,
                            middleware=list(clean_middlewares),
                            auth_guards=list(auth_mw_guards),
                            implementation_status="explicitly_implemented"
                            if handler_sym or handler_arg is not None
                            else "partially_implemented",
                            confidence=route_conf,
                            evidence=[ev],
                        )
                    )
                    if handler_sym:
                        relationships.append(
                            ComponentRelationship(
                                source_symbol=f"{method_upper} {joined_path}",
                                relation="routes_to",
                                target_symbol=handler_sym,
                                confidence=handler_conf,
                                evidence=[ev],
                            )
                        )
                else:
                    dyn_path = (
                        redact_php_evidence(joined_path, max_length=180)
                        if joined_path
                        else "<dynamic>"
                    ) or "<dynamic>"
                    ev = _ev(
                        repo_source_id=repo_source_id,
                        file_path=file_ast.relative_path,
                        line_start=ls,
                        line_end=le,
                        symbol_name=handler_sym or caller_sym,
                        confidence="inferred",
                        excerpt=excerpt,
                    )
                    routes.append(
                        CodeRouteCapability(
                            method=method_upper,
                            path=dyn_path,
                            is_dynamic_path=True,
                            handler_symbol=handler_sym,
                            middleware=list(clean_middlewares),
                            auth_guards=list(auth_mw_guards),
                            implementation_status="inferred",
                            confidence="inferred",
                            evidence=[ev],
                        )
                    )
                    reason_detail = (
                        "local concatenation" if resolved_local else "dynamic expression"
                    )
                    dynamic_constructs.append(
                        DynamicConstructRecord(
                            file_path=file_ast.relative_path,
                            line=ls,
                            kind="dynamic_route",
                            reason=redact_php_evidence(
                                f"Route path for {method_upper} uses {reason_detail} ({dyn_path}).",
                                max_length=220,
                            ),
                        )
                    )

        # 2. PHP 8 route attributes on classes / methods (#[Route('/x', methods: ['POST'])])
        for decl in file_ast.declarations:
            class_prefix: str | None = None
            for attr in decl.attributes:
                if attr.name.lower().endswith("route") and attr.str_args:
                    cand = attr.named_args.get("path") or attr.str_args[0]
                    if cand.startswith("/"):
                        class_prefix = cand
            for method in decl.methods:
                for attr in method.attributes:
                    attr_short = attr.name.rsplit("\\", 1)[-1].lower()
                    if attr_short not in {"route", "get", "post", "put", "patch", "delete"}:
                        continue
                    raw_attr_path = attr.named_args.get("path") or (
                        attr.str_args[0] if attr.str_args else None
                    )
                    if not raw_attr_path or not raw_attr_path.startswith("/"):
                        continue
                    full_path = _join_route_prefix(class_prefix, raw_attr_path)
                    if attr_short != "route":
                        attr_methods = [attr_short.upper()]
                    else:
                        raw_m = attr.named_args.get("methods", "")
                        if raw_m.startswith("array(") and raw_m.endswith(")"):
                            attr_methods = [
                                p.strip().upper() for p in raw_m[6:-1].split(",") if p.strip()
                            ] or ["ANY"]
                        elif raw_m:
                            attr_methods = [raw_m.upper()]
                        else:
                            attr_methods = ["ANY"]

                    handler_sym = f"{decl.fqn}::{method.name}"
                    route_handler_classes.add(decl.fqn.lstrip("\\"))
                    ev = _ev(
                        repo_source_id=repo_source_id,
                        file_path=file_ast.relative_path,
                        line_start=attr.line_start,
                        line_end=attr.line_end,
                        symbol_name=handler_sym,
                        confidence="documented",
                        excerpt=f"#[{attr.name}('{full_path}')] {handler_sym}",
                    )
                    for m_up in attr_methods:
                        routes.append(
                            CodeRouteCapability(
                                method=m_up,
                                path=full_path,
                                is_dynamic_path="{" in full_path,
                                handler_symbol=handler_sym,
                                implementation_status="explicitly_implemented",
                                confidence="documented",
                                evidence=[ev],
                            )
                        )
                        relationships.append(
                            ComponentRelationship(
                                source_symbol=f"{m_up} {full_path}",
                                relation="routes_to",
                                target_symbol=handler_sym,
                                confidence="documented",
                                evidence=[ev],
                            )
                        )

        # 3. Switch / match / equality branches on REQUEST_METHOD & REQUEST_URI
        http_methods_seen = [
            b
            for b in file_ast.route_branches
            if b.case_value.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
        ]
        path_branches = [b for b in file_ast.route_branches if b.case_value.startswith("/")]
        for pb in path_branches:
            matched_method = None
            best_dist = 10_000
            for mb in http_methods_seen:
                if mb.symbol_name == pb.symbol_name:
                    dist = abs(pb.line_start - mb.line_start)
                    if dist < best_dist:
                        best_dist = dist
                        matched_method = mb.case_value.upper()

            ev = _ev(
                repo_source_id=repo_source_id,
                file_path=file_ast.relative_path,
                line_start=pb.line_start,
                line_end=pb.line_end,
                symbol_name=pb.symbol_name,
                confidence="documented" if matched_method else "inferred",
                excerpt=pb.excerpt,
            )
            routes.append(
                CodeRouteCapability(
                    method=matched_method or "ANY",
                    path=pb.case_value,
                    is_dynamic_path=False,
                    handler_symbol=pb.symbol_name,
                    implementation_status="explicitly_implemented"
                    if matched_method
                    else "partially_implemented",
                    confidence="documented" if matched_method else "inferred",
                    evidence=[ev],
                )
            )

        # 4. Regex URI dispatch (`preg_match('#^/tenants/([a-z0-9]+)/status$#', $uri)`)
        has_uri_sg = any(
            sg.superglobal == "$_SERVER" and sg.key == "REQUEST_URI"
            for sg in file_ast.superglobal_accesses
        )
        if has_uri_sg and not path_branches:
            for fc in file_ast.function_calls:
                if fc.function_name.lower() != "preg_match" or not fc.first_str_arg:
                    continue
                norm_regex_path = _normalize_preg_route(fc.first_str_arg)
                if norm_regex_path:
                    ev = _ev(
                        repo_source_id=repo_source_id,
                        file_path=file_ast.relative_path,
                        line_start=fc.line_start,
                        line_end=fc.line_end,
                        symbol_name=fc.symbol_name,
                        confidence="inferred",
                        excerpt=fc.excerpt,
                    )
                    routes.append(
                        CodeRouteCapability(
                            method="ANY",
                            path=norm_regex_path,
                            is_dynamic_path=True,
                            handler_symbol=fc.symbol_name,
                            implementation_status="inferred",
                            confidence="inferred",
                            evidence=[ev],
                        )
                    )
                dynamic_constructs.append(
                    DynamicConstructRecord(
                        file_path=file_ast.relative_path,
                        line=fc.line_start,
                        kind="dynamic_route",
                        reason=(
                            "REQUEST_URI matched dynamically via regex/preg_match; "
                            "concrete route set inferred."
                        ),
                    )
                )

    def _collect_controllers_and_services(
        self,
        *,
        file_ast: PhpParsedFileAst,
        repo_source_id: str,
        resolver: SymbolResolver,
        route_handler_classes: set[str],
        controllers: list[ControllerCapability],
        services: list[ServiceCapability],
        relationships: list[ComponentRelationship],
        dynamic_constructs: list[DynamicConstructRecord],
        warnings: list[str],
    ) -> None:
        calls_by_symbol: dict[str, int] = defaultdict(int)
        for mc in file_ast.method_calls:
            if mc.symbol_name:
                calls_by_symbol[mc.symbol_name] += 1
            if mc.is_dynamic_target:
                dynamic_constructs.append(
                    DynamicConstructRecord(
                        file_path=file_ast.relative_path,
                        line=mc.line_start,
                        kind="dynamic_call",
                        reason=f"Dynamic method dispatch on {mc.object_expr}->{mc.method_name}().",
                    )
                )
            elif mc.symbol_name:
                if mc.local_receiver_class:
                    target_sym = resolver.resolve_local_receiver_call(
                        mc.local_receiver_class,
                        mc.method_name,
                        private_this=mc.local_receiver_is_this,
                    )
                    target_conf: FactConfidence = "documented"
                else:
                    target_sym, target_conf = resolver.resolve_property_call_target(
                        object_expr=mc.object_expr,
                        method_name=mc.method_name,
                        enclosing_symbol=mc.symbol_name,
                    )
                if target_sym:
                    relationships.append(
                        ComponentRelationship(
                            source_symbol=mc.symbol_name,
                            relation="calls",
                            target_symbol=target_sym,
                            confidence=target_conf,
                            dispatch_evidence=(
                                "bounded_local"
                                if mc.local_receiver_class
                                and mc.dispatch_path in {None, "direct"} else None
                            ),
                            evidence=[
                                _ev(
                                    repo_source_id=repo_source_id,
                                    file_path=file_ast.relative_path,
                                    line_start=mc.line_start,
                                    line_end=mc.line_end,
                                    symbol_name=mc.symbol_name,
                                    confidence=target_conf,
                                    excerpt=mc.excerpt,
                                )
                            ],
                        )
                    )

        for fc in file_ast.function_calls:
            if fc.symbol_name:
                calls_by_symbol[fc.symbol_name] += 1
            fn_low = fc.function_name.lower()
            if fc.is_dynamic_target or fn_low in {"call_user_func", "call_user_func_array", "eval"}:
                dynamic_constructs.append(
                    DynamicConstructRecord(
                        file_path=file_ast.relative_path,
                        line=fc.line_start,
                        kind="dynamic_call" if fn_low != "include" else "dynamic_include",
                        reason=(
                            f"Dynamic PHP construct `{fc.function_name}` "
                            "cannot be resolved statically."
                        ),
                    )
                )

        for inst in file_ast.instantiations:
            if inst.symbol_name:
                calls_by_symbol[inst.symbol_name] += 1
            if inst.is_dynamic_target:
                dynamic_constructs.append(
                    DynamicConstructRecord(
                        file_path=file_ast.relative_path,
                        line=inst.line_start,
                        kind="dynamic_instantiation",
                        reason=(
                            "Dynamic class instantiation `new $class()` "
                            "cannot be resolved statically."
                        ),
                    )
                )

        for decl in file_ast.declarations:
            deps: list[str] = []
            dep_confs: dict[str, FactConfidence] = {}
            for prop in decl.properties:
                if prop.type_hint and prop.type_hint not in {
                    "string",
                    "int",
                    "float",
                    "bool",
                    "array",
                    "mixed",
                    "callable",
                }:
                    res_t, t_conf = resolver.resolve_class_ref(prop.type_hint, file_ast)
                    if res_t not in deps:
                        deps.append(res_t)
                        dep_confs[res_t] = t_conf

            for method in decl.methods:
                if method.name == "__construct":
                    for param in method.params:
                        raw_hint = param.type_hint or method.docblock_types.get(param.name)
                        if not raw_hint or raw_hint in {
                            "string",
                            "int",
                            "float",
                            "bool",
                            "array",
                            "mixed",
                            "callable",
                        }:
                            continue
                        res_t, t_conf = resolver.resolve_class_ref(raw_hint, file_ast)
                        if not param.type_hint:
                            t_conf = "inferred"
                        if res_t not in deps:
                            deps.append(res_t)
                            dep_confs[res_t] = t_conf

            # Check non-trivial behavior: use AST flag when present, else non-stub calls
            has_real_behavior = False
            for m in decl.methods:
                if m.has_non_trivial_body is True:
                    has_real_behavior = True
                    break
                if (
                    m.has_non_trivial_body is None
                    and m.body_stmt_count > 0
                    and calls_by_symbol.get(f"{decl.fqn}::{m.name}", 0) > 0
                ):
                    has_real_behavior = True
                    break

            short_lower = decl.name.lower()
            norm_fqn = decl.fqn.lstrip("\\")
            is_bound_handler = (
                norm_fqn in route_handler_classes or decl.name in route_handler_classes
            )
            is_controller_role = is_bound_handler or short_lower.endswith(("controller", "handler"))

            ev = _ev(
                repo_source_id=repo_source_id,
                file_path=file_ast.relative_path,
                line_start=decl.line_start,
                line_end=decl.line_end,
                symbol_name=decl.fqn,
                confidence="documented" if has_real_behavior else "inferred",
                excerpt=f"{decl.kind} {decl.name}"
                + (f" extends {decl.extends}" if decl.extends else ""),
            )

            for dep in deps:
                relationships.append(
                    ComponentRelationship(
                        source_symbol=decl.fqn,
                        relation="injects",
                        target_symbol=dep,
                        confidence=dep_confs.get(dep, "documented"),
                        evidence=[ev],
                    )
                )

            if decl.kind == "interface":
                impl_status: ImplementationStatus = "inferred"
                conf: FactConfidence = "inferred"
            elif decl.kind == "trait" or decl.is_abstract:
                impl_status = "partially_implemented" if has_real_behavior else "inferred"
                conf = "documented" if has_real_behavior else "inferred"
            elif not has_real_behavior:
                impl_status = "inferred"
                conf = "inferred"
                warnings.append(
                    f"Class {decl.fqn} in {file_ast.relative_path} lacks concrete method "
                    "statements/calls; classified as 'inferred'."
                )
            elif is_controller_role and not is_bound_handler and not routes_in_file(file_ast):
                impl_status = "partially_implemented"
                conf = "documented"
            else:
                impl_status = "explicitly_implemented"
                conf = "documented"

            if is_controller_role and decl.kind == "class":
                method_summaries = [
                    ControllerMethodSummary(
                        name=m.name,
                        visibility=m.visibility,
                        parameters=[
                            f"{p.type_hint} ${p.name}".strip() if p.type_hint else f"${p.name}"
                            for p in m.params
                        ],
                        return_type=m.return_type,
                        line_start=m.line_start,
                        line_end=m.line_end,
                    )
                    for m in decl.methods
                ]
                controllers.append(
                    ControllerCapability(
                        class_fqn=decl.fqn,
                        file_path=file_ast.relative_path,
                        methods=method_summaries,
                        dependencies=deps,
                        implementation_status=impl_status,
                        confidence=conf,
                        evidence=[ev],
                    )
                )
            else:
                public_methods = [
                    m.name
                    for m in decl.methods
                    if m.visibility == "public" and m.name != "__construct"
                ]
                services.append(
                    ServiceCapability(
                        class_fqn=decl.fqn,
                        file_path=file_ast.relative_path,
                        injected_dependencies=deps,
                        public_methods=public_methods,
                        implementation_status=impl_status,
                        confidence=conf,
                        evidence=[ev],
                    )
                )

        for fn in file_ast.functions:
            fn_sym = f"{fn.fqn}()"
            fn_has_behavior = (
                fn.has_non_trivial_body
                if fn.has_non_trivial_body is not None
                else (fn.body_stmt_count > 0 and calls_by_symbol.get(fn_sym, 0) > 0)
            )
            services.append(
                ServiceCapability(
                    class_fqn=fn_sym,
                    file_path=file_ast.relative_path,
                    injected_dependencies=[],
                    public_methods=[fn.name],
                    implementation_status="explicitly_implemented"
                    if fn_has_behavior
                    else "inferred",
                    confidence="documented" if fn_has_behavior else "inferred",
                    evidence=[
                        _ev(
                            repo_source_id=repo_source_id,
                            file_path=file_ast.relative_path,
                            line_start=fn.line_start,
                            line_end=fn.line_end,
                            symbol_name=fn_sym,
                            confidence="documented" if fn_has_behavior else "inferred",
                            excerpt=f"function {fn.name}(...)",
                        )
                    ],
                )
            )

    def _collect_auth_and_middleware(
        self,
        *,
        file_ast: PhpParsedFileAst,
        repo_source_id: str,
        auth_items: list[AuthMiddlewareCapability],
        relationships: list[ComponentRelationship],
    ) -> None:
        # Per-symbol verification evidence (never bleed across unrelated methods in same file!)
        crypto_symbols: set[str] = set()
        str_check_symbols: set[str] = set()
        throw_or_exit_symbols: set[str] = set()

        for fc in file_ast.function_calls:
            fn_low = fc.function_name.lower()
            sym = fc.symbol_name or "__top__"
            if fn_low in {"hash_equals", "hash_hmac", "password_verify", "openssl_verify"}:
                crypto_symbols.add(sym)
            elif fn_low in {"str_starts_with", "substr", "preg_match", "explode"}:
                str_check_symbols.add(sym)
            elif (
                fn_low == "exit"
                or fn_low == "http_response_code"
                and fc.first_str_arg in {"401", "403"}
            ):
                throw_or_exit_symbols.add(sym)

        for th in file_ast.throw_statements:
            throw_or_exit_symbols.add(th.symbol_name or "__top__")

        def _is_verified(symbol_name: str | None) -> bool:
            sym = symbol_name or "__top__"
            return sym in crypto_symbols or sym in str_check_symbols or sym in throw_or_exit_symbols

        for sg in file_ast.superglobal_accesses:
            if sg.superglobal == "$_SESSION":
                verified = (sg.symbol_name or "__top__") in throw_or_exit_symbols or (
                    sg.symbol_name or "__top__"
                ) in crypto_symbols
                auth_items.append(
                    AuthMiddlewareCapability(
                        kind="session",
                        name=f"Session Auth ({sg.key or 'session'})",
                        header_or_mechanism=f"$_SESSION[{sg.key or '*'}]",
                        enforcement_scope=sg.symbol_name or file_ast.relative_path,
                        implementation_status="explicitly_implemented"
                        if verified
                        else "partially_implemented",
                        confidence="documented" if verified else "inferred",
                        evidence=[
                            _ev(
                                repo_source_id=repo_source_id,
                                file_path=file_ast.relative_path,
                                line_start=sg.line_start,
                                line_end=sg.line_end,
                                symbol_name=sg.symbol_name,
                                confidence="documented",
                                excerpt=sg.excerpt,
                            )
                        ],
                    )
                )
                continue

            if sg.superglobal != "$_SERVER" or not sg.key:
                continue
            key_u = sg.key.upper()
            if key_u == "HTTP_AUTHORIZATION":
                verified = _is_verified(sg.symbol_name)
                auth_items.append(
                    AuthMiddlewareCapability(
                        kind="bearer",
                        name="HTTP Authorization Header",
                        header_or_mechanism="Authorization",
                        enforcement_scope=sg.symbol_name or file_ast.relative_path,
                        implementation_status="explicitly_implemented"
                        if verified
                        else "partially_implemented",
                        confidence="documented" if verified else "inferred",
                        evidence=[
                            _ev(
                                repo_source_id=repo_source_id,
                                file_path=file_ast.relative_path,
                                line_start=sg.line_start,
                                line_end=sg.line_end,
                                symbol_name=sg.symbol_name,
                                confidence="documented",
                                excerpt=sg.excerpt,
                            )
                        ],
                    )
                )
            elif "API_KEY" in key_u:
                verified = _is_verified(sg.symbol_name)
                auth_items.append(
                    AuthMiddlewareCapability(
                        kind="api_key",
                        name=key_u,
                        header_or_mechanism=key_u.replace("HTTP_", "").replace("_", "-"),
                        enforcement_scope=sg.symbol_name or file_ast.relative_path,
                        implementation_status="explicitly_implemented"
                        if verified
                        else "partially_implemented",
                        confidence="documented",
                        evidence=[
                            _ev(
                                repo_source_id=repo_source_id,
                                file_path=file_ast.relative_path,
                                line_start=sg.line_start,
                                line_end=sg.line_end,
                                symbol_name=sg.symbol_name,
                                confidence="documented",
                                excerpt=sg.excerpt,
                            )
                        ],
                    )
                )
            elif key_u in {"PHP_AUTH_USER", "PHP_AUTH_PW"}:
                verified = (sg.symbol_name or "__top__") in crypto_symbols or (
                    sg.symbol_name or "__top__"
                ) in throw_or_exit_symbols
                auth_items.append(
                    AuthMiddlewareCapability(
                        kind="basic",
                        name="HTTP Basic Auth",
                        header_or_mechanism="Authorization: Basic",
                        enforcement_scope=sg.symbol_name or file_ast.relative_path,
                        implementation_status="explicitly_implemented"
                        if verified
                        else "partially_implemented",
                        confidence="documented",
                        evidence=[
                            _ev(
                                repo_source_id=repo_source_id,
                                file_path=file_ast.relative_path,
                                line_start=sg.line_start,
                                line_end=sg.line_end,
                                symbol_name=sg.symbol_name,
                                confidence="documented",
                                excerpt=sg.excerpt,
                            )
                        ],
                    )
                )

        for mc in file_ast.method_calls:
            m_low = mc.method_name.lower()
            if m_low in {"getheaderline", "getheader", "header"} and mc.first_str_arg:
                hdr = mc.first_str_arg.lower()
                if hdr in {
                    "authorization",
                    "x-api-key",
                    "x-auth-token",
                    "x-signature",
                    "x-webhook-signature",
                    "x-hub-signature-256",
                    "stripe-signature",
                }:
                    kind: Literal["bearer", "api_key", "hmac"] = (
                        "api_key"
                        if ("key" in hdr or "token" in hdr)
                        else ("hmac" if "sig" in hdr else "bearer")
                    )
                    verified = _is_verified(mc.symbol_name)
                    auth_items.append(
                        AuthMiddlewareCapability(
                            kind=kind,
                            name=f"Header Check ({mc.first_str_arg})",
                            header_or_mechanism=mc.first_str_arg,
                            enforcement_scope=mc.symbol_name or file_ast.relative_path,
                            implementation_status="explicitly_implemented"
                            if verified
                            else "partially_implemented",
                            confidence="documented",
                            evidence=[
                                _ev(
                                    repo_source_id=repo_source_id,
                                    file_path=file_ast.relative_path,
                                    line_start=mc.line_start,
                                    line_end=mc.line_end,
                                    symbol_name=mc.symbol_name,
                                    confidence="documented",
                                    excerpt=mc.excerpt,
                                )
                            ],
                        )
                    )
            elif m_low == "middleware" and mc.all_str_args:
                mw_name = mc.first_str_arg or "middleware"
                ev = _ev(
                    repo_source_id=repo_source_id,
                    file_path=file_ast.relative_path,
                    line_start=mc.line_start,
                    line_end=mc.line_end,
                    symbol_name=mc.symbol_name,
                    confidence="documented",
                    excerpt=mc.excerpt,
                )
                auth_items.append(
                    AuthMiddlewareCapability(
                        kind="custom",
                        name=mw_name,
                        header_or_mechanism=mw_name,
                        enforcement_scope="route_middleware",
                        implementation_status="partially_implemented",
                        confidence="documented",
                        evidence=[ev],
                    )
                )
                if mc.symbol_name:
                    relationships.append(
                        ComponentRelationship(
                            source_symbol=mc.symbol_name,
                            relation="protected_by",
                            target_symbol=mw_name,
                            confidence="documented",
                            evidence=[ev],
                        )
                    )

        for fc in file_ast.function_calls:
            fn_low = fc.function_name.lower()
            if fn_low == "hash_hmac":
                auth_items.append(
                    AuthMiddlewareCapability(
                        kind="hmac",
                        name=f"HMAC ({fc.first_str_arg or 'unknown'})",
                        header_or_mechanism=fc.first_str_arg or "HMAC",
                        enforcement_scope=fc.symbol_name or file_ast.relative_path,
                        implementation_status="explicitly_implemented",
                        confidence="documented",
                        evidence=[
                            _ev(
                                repo_source_id=repo_source_id,
                                file_path=file_ast.relative_path,
                                line_start=fc.line_start,
                                line_end=fc.line_end,
                                symbol_name=fc.symbol_name,
                                confidence="documented",
                                excerpt=fc.excerpt,
                            )
                        ],
                    )
                )
            elif fn_low in {"getallheaders", "apache_request_headers"}:
                verified = _is_verified(fc.symbol_name)
                auth_items.append(
                    AuthMiddlewareCapability(
                        kind="custom",
                        name="HTTP Request Headers Inspection",
                        header_or_mechanism=fn_low,
                        enforcement_scope=fc.symbol_name or file_ast.relative_path,
                        implementation_status="explicitly_implemented"
                        if verified
                        else "partially_implemented",
                        confidence="inferred",
                        evidence=[
                            _ev(
                                repo_source_id=repo_source_id,
                                file_path=file_ast.relative_path,
                                line_start=fc.line_start,
                                line_end=fc.line_end,
                                symbol_name=fc.symbol_name,
                                confidence="inferred",
                                excerpt=fc.excerpt,
                            )
                        ],
                    )
                )

    def _collect_validation(
        self,
        *,
        file_ast: PhpParsedFileAst,
        repo_source_id: str,
        validation_items: list[ValidationCapability],
    ) -> None:
        by_symbol: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        ev_by_symbol: dict[str, list[CodeEvidenceRef]] = defaultdict(list)

        input_reading_symbols: set[str] = {
            sg.symbol_name or "__top__"
            for sg in file_ast.superglobal_accesses
            if sg.superglobal in {"$_GET", "$_POST", "$_REQUEST"}
        }
        for fc in file_ast.function_calls:
            if (
                fc.function_name.lower() == "file_get_contents"
                and fc.first_str_arg == "php://input"
            ):
                input_reading_symbols.add(fc.symbol_name or "__top__")
        for mc in file_ast.method_calls:
            if mc.method_name.lower() in {"getparsedbody", "getqueryparams", "input", "all"}:
                input_reading_symbols.add(mc.symbol_name or "__top__")

        validation_fns = {
            "empty": "required",
            "isset": "present",
            "filter_var": "filter_var",
            "filter_input": "filter_input",
            "is_numeric": "numeric",
            "is_int": "integer",
            "is_string": "string",
            "is_array": "array",
            "preg_match": "regex",
            "in_array": "enum",
            "ctype_digit": "digits",
            "strlen": "length",
            "mb_strlen": "length",
        }

        for fc in file_ast.function_calls:
            fn_low = fc.function_name.lower()
            if fn_low not in validation_fns:
                continue
            sym_key = fc.symbol_name or file_ast.relative_path
            rule_label = validation_fns[fn_low]
            candidate_args = (
                fc.all_str_args
                if fn_low == "isset" and fc.all_str_args
                else [fc.first_str_arg or ""]
            )
            for arg0 in candidate_args:
                if not arg0:
                    continue
                if arg0.startswith(("$this->", "$_SESSION", "$_COOKIE", "$_ENV")):
                    continue
                field_match = _FIELD_KEY_RE.search(arg0)
                if field_match:
                    field_name = field_match.group(1)
                elif fc.second_str_arg and fn_low == "filter_input":
                    field_name = fc.second_str_arg
                elif "[" in arg0:
                    keys = _ARRAY_KEY_CHAIN_RE.findall(arg0)
                    if not keys:
                        continue
                    field_name = ".".join(keys)
                else:
                    clean_var = arg0.lstrip("$").strip("'")
                    if clean_var.lower() in _NON_INPUT_VAR_NAMES:
                        continue
                    if (fc.symbol_name or "__top__") not in input_reading_symbols and fn_low in {
                        "empty",
                        "isset",
                        "is_array",
                    }:
                        continue
                    field_name = clean_var or "input"

                if rule_label not in by_symbol[sym_key][field_name]:
                    by_symbol[sym_key][field_name].append(rule_label)
                if len(ev_by_symbol[sym_key]) < 5:
                    ev_by_symbol[sym_key].append(
                        _ev(
                            repo_source_id=repo_source_id,
                            file_path=file_ast.relative_path,
                            line_start=fc.line_start,
                            line_end=fc.line_end,
                            symbol_name=fc.symbol_name,
                            confidence="documented",
                            excerpt=fc.excerpt,
                        )
                    )

        for fc in file_ast.function_calls:
            if fc.function_name.lower() == "array_key_exists" and fc.first_str_arg:
                sym_key = fc.symbol_name or file_ast.relative_path
                if (
                    fc.symbol_name or "__top__"
                ) not in input_reading_symbols and "validator" not in (
                    fc.symbol_name or ""
                ).lower():
                    continue
                if "required_key" not in by_symbol[sym_key][fc.first_str_arg]:
                    by_symbol[sym_key][fc.first_str_arg].append("required_key")
                if len(ev_by_symbol[sym_key]) < 5:
                    ev_by_symbol[sym_key].append(
                        _ev(
                            repo_source_id=repo_source_id,
                            file_path=file_ast.relative_path,
                            line_start=fc.line_start,
                            line_end=fc.line_end,
                            symbol_name=fc.symbol_name,
                            confidence="documented",
                            excerpt=fc.excerpt,
                        )
                    )

        for sym_key, rules_map in by_symbol.items():
            validation_items.append(
                ValidationCapability(
                    target_symbol=sym_key,
                    rules_by_field={k: v for k, v in rules_map.items()},
                    implementation_status="explicitly_implemented",
                    confidence="documented",
                    evidence=ev_by_symbol[sym_key],
                )
            )

    def _collect_persistence(
        self,
        *,
        file_ast: PhpParsedFileAst,
        repo_source_id: str,
        resolver: SymbolResolver,
        persistence: list[PersistenceCapability],
        relationships: list[ComponentRelationship],
        dynamic_constructs: list[DynamicConstructRecord],
    ) -> None:
        has_pdo_hint = any(
            inst.class_name.lstrip("\\").lower() == "pdo" for inst in file_ast.instantiations
        ) or any("pdo" in u.fqn.lower() for u in file_ast.use_imports)
        has_mysqli_hint = any(
            inst.class_name.lstrip("\\").lower() == "mysqli" for inst in file_ast.instantiations
        ) or any(fc.function_name.lower().startswith("mysqli_") for fc in file_ast.function_calls)

        # Collect execute(['ref' => ..., 'amt' => ...]) bound column keys per symbol
        bound_cols_by_sym: dict[str, list[str]] = defaultdict(list)
        for mc in file_ast.method_calls:
            m_low = mc.method_name.lower()
            sym = mc.symbol_name or file_ast.relative_path
            if m_low == "execute" and mc.array_keys:
                for k in mc.array_keys:
                    if k not in bound_cols_by_sym[sym]:
                        bound_cols_by_sym[sym].append(k)
            elif m_low in {"bindparam", "bindvalue"} and mc.first_str_arg:
                col = mc.first_str_arg.lstrip(":")
                if col and col not in bound_cols_by_sym[sym]:
                    bound_cols_by_sym[sym].append(col)

        sql_seen_tables: set[str] = set()

        for mc in file_ast.method_calls:
            if mc.method_name.lower() not in {"prepare", "query", "exec"}:
                continue
            obj_low = mc.object_expr.lower()
            # Never misclassify HTTP Request->query('param') as SQL query!
            if re.search(r"(?:^|->|\$)(?:req|request)\b", obj_low):
                continue

            sql_text = mc.first_str_arg
            op_match = _SQL_OP_RE.search(sql_text) if sql_text else None

            # Check property type when `$this->prop->prepare(...)`
            prop_is_db = False
            if mc.object_expr.startswith("$this->") and mc.symbol_name and "::" in mc.symbol_name:
                prop_name = mc.object_expr[len("$this->") :]
                enclosing_cls = mc.symbol_name.split("::", 1)[0]
                prop_type = resolver.get_property_type(enclosing_cls, prop_name)
                if prop_type and prop_type.lstrip("\\").lower() in {"pdo", "mysqli"}:
                    prop_is_db = True

            is_db_obj = (
                prop_is_db
                or any(tok in obj_low for tok in ("pdo", "mysqli"))
                or (
                    (has_pdo_hint or has_mysqli_hint)
                    and any(k in obj_low for k in ("db", "conn", "database"))
                )
            )
            if not is_db_obj and not op_match:
                continue

            is_dyn = mc.has_dynamic_arg or sql_text is None or "{dyn}" in (sql_text or "")
            tables = _SQL_TABLE_RE.findall(sql_text) if sql_text else []
            if tables:
                sql_seen_tables.update(tables)
            primary_table = tables[0] if tables else None

            cols = _extract_sql_columns(sql_text) if sql_text else []
            for bc in bound_cols_by_sym.get(mc.symbol_name or file_ast.relative_path, []):
                if bc not in cols:
                    cols.append(bc)

            style: Literal["pdo", "mysqli"] = (
                "mysqli" if (has_mysqli_hint and not has_pdo_hint) or "mysqli" in obj_low else "pdo"
            )
            ops = [op_match.group(1).upper()] if op_match else ["QUERY"]
            ev = _ev(
                repo_source_id=repo_source_id,
                file_path=file_ast.relative_path,
                line_start=mc.line_start,
                line_end=mc.line_end,
                symbol_name=mc.symbol_name,
                confidence="inferred" if is_dyn else "documented",
                excerpt=mc.excerpt,
            )
            persistence.append(
                PersistenceCapability(
                    entity_name=primary_table or (mc.symbol_name or f"{style}_query"),
                    table_or_collection=primary_table,
                    persistence_style=style,
                    operations=ops,
                    columns_or_fields=cols[:24],
                    is_dynamic_query=is_dyn,
                    implementation_status="inferred" if is_dyn else "explicitly_implemented",
                    confidence="inferred" if is_dyn else "documented",
                    evidence=[ev],
                )
            )
            if mc.symbol_name:
                for tbl in list(dict.fromkeys(tables)):
                    relationships.append(
                        ComponentRelationship(
                            source_symbol=mc.symbol_name,
                            relation="persists",
                            target_symbol=f"table:{tbl}",
                            confidence="documented" if not is_dyn else "inferred",
                            evidence=[ev],
                        )
                    )
            if is_dyn:
                dynamic_constructs.append(
                    DynamicConstructRecord(
                        file_path=file_ast.relative_path,
                        line=mc.line_start,
                        kind="dynamic_sql",
                        reason=(
                            f"Dynamic SQL expression passed to "
                            f"{mc.object_expr}->{mc.method_name}()."
                        ),
                    )
                )

        for fc in file_ast.function_calls:
            fn_low = fc.function_name.lower()
            if fn_low not in {"mysqli_query", "mysqli_prepare"}:
                continue
            sql_text = (
                next((a for a in fc.all_str_args if _SQL_OP_RE.search(a)), None)
                or fc.second_str_arg
            )
            is_dyn = sql_text is None or "{dyn}" in sql_text
            op_match = _SQL_OP_RE.search(sql_text) if sql_text else None
            tables = _SQL_TABLE_RE.findall(sql_text) if sql_text else []
            if tables:
                sql_seen_tables.update(tables)
            primary_table = tables[0] if tables else None
            cols = _extract_sql_columns(sql_text) if sql_text else []
            ev = _ev(
                repo_source_id=repo_source_id,
                file_path=file_ast.relative_path,
                line_start=fc.line_start,
                line_end=fc.line_end,
                symbol_name=fc.symbol_name,
                confidence="inferred" if is_dyn else "documented",
                excerpt=fc.excerpt,
            )
            persistence.append(
                PersistenceCapability(
                    entity_name=primary_table or (fc.symbol_name or "mysqli_query"),
                    table_or_collection=primary_table,
                    persistence_style="mysqli",
                    operations=[op_match.group(1).upper()] if op_match else ["QUERY"],
                    columns_or_fields=cols[:24],
                    is_dynamic_query=is_dyn,
                    implementation_status="inferred" if is_dyn else "explicitly_implemented",
                    confidence="inferred" if is_dyn else "documented",
                    evidence=[ev],
                )
            )
            if fc.symbol_name:
                for tbl in list(dict.fromkeys(tables)):
                    relationships.append(
                        ComponentRelationship(
                            source_symbol=fc.symbol_name,
                            relation="persists",
                            target_symbol=f"table:{tbl}",
                            confidence="documented" if not is_dyn else "inferred",
                            evidence=[ev],
                        )
                    )

        if not sql_seen_tables and (has_pdo_hint or has_mysqli_hint):
            for inst in file_ast.instantiations:
                cls_low = inst.class_name.lstrip("\\").lower()
                if cls_low in {"pdo", "mysqli"}:
                    p_style: Literal["pdo", "mysqli"] = "pdo" if cls_low == "pdo" else "mysqli"
                    persistence.append(
                        PersistenceCapability(
                            entity_name=f"{cls_low}_connection",
                            table_or_collection=None,
                            persistence_style=p_style,
                            operations=["CONNECT"],
                            is_dynamic_query=False,
                            implementation_status="partially_implemented",
                            confidence="documented",
                            evidence=[
                                _ev(
                                    repo_source_id=repo_source_id,
                                    file_path=file_ast.relative_path,
                                    line_start=inst.line_start,
                                    line_end=inst.line_end,
                                    symbol_name=inst.symbol_name,
                                    confidence="documented",
                                    excerpt=inst.excerpt,
                                )
                            ],
                        )
                    )
            for fc in file_ast.function_calls:
                if fc.function_name.lower() == "mysqli_connect":
                    persistence.append(
                        PersistenceCapability(
                            entity_name="mysqli_connection",
                            table_or_collection=None,
                            persistence_style="mysqli",
                            operations=["CONNECT"],
                            is_dynamic_query=False,
                            implementation_status="partially_implemented",
                            confidence="documented",
                            evidence=[
                                _ev(
                                    repo_source_id=repo_source_id,
                                    file_path=file_ast.relative_path,
                                    line_start=fc.line_start,
                                    line_end=fc.line_end,
                                    symbol_name=fc.symbol_name,
                                    confidence="documented",
                                    excerpt=fc.excerpt,
                                )
                            ],
                        )
                    )

    def _collect_external_http(
        self,
        *,
        file_ast: PhpParsedFileAst,
        repo_source_id: str,
        snapshot_hash: str,
        resolver: SymbolResolver,
        http_clients: list[ExternalHttpCallCapability],
        dynamic_constructs: list[DynamicConstructRecord],
    ) -> None:
        # 1. Group procedural cURL calls per (caller_symbol, handle_hint) cleanly
        curl_groups: dict[tuple[str, str], _CurlGroup] = {}
        active_handle_by_sym: dict[str, str] = {}

        for fc in file_ast.function_calls:
            fn_low = fc.function_name.lower()
            if fn_low not in {"curl_init", "curl_setopt", "curl_setopt_array", "curl_exec"}:
                continue
            if fc.source_offset is not None:
                if fn_low in {"curl_init", "curl_exec"}:
                    dynamic_constructs.append(DynamicConstructRecord(
                        file_path=file_ast.relative_path,
                        line=fc.line_start,
                        kind="dynamic_http_target",
                        reason="cURL handle identity and consuming request are not verified.",
                    ))
                continue
            sym_key = fc.symbol_name or file_ast.relative_path
            if fn_low == "curl_init":
                idx = sum(1 for k in curl_groups if k[0] == sym_key) + 1
                handle_key = f"ch#{idx}"
                active_handle_by_sym[sym_key] = handle_key
            else:
                handle_key = active_handle_by_sym.get(sym_key, "ch#1")

            grp = curl_groups.setdefault((sym_key, handle_key), _CurlGroup(line=fc.line_start))
            if grp.ev is None:
                grp.ev = _ev(
                    repo_source_id=repo_source_id,
                    file_path=file_ast.relative_path,
                    line_start=fc.line_start,
                    line_end=fc.line_end,
                    symbol_name=fc.symbol_name,
                    confidence="documented",
                    excerpt=fc.excerpt,
                )

            if fn_low == "curl_init":
                if fc.first_str_arg:
                    grp.url = _normalize_url_or_text(fc.first_str_arg)
                    if fc.has_dynamic_arg or "{dyn}" in fc.first_str_arg:
                        grp.is_dynamic = True
                    grp.ev = _ev(
                        repo_source_id=repo_source_id,
                        file_path=file_ast.relative_path,
                        line_start=fc.line_start,
                        line_end=fc.line_end,
                        symbol_name=fc.symbol_name,
                        confidence="inferred" if grp.is_dynamic else "documented",
                        excerpt=fc.excerpt,
                    )
                elif fc.has_dynamic_arg:
                    grp.is_dynamic = True
            elif fn_low == "curl_setopt" and fc.arg_count >= 3:
                opt = next(
                    (a.upper() for a in fc.all_str_args if a.upper().startswith("CURLOPT_")),
                    (fc.second_str_arg or "").upper(),
                )
                if "CURLOPT_URL" in opt:
                    url_idx = next(
                        (
                            i + 1
                            for i, a in enumerate(fc.all_str_args)
                            if "CURLOPT_URL" in a.upper()
                        ),
                        None,
                    )
                    lit_url = (
                        fc.all_str_args[url_idx]
                        if url_idx is not None
                        and url_idx < len(fc.all_str_args)
                        and fc.all_str_args[url_idx].startswith(("http://", "https://", "/"))
                        else None
                    )
                    if lit_url:
                        grp.url = _normalize_url_or_text(lit_url)
                        if fc.has_dynamic_arg or "{" in lit_url:
                            grp.is_dynamic = True
                    else:
                        grp.is_dynamic = True
                if "CURLOPT_POST" in opt and "CURLOPT_POSTFIELDS" not in opt:
                    grp.method = grp.method or "POST"
                if "CURLOPT_CUSTOMREQUEST" in opt and len(fc.all_str_args) >= 2:
                    grp.method = fc.all_str_args[-1].upper()
                if ("CURLOPT_HTTPHEADER" in opt or "CURLOPT_USERPWD" in opt) and (
                    opt not in grp.auth_hints
                ):
                    grp.auth_hints.append(opt)
            elif fn_low == "curl_setopt_array" and fc.array_kv:
                for opt_k, opt_v in fc.array_kv.items():
                    opt_u = opt_k.upper()
                    if "CURLOPT_URL" in opt_u:
                        if opt_v.startswith(("http://", "https://", "/")):
                            grp.url = _normalize_url_or_text(opt_v)
                            if "{" in opt_v:
                                grp.is_dynamic = True
                        else:
                            grp.is_dynamic = True
                    elif "CURLOPT_POST" in opt_u and "CURLOPT_POSTFIELDS" not in opt_u:
                        grp.method = grp.method or "POST"
                    elif "CURLOPT_CUSTOMREQUEST" in opt_u and opt_v:
                        grp.method = opt_v.upper()
                    elif (
                        "CURLOPT_HTTPHEADER" in opt_u or "CURLOPT_USERPWD" in opt_u
                    ) and opt_u not in grp.auth_hints:
                        grp.auth_hints.append(opt_u)

        for (sym_key, _handle_key), grp in curl_groups.items():
            url_val = grp.url
            is_dyn = grp.is_dynamic or url_val is None
            ev_obj = grp.ev
            if ev_obj is None:
                continue
            http_clients.append(
                ExternalHttpCallCapability(
                    client_library="curl",
                    http_method=grp.method,
                    target_url_or_expr=url_val or "<dynamic>",
                    is_dynamic_target=is_dyn,
                    caller_symbol=sym_key,
                    auth_header_hints=list(grp.auth_hints),
                    implementation_status="inferred" if is_dyn else "explicitly_implemented",
                    confidence="inferred" if is_dyn else "documented",
                    evidence=[ev_obj],
                )
            )
            if is_dyn:
                dynamic_constructs.append(
                    DynamicConstructRecord(
                        file_path=file_ast.relative_path,
                        line=grp.line,
                        kind="dynamic_http_target",
                        reason=(
                            f"cURL target URL in {sym_key} is dynamic or "
                            "resolved outside local literal."
                        ),
                    )
                )

        # 2. Guzzle / PSR-18 / Symfony HTTP client calls (strictly anti-false-positive!)
        class_imports = [item.fqn.lower() for item in file_ast.use_imports if item.kind == "normal"]
        has_guzzle_import = any("guzzlehttp" in imp for imp in class_imports) or any(
            "guzzle" in inst.class_name.lower() for inst in file_ast.instantiations
        )
        has_psr18_import = any(
            any(tok in imp for tok in ("psr\\http\\client", "requestfactoryinterface"))
            for imp in class_imports
        )

        # Track Guzzle base_uri from `new Client(['base_uri' => ...])`
        guzzle_base_uri: str | None = None
        for inst in file_ast.instantiations:
            if (
                "guzzle" in inst.class_name.lower()
                or (has_guzzle_import and inst.class_name.endswith("Client"))
            ) and "base_uri" in inst.array_kv:
                guzzle_base_uri = inst.array_kv["base_uri"].rstrip("/")

        for mc in file_ast.method_calls:
            m_low = mc.method_name.lower()
            if mc.outbound is not None or m_low not in _GUZZLE_METHODS:
                continue
            if m_low in {"request", "createrequest"}:
                http_method = (mc.first_str_arg or "").upper() or None
                raw_url = mc.second_str_arg
            else:
                http_method = None if m_low in {"send", "sendrequest"} else m_low.upper()
                raw_url = mc.first_str_arg
            has_explicit_url = bool(raw_url and raw_url.startswith(("http://", "https://")))
            receiver = mc.receiver_root_class or mc.local_receiver_class
            if receiver and resolver.is_declared_receiver(receiver):
                # A local method or builder name is insufficient evidence of transport.
                if has_explicit_url and mc.object_expr == "{expr:Expr_MethodCall}":
                    dynamic_constructs.append(
                        DynamicConstructRecord(
                            file_path=file_ast.relative_path,
                            line=mc.line_start,
                            kind="dynamic_http_target",
                            reason="The HTTP-like call chain has an unresolved local return type.",
                        )
                    )
                continue
            if _ROUTER_OBJ_RE.search(mc.object_expr):
                continue

            # Resolve typed property when calling `$this->prop->method(...)`
            prop_type_low = ""
            if mc.object_expr.startswith("$this->") and mc.symbol_name and "::" in mc.symbol_name:
                prop_name = mc.object_expr[len("$this->") :]
                prop_type = resolver.get_property_type(mc.symbol_name.split("::", 1)[0], prop_name)
                if prop_type:
                    prop_type_low = prop_type.lower()

            is_typed_http_client = (
                "guzzle" in prop_type_low
                or "httpclient" in prop_type_low
                or "requestfactory" in prop_type_low
                or has_guzzle_import
                or has_psr18_import
            )
            known_receiver = (receiver or "").lower().lstrip("\\")
            guzzle_receiver = known_receiver in {
                "guzzlehttp\\client", "guzzlehttp\\clientinterface",
            }
            psr_receiver = known_receiver == "psr\\http\\client\\clientinterface"
            symfony_receiver = known_receiver in {
                "symfony\\contracts\\httpclient\\httpclientinterface",
                "symfony\\component\\httpclient\\curlhttpclient",
                "symfony\\component\\httpclient\\nativehttpclient",
            }
            verified_dispatch = (
                (guzzle_receiver and m_low != "createrequest")
                or (psr_receiver and m_low == "sendrequest")
                or (symfony_receiver and m_low == "request")
            )
            if mc.source_offset is not None and not verified_dispatch:
                if has_explicit_url:
                    dynamic_constructs.append(
                        DynamicConstructRecord(
                            file_path=file_ast.relative_path,
                            line=mc.line_start,
                            kind="dynamic_http_target",
                            reason="A URL was supplied to an unverified transport receiver.",
                        )
                    )
                continue
            if mc.source_offset is None and not is_typed_http_client and not has_explicit_url:
                # Avoid false positives on `$redisClient->get('key')`, `$container->get()`, etc.
                continue

            if (
                mc.source_offset is None and raw_url and guzzle_base_uri
                and not raw_url.startswith(("http://", "https://"))
            ):
                raw_url = f"{guzzle_base_uri}/{raw_url.lstrip('/')}"

            lib: Literal["guzzle", "psr18", "symfony_http_client", "unknown"] = (
                "psr18"
                if (
                    m_low in {"sendrequest", "createrequest"}
                    or "psr\\http\\client" in prop_type_low
                    or "requestfactory" in prop_type_low
                    or (has_psr18_import and not has_guzzle_import)
                )
                else ("guzzle" if (has_guzzle_import or "guzzle" in prop_type_low) else "unknown")
            )
            if mc.source_offset is not None:
                if guzzle_receiver:
                    lib = "guzzle"
                else:
                    lib = "psr18" if psr_receiver else "symfony_http_client"

            is_dyn = (
                mc.has_dynamic_arg
                or raw_url is None
                or not str(raw_url).startswith(("http://", "https://"))
            )
            auth_hints = [
                h
                for h in ("Authorization", "X-API-Key", "Idempotency-Key")
                if mc.source_offset is None and h.lower() in mc.excerpt.lower()
            ]
            ev_obj = _ev(
                repo_source_id=repo_source_id,
                file_path=file_ast.relative_path,
                line_start=mc.line_start,
                line_end=mc.line_end,
                symbol_name=mc.symbol_name,
                confidence="inferred" if is_dyn else "documented",
                excerpt=mc.excerpt,
            )
            http_clients.append(
                ExternalHttpCallCapability(
                    client_library=lib,
                    http_method=http_method,
                    target_url_or_expr=_normalize_url_or_text(raw_url) or "<dynamic>",
                    is_dynamic_target=is_dyn,
                    caller_symbol=mc.symbol_name or file_ast.relative_path,
                    auth_header_hints=auth_hints,
                    implementation_status="inferred" if is_dyn else "explicitly_implemented",
                    confidence="inferred" if is_dyn else "documented",
                    evidence=[ev_obj],
                    call_site_id=_call_site_id(
                        snapshot_hash, file_ast.relative_path, mc.source_offset
                    ),
                    receiver_identity=receiver if mc.source_offset is not None else None,
                    php_method=mc.method_name if mc.source_offset is not None else None,
                    callable_reachability=(
                        "conditional" if mc.dispatch_path in {"conditional", "unresolved"}
                        else None
                    ),
                )
            )
            if is_dyn:
                dynamic_constructs.append(
                    DynamicConstructRecord(
                        file_path=file_ast.relative_path,
                        line=mc.line_start,
                        kind="dynamic_http_target",
                        reason=(
                            f"HTTP client URL in {mc.object_expr}->{mc.method_name}() "
                            "is dynamic or unresolved."
                        ),
                    )
                )

        # 3. Outbound `file_get_contents('https://...')`
        for fc in file_ast.function_calls:
            if fc.function_name.lower() != "file_get_contents" or not fc.first_str_arg:
                continue
            if not fc.first_str_arg.startswith(("http://", "https://")):
                continue
            is_dyn = fc.has_dynamic_arg or "{" in fc.first_str_arg
            http_clients.append(
                ExternalHttpCallCapability(
                    client_library="unknown",
                    http_method="GET",
                    target_url_or_expr=_normalize_url_or_text(fc.first_str_arg),
                    is_dynamic_target=is_dyn,
                    caller_symbol=fc.symbol_name or file_ast.relative_path,
                    implementation_status="inferred" if is_dyn else "explicitly_implemented",
                    confidence="inferred" if is_dyn else "documented",
                    evidence=[
                        _ev(
                            repo_source_id=repo_source_id,
                            file_path=file_ast.relative_path,
                            line_start=fc.line_start,
                            line_end=fc.line_end,
                            symbol_name=fc.symbol_name,
                            confidence="inferred" if is_dyn else "documented",
                            excerpt=fc.excerpt,
                        )
                    ],
                )
            )

    def _collect_responses_and_errors(
        self,
        *,
        file_ast: PhpParsedFileAst,
        repo_source_id: str,
        responses_errors: list[ResponseErrorCapability],
    ) -> None:
        by_sym: dict[str, _ResponseGroup] = {}

        def _ensure(sym: str) -> _ResponseGroup:
            return by_sym.setdefault(sym, _ResponseGroup())

        for fc in file_ast.function_calls:
            fn_low = fc.function_name.lower()
            sym = fc.symbol_name or file_ast.relative_path
            if fn_low == "http_response_code" and fc.first_str_arg:
                match = _STATUS_CODE_RE.search(fc.first_str_arg)
                if match:
                    entry = _ensure(sym)
                    if match.group(1) not in entry.statuses:
                        entry.statuses.append(match.group(1))
                    entry.ev.append(
                        _ev(
                            repo_source_id=repo_source_id,
                            file_path=file_ast.relative_path,
                            line_start=fc.line_start,
                            line_end=fc.line_end,
                            symbol_name=fc.symbol_name,
                            confidence="documented",
                            excerpt=fc.excerpt,
                        )
                    )
            elif fn_low == "json_encode":
                entry = _ensure(sym)
                if "application/json" not in entry.content_types:
                    entry.content_types.append("application/json")
                if any(
                    k.lower() in {"error", "errors", "message", "code", "detail"}
                    for k in fc.array_keys
                ):
                    for k in fc.array_keys:
                        if k not in entry.error_payload_keys:
                            entry.error_payload_keys.append(k)
                entry.ev.append(
                    _ev(
                        repo_source_id=repo_source_id,
                        file_path=file_ast.relative_path,
                        line_start=fc.line_start,
                        line_end=fc.line_end,
                        symbol_name=fc.symbol_name,
                        confidence="documented",
                        excerpt=fc.excerpt,
                    )
                )
            elif fn_low == "header" and fc.first_str_arg:
                if "json" in fc.first_str_arg.lower():
                    entry = _ensure(sym)
                    if "application/json" not in entry.content_types:
                        entry.content_types.append("application/json")
                http_m = _HEADER_HTTP_STATUS_RE.search(fc.first_str_arg)
                if http_m:
                    entry = _ensure(sym)
                    if http_m.group(1) not in entry.statuses:
                        entry.statuses.append(http_m.group(1))
                    entry.ev.append(
                        _ev(
                            repo_source_id=repo_source_id,
                            file_path=file_ast.relative_path,
                            line_start=fc.line_start,
                            line_end=fc.line_end,
                            symbol_name=fc.symbol_name,
                            confidence="documented",
                            excerpt=fc.excerpt,
                        )
                    )

        for mc in file_ast.method_calls:
            m_low = mc.method_name.lower()
            sym = mc.symbol_name or file_ast.relative_path
            if (
                m_low == "withstatus"
                and mc.first_str_arg
                and _STATUS_CODE_RE.match(mc.first_str_arg)
            ):
                entry = _ensure(sym)
                if mc.first_str_arg not in entry.statuses:
                    entry.statuses.append(mc.first_str_arg)
                entry.ev.append(
                    _ev(
                        repo_source_id=repo_source_id,
                        file_path=file_ast.relative_path,
                        line_start=mc.line_start,
                        line_end=mc.line_end,
                        symbol_name=mc.symbol_name,
                        confidence="documented",
                        excerpt=mc.excerpt,
                    )
                )
            elif (
                m_low in {"withheader", "withaddedheader"}
                and mc.first_str_arg
                and mc.first_str_arg.lower() == "content-type"
                and mc.second_str_arg
                and "json" in mc.second_str_arg.lower()
            ):
                entry = _ensure(sym)
                if "application/json" not in entry.content_types:
                    entry.content_types.append("application/json")

        for inst in file_ast.instantiations:
            if "jsonresponse" in inst.class_name.lower():
                sym = inst.symbol_name or file_ast.relative_path
                entry = _ensure(sym)
                if "application/json" not in entry.content_types:
                    entry.content_types.append("application/json")
                if (
                    inst.second_str_arg
                    and _STATUS_CODE_RE.match(inst.second_str_arg)
                    and inst.second_str_arg not in entry.statuses
                ):
                    entry.statuses.append(inst.second_str_arg)
                if any(
                    k.lower() in {"error", "errors", "message", "code", "detail"}
                    for k in inst.array_keys
                ):
                    for k in inst.array_keys:
                        if k not in entry.error_payload_keys:
                            entry.error_payload_keys.append(k)
                entry.ev.append(
                    _ev(
                        repo_source_id=repo_source_id,
                        file_path=file_ast.relative_path,
                        line_start=inst.line_start,
                        line_end=inst.line_end,
                        symbol_name=inst.symbol_name,
                        confidence="documented",
                        excerpt=inst.excerpt,
                    )
                )

        for th in file_ast.throw_statements:
            sym = th.symbol_name or file_ast.relative_path
            entry = _ensure(sym)
            exc_name = th.exception_class or "Exception"
            if exc_name not in entry.exceptions:
                entry.exceptions.append(exc_name)
            entry.ev.append(
                _ev(
                    repo_source_id=repo_source_id,
                    file_path=file_ast.relative_path,
                    line_start=th.line_start,
                    line_end=th.line_end,
                    symbol_name=th.symbol_name,
                    confidence="documented",
                    excerpt=th.excerpt,
                )
            )

        for cb in file_ast.catch_blocks:
            sym = cb.symbol_name or file_ast.relative_path
            entry = _ensure(sym)
            for exc_name in cb.exception_types:
                if exc_name not in entry.exceptions:
                    entry.exceptions.append(exc_name)
            entry.ev.append(
                _ev(
                    repo_source_id=repo_source_id,
                    file_path=file_ast.relative_path,
                    line_start=cb.line_start,
                    line_end=cb.line_end,
                    symbol_name=cb.symbol_name,
                    confidence="documented",
                    excerpt=cb.excerpt,
                )
            )

        for sym, entry in by_sym.items():
            if not entry.ev:
                continue
            responses_errors.append(
                ResponseErrorCapability(
                    handler_symbol=sym,
                    status_codes=list(entry.statuses),
                    content_types=list(entry.content_types),
                    exception_classes=list(entry.exceptions),
                    error_payload_keys=list(entry.error_payload_keys[:16]),
                    implementation_status="explicitly_implemented",
                    confidence="documented",
                    evidence=entry.ev[:6],
                )
            )

    def _collect_config_references(
        self,
        *,
        file_ast: PhpParsedFileAst,
        repo_source_id: str,
        config_refs: list[ConfigReferenceCapability],
    ) -> None:
        seen: set[tuple[str, str, str]] = set()

        config_file = re.search(r"(?:^|/)config/([A-Za-z0-9_-]+)\.php$", file_ast.relative_path)
        for fc in file_ast.function_calls:
            fn_low = fc.function_name.lower()
            if (
                fn_low == "env"
                and config_file
                and fc.returned_config_path
                and fc.first_str_arg
                and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", fc.first_str_arg)
                and not is_sensitive_identifier(fc.first_str_arg)
                and fc.second_str_arg
                and re.fullmatch(
                    r"https?://[A-Za-z0-9.-]+(?::[0-9]+)?(?:/[A-Za-z0-9/_~.-]*)?",
                    fc.second_str_arg,
                )
                and _normalize_url_or_text(fc.second_str_arg) == fc.second_str_arg
            ):
                config_key = f"{config_file[1]}.{fc.returned_config_path}"
                config_refs.append(
                    ConfigReferenceCapability(
                        config_key=config_key,
                        source_file=file_ast.relative_path,
                        access_pattern="env()",
                        declared_url_default=fc.second_str_arg,
                        environment_override=fc.first_str_arg,
                        implementation_status="explicitly_implemented",
                        confidence="documented",
                        evidence=[
                            _ev(
                                repo_source_id=repo_source_id,
                                file_path=file_ast.relative_path,
                                line_start=fc.line_start,
                                line_end=fc.line_end,
                                symbol_name=config_key,
                                confidence="documented",
                                excerpt=f"{config_key} default: {fc.second_str_arg}",
                            )
                        ],
                    )
                )
            patterns: dict[str, Literal["getenv", "define", "config()", "env()"]] = {
                "getenv": "getenv",
                "define": "define",
                "config": "config()",
                "env": "env()",
            }
            if fn_low not in patterns or not fc.first_str_arg:
                continue
            key_name = fc.first_str_arg
            pattern = patterns[fn_low]
            dedup_key = (key_name, file_ast.relative_path, pattern)
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            excerpt = fc.excerpt
            if is_sensitive_identifier(key_name):
                excerpt = f"{pattern}('{key_name}' -> [VALUE_OMITTED])"
            config_refs.append(
                ConfigReferenceCapability(
                    config_key=key_name,
                    source_file=file_ast.relative_path,
                    access_pattern=pattern,
                    implementation_status="explicitly_implemented",
                    confidence="documented",
                    evidence=[
                        _ev(
                            repo_source_id=repo_source_id,
                            file_path=file_ast.relative_path,
                            line_start=fc.line_start,
                            line_end=fc.line_end,
                            symbol_name=fc.symbol_name,
                            confidence="documented",
                            excerpt=excerpt,
                        )
                    ],
                )
            )

        for sg in file_ast.superglobal_accesses:
            if sg.superglobal not in {"$_ENV", "$_SERVER"} or not sg.key:
                continue
            key_up = sg.key.upper()
            # Filter ALL HTTP_* headers and CGI request metadata out of config references
            if sg.superglobal == "$_SERVER" and (
                key_up.startswith("HTTP_") or key_up in _CGI_SERVER_KEYS
            ):
                continue
            sg_dedup_key = (sg.key, file_ast.relative_path, sg.superglobal)
            if sg_dedup_key in seen:
                continue
            seen.add(sg_dedup_key)
            sg_pattern: Literal["$_ENV", "$_SERVER"] = (
                "$_ENV" if sg.superglobal == "$_ENV" else "$_SERVER"
            )
            config_refs.append(
                ConfigReferenceCapability(
                    config_key=sg.key,
                    source_file=file_ast.relative_path,
                    access_pattern=sg_pattern,
                    implementation_status="explicitly_implemented",
                    confidence="documented",
                    evidence=[
                        _ev(
                            repo_source_id=repo_source_id,
                            file_path=file_ast.relative_path,
                            line_start=sg.line_start,
                            line_end=sg.line_end,
                            symbol_name=sg.symbol_name,
                            confidence="documented",
                            excerpt=sg.excerpt,
                        )
                    ],
                )
            )

    def _propagate_inheritance_and_enrich_routes(
        self,
        *,
        ast_result: PhpAstScannerResult,
        resolver: SymbolResolver,
        routes: list[CodeRouteCapability],
        auth_items: list[AuthMiddlewareCapability],
        validation_items: list[ValidationCapability],
        responses_errors: list[ResponseErrorCapability],
        relationships: list[ComponentRelationship],
    ) -> None:
        resp_by_sym: dict[str, list[str]] = defaultdict(list)
        resp_by_cls: dict[str, list[str]] = defaultdict(list)
        for resp in responses_errors:
            if resp.handler_symbol:
                r_cls = resp.handler_symbol.split("::", 1)[0].lstrip("\\")
                for code in resp.status_codes:
                    if code not in resp_by_sym[resp.handler_symbol]:
                        resp_by_sym[resp.handler_symbol].append(code)
                    if code not in resp_by_cls[r_cls]:
                        resp_by_cls[r_cls].append(code)

        val_by_sym: dict[str, list[str]] = defaultdict(list)
        for val in validation_items:
            if val.target_symbol:
                for field_name in val.rules_by_field:
                    if field_name not in val_by_sym[val.target_symbol]:
                        val_by_sym[val.target_symbol].append(field_name)

        auth_by_sym: dict[str, list[str]] = defaultdict(list)
        for auth in auth_items:
            if auth.enforcement_scope:
                label = auth.header_or_mechanism or auth.name
                if label not in auth_by_sym[auth.enforcement_scope]:
                    auth_by_sym[auth.enforcement_scope].append(label)

        mw_by_sym: dict[str, list[str]] = defaultdict(list)
        injects_by_cls: dict[str, list[str]] = defaultdict(list)
        for rel in relationships:
            if rel.relation == "protected_by":
                mw_by_sym[rel.source_symbol].append(rel.target_symbol)
            elif rel.relation == "injects":
                injects_by_cls[rel.source_symbol.lstrip("\\")].append(
                    rel.target_symbol.lstrip("\\")
                )

        # Build bounded call graph & declared-method lookup to scope ancestor/trait auth.
        defined_methods: set[str] = set()
        self_calls_by_sym: dict[str, set[str]] = defaultdict(set)
        parent_ctor_callers: set[str] = set()
        direct_target_calls_by_sym: dict[str, set[str]] = defaultdict(set)

        for file_ast in ast_result.files:
            for decl in file_ast.declarations:
                decl_cls = decl.fqn.lstrip("\\")
                for m in decl.methods:
                    defined_methods.add(f"{decl_cls}::{m.name}")

            for mc in file_ast.method_calls:
                caller = mc.symbol_name
                if not caller:
                    continue
                obj_clean = mc.object_expr.strip()
                if obj_clean == "$this":
                    self_calls_by_sym[caller].add(mc.method_name)
                else:
                    caller_cls = caller.split("::", 1)[0].lstrip("\\")
                    for dep_cls in injects_by_cls.get(caller_cls, []):
                        direct_target_calls_by_sym[caller].add(f"{dep_cls}::{mc.method_name}")

            for sc in file_ast.static_calls:
                caller = sc.symbol_name
                if not caller:
                    continue
                cls_low = sc.class_name.lstrip("\\").lower()
                if cls_low in {"self", "static", "parent"}:
                    self_calls_by_sym[caller].add(sc.method_name)
                    if cls_low == "parent" and sc.method_name == "__construct":
                        parent_ctor_callers.add(caller.split("::", 1)[0].lstrip("\\"))
                else:
                    direct_target_calls_by_sym[caller].add(
                        f"{sc.class_name.lstrip('\\')}::{sc.method_name}"
                    )

            for fc in file_ast.function_calls:
                caller = fc.symbol_name
                if caller:
                    direct_target_calls_by_sym[caller].add(f"{fc.function_name}()")

        def _reachable_auth_scopes(sym: str, cls_fqn: str, ancestors: list[str]) -> list[str]:
            hierarchy = [cls_fqn, *ancestors]
            seeds: list[str] = [sym]
            if cls_fqn and cls_fqn != sym:
                ctor = f"{cls_fqn}::__construct"
                if ctor in defined_methods:
                    seeds.append(ctor)
                    if cls_fqn in parent_ctor_callers:
                        seeds.extend(f"{anc}::__construct" for anc in ancestors)
                else:
                    seeds.extend(f"{anc}::__construct" for anc in ancestors)

            visited: set[str] = set()
            ordered: list[str] = []
            frontier = [(s, 0) for s in seeds]
            while frontier:
                cur, depth = frontier.pop(0)
                if cur in visited:
                    continue
                visited.add(cur)
                ordered.append(cur)
                if depth >= 4:
                    continue
                for m_name in sorted(self_calls_by_sym.get(cur, ())):
                    for owner in hierarchy:
                        cand = f"{owner}::{m_name}"
                        if cand not in visited:
                            frontier.append((cand, depth + 1))
                for target in sorted(direct_target_calls_by_sym.get(cur, ())):
                    if target not in visited:
                        frontier.append((target, depth + 1))
            return ordered

        for route in routes:
            sym = route.handler_symbol
            if not sym:
                continue
            cls_fqn = sym.split("::", 1)[0].lstrip("\\")
            ancestors = resolver.get_ancestors_and_traits(cls_fqn)
            candidate_scopes = [sym, cls_fqn, *ancestors]
            if "::" in sym:
                method_name = sym.split("::", 1)[1]
                for anc in ancestors:
                    candidate_scopes.append(f"{anc}::{method_name}")

            for scope in candidate_scopes:
                for code in resp_by_sym.get(scope, []):
                    if code not in route.response_statuses:
                        route.response_statuses.append(code)
                for param in val_by_sym.get(scope, []):
                    if param not in route.request_params:
                        route.request_params.append(param)
                for mw in mw_by_sym.get(scope, []):
                    if mw not in route.middleware:
                        route.middleware.append(mw)
                        if _AUTH_MIDDLEWARE_RE.search(mw) and mw not in route.auth_guards:
                            route.auth_guards.append(mw)

            # Scope auth guards strictly to reachable handler/constructor/helper call paths
            for auth_scope in _reachable_auth_scopes(sym, cls_fqn, ancestors):
                for guard in auth_by_sym.get(auth_scope, []):
                    if guard not in route.auth_guards:
                        route.auth_guards.append(guard)

            for anc in ancestors:
                for code in resp_by_cls.get(anc, []):
                    if code not in route.response_statuses:
                        route.response_statuses.append(code)


def routes_in_file(file_ast: PhpParsedFileAst) -> bool:
    """Return True if the file itself declares router calls, HTTP route branches, or Route attrs."""
    if file_ast.route_branches:
        return True
    if any(
        mc.method_name.lower() in _ROUTE_METHODS
        and (mc.is_group_router_var or _ROUTER_OBJ_RE.search(mc.object_expr))
        and not _ROUTER_FALSE_POSITIVE_RE.search(mc.object_expr)
        for mc in file_ast.method_calls
    ):
        return True
    for decl in file_ast.declarations:
        for m in decl.methods:
            if any(
                a.name.rsplit("\\", 1)[-1].lower()
                in {"route", "get", "post", "put", "patch", "delete"}
                for a in m.attributes
            ):
                return True
    return False
