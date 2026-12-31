"""Laravel framework static adapter producing language-neutral CapabilityMap capabilities."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Literal

from app.schemas.capability_map import (
    AstMethodCall,
    AstStaticCall,
    AuthMiddlewareCapability,
    CodeRouteCapability,
    ComponentRelationship,
    ConfigReferenceCapability,
    ControllerCapability,
    DynamicConstructRecord,
    ExternalHttpCallCapability,
    FactConfidence,
    PersistenceCapability,
    PhpAstScannerResult,
    PhpParsedFileAst,
    ResponseErrorCapability,
    ServiceCapability,
    ValidationCapability,
)
from app.services.analysis.adapters.generic_php import (
    _AUTH_MIDDLEWARE_RE,
    _STATUS_CODE_RE,
    GenericPhpAdapter,
    _ev,
    _join_route_prefix,
    _normalize_url_or_text,
)
from app.services.analysis.composer_inspector import ComposerInspectionResult
from app.services.analysis.config_inspector import StaticConfigInspectionResult
from app.services.analysis.redaction import is_sensitive_identifier, redact_php_evidence
from app.services.analysis.symbol_table import SymbolResolver

_LARAVEL_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "send"})
_ELOQUENT_REL_METHODS = frozenset(
    {"hasmany", "hasone", "belongsto", "belongstomany", "morphmany", "morphone", "morphto"}
)
_ELOQUENT_READ_OPS = frozenset(
    {"find", "findorfail", "first", "firstorfail", "where", "all", "get"}
)
_ELOQUENT_WRITE_OPS = frozenset(
    {"create", "insert", "save", "update", "upsert", "delete", "destroy"}
)
_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _singular_param_name(resource_path: str) -> str:
    leaf = resource_path.strip("/").rsplit("/", 1)[-1]
    clean = re.sub(r"[^A-Za-z0-9_]", "", leaf)
    if clean.endswith("ies") and len(clean) > 3:
        return clean[:-3] + "y"
    if clean.endswith("s") and len(clean) > 2:
        return clean[:-1]
    return clean or "id"


def _parse_rule_value(raw_val: str) -> list[str]:
    cleaned = raw_val.strip()
    if cleaned.startswith("array(") and cleaned.endswith(")"):
        parts = [p.strip() for p in cleaned[6:-1].split(",") if p.strip()]
        return parts[:12]
    if "|" in cleaned:
        return [p.strip() for p in cleaned.split("|") if p.strip()][:12]
    return [cleaned] if cleaned else []


def _classify_laravel_middleware(
    mw_name: str,
) -> tuple[
    Literal["bearer", "api_key", "basic", "session", "oauth2", "hmac", "custom"],
    str | None,
]:
    low = mw_name.lower()
    if any(k in low for k in ("sanctum", "passport", "jwt", "auth:api", "bearer")):
        return "bearer", f"Authorization ({mw_name})"
    if "basic" in low:
        return "basic", "Authorization: Basic"
    if "signed" in low:
        return "hmac", f"Signed URL ({mw_name})"
    if "api_key" in low or "apikey" in low:
        return "api_key", mw_name
    if low == "auth" or low.startswith("auth:web") or "session" in low:
        return "session", f"Session ({mw_name})"
    return "custom", mw_name


class LaravelAdapter(GenericPhpAdapter):
    """Framework-aware static CapabilityMap extractor for Laravel/Lumen PHP repositories."""

    name = "laravel"

    def _primary_framework_name(
        self,
    ) -> Literal["generic_php", "laravel", "symfony", "slim", "laminas", "unknown"]:
        return "laravel"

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
        existing_keys: set[tuple[str, str, str | None]] = {
            (r.method, r.path, r.handler_symbol) for r in routes
        }

        for file_ast in ast_result.files:
            # 1. Enrich Route facade calls with Route::controller(Foo::class)
            #    and upgrade controller shorthand 'UserController@index'.
            ctrl_by_line: dict[tuple[str, int], str] = {}
            for sc in file_ast.static_calls:
                if sc.route_controller and sc.first_str_arg:
                    ctrl_by_line[(sc.method_name.upper(), sc.line_start)] = sc.route_controller
            for mc in file_ast.method_calls:
                if mc.route_controller and mc.first_str_arg:
                    ctrl_by_line[(mc.method_name.upper(), mc.line_start)] = mc.route_controller

            for r in routes:
                if (not r.handler_symbol or "::" not in r.handler_symbol) and r.evidence:
                    ev0 = r.evidence[0]
                    if ev0.file_path == file_ast.relative_path:
                        group_ctrl = ctrl_by_line.get((r.method.upper(), ev0.line_start))
                        # Match bare method literal on `Route::get('/{id}', 'show')`
                        all_calls: list[AstMethodCall | AstStaticCall] = [
                            *file_ast.static_calls,
                            *file_ast.method_calls,
                        ]
                        call_node = next(
                            (
                                c
                                for c in all_calls
                                if c.line_start == ev0.line_start and c.second_str_arg
                            ),
                            None,
                        )
                        if (
                            group_ctrl
                            and call_node
                            and call_node.second_str_arg
                            and _SAFE_IDENT_RE.match(call_node.second_str_arg)
                        ):
                            ctrl_fqn, ctrl_conf = resolver.resolve_class_ref(group_ctrl, file_ast)
                            r.handler_symbol = f"{ctrl_fqn}::{call_node.second_str_arg}"
                            r.implementation_status = "explicitly_implemented"
                            r.confidence = ctrl_conf
                            route_handler_classes.add(ctrl_fqn.lstrip("\\"))
                            relationships.append(
                                ComponentRelationship(
                                    source_symbol=f"{r.method} {r.path}",
                                    relation="routes_to",
                                    target_symbol=r.handler_symbol,
                                    confidence=ctrl_conf,
                                    evidence=r.evidence,
                                )
                            )

                # Prefer App\Http\Controllers\ShortController when unimported short name matched
                if r.handler_symbol and "\\" not in r.handler_symbol and "::" in r.handler_symbol:
                    short_cls, _, action_m = r.handler_symbol.partition("::")
                    cand_fqn = f"App\\Http\\Controllers\\{short_cls}"
                    if cand_fqn in resolver.classes_by_fqn:
                        r.handler_symbol = f"{cand_fqn}::{action_m}"
                        route_handler_classes.add(cand_fqn)

            # 2. Expand `Route::apiResource`, `Route::resource`, and `Route::match(...)`
            for sc in file_ast.static_calls:
                cls_low = sc.class_name.lstrip("\\").lower()
                if "route" not in cls_low:
                    continue
                m_low = sc.method_name.lower()
                if m_low in {"apiresource", "resource"} and sc.first_str_arg:
                    res_base = "/" + sc.first_str_arg.lstrip("/")
                    full_base = _join_route_prefix(sc.route_prefix, res_base)
                    param = _singular_param_name(res_base)
                    ctrl_raw = sc.route_controller or sc.second_str_arg
                    res_ctrl_fqn: str | None
                    res_ctrl_conf: FactConfidence
                    if ctrl_raw and not ctrl_raw.startswith("array("):
                        res_ctrl_fqn, res_ctrl_conf = resolver.resolve_class_ref(ctrl_raw, file_ast)
                    else:
                        res_ctrl_fqn, res_ctrl_conf = None, "inferred"
                    if res_ctrl_fqn:
                        route_handler_classes.add(res_ctrl_fqn.lstrip("\\"))

                    specs: list[tuple[str, str, str]] = [
                        ("GET", full_base, "index"),
                        ("POST", full_base, "store"),
                        ("GET", f"{full_base}/{{{param}}}", "show"),
                        ("PUT", f"{full_base}/{{{param}}}", "update"),
                        ("PATCH", f"{full_base}/{{{param}}}", "update"),
                        ("DELETE", f"{full_base}/{{{param}}}", "destroy"),
                    ]
                    if m_low == "resource":
                        specs.extend(
                            [
                                ("GET", f"{full_base}/create", "create"),
                                ("GET", f"{full_base}/{{{param}}}/edit", "edit"),
                            ]
                        )

                    only_actions, except_actions = _extract_resource_action_filters(sc, file_ast)
                    if only_actions:
                        specs = [s for s in specs if s[2] in only_actions]
                    if except_actions:
                        specs = [s for s in specs if s[2] not in except_actions]

                    clean_mws = [
                        m
                        for mw in sc.route_middleware
                        if (m := (redact_php_evidence(mw, max_length=120) or "").strip())
                    ]
                    auth_mws = [m for m in clean_mws if _AUTH_MIDDLEWARE_RE.search(m)]
                    for http_m, r_path, action in specs:
                        h_sym = f"{res_ctrl_fqn}::{action}" if res_ctrl_fqn else None
                        key = (http_m, r_path, h_sym)
                        if key in existing_keys:
                            continue
                        existing_keys.add(key)
                        ev = _ev(
                            repo_source_id=repo_source_id,
                            file_path=file_ast.relative_path,
                            line_start=sc.line_start,
                            line_end=sc.line_end,
                            symbol_name=h_sym,
                            confidence=res_ctrl_conf if res_ctrl_fqn else "inferred",
                            excerpt=sc.excerpt,
                            extraction_method="framework_adapter_laravel",
                        )
                        routes.append(
                            CodeRouteCapability(
                                method=http_m,
                                path=r_path,
                                is_dynamic_path="{" in r_path,
                                handler_symbol=h_sym,
                                middleware=list(clean_mws),
                                auth_guards=list(auth_mws),
                                implementation_status="explicitly_implemented"
                                if res_ctrl_fqn
                                else "partially_implemented",
                                confidence=res_ctrl_conf if res_ctrl_fqn else "inferred",
                                evidence=[ev],
                            )
                        )
                        if h_sym:
                            relationships.append(
                                ComponentRelationship(
                                    source_symbol=f"{http_m} {r_path}",
                                    relation="routes_to",
                                    target_symbol=h_sym,
                                    confidence=res_ctrl_conf,
                                    evidence=[ev],
                                )
                            )

                elif (
                    m_low == "match" and sc.first_str_arg and sc.first_str_arg.startswith("array(")
                ):
                    inner = sc.first_str_arg[6:-1]
                    methods = [p.strip().upper() for p in inner.split(",") if p.strip()] or ["ANY"]
                    raw_path = sc.literal_route_path or sc.second_str_arg
                    if not raw_path:
                        continue
                    joined = (
                        _join_route_prefix(sc.route_prefix, raw_path)
                        if raw_path.startswith("/")
                        else raw_path
                    )
                    handler_raw = sc.all_str_args[2] if len(sc.all_str_args) >= 3 else None
                    h_sym, h_cls, h_conf = resolver.resolve_handler_hint(handler_raw, file_ast)
                    if h_cls:
                        route_handler_classes.add(h_cls.lstrip("\\"))
                    clean_mws = [
                        m
                        for mw in sc.route_middleware
                        if (m := (redact_php_evidence(mw, max_length=120) or "").strip())
                    ]
                    auth_mws = [m for m in clean_mws if _AUTH_MIDDLEWARE_RE.search(m)]
                    is_dyn = (
                        (sc.has_dynamic_arg and sc.literal_route_path is None)
                        or not joined.startswith("/")
                        or "{dyn}" in joined
                    )
                    for http_m in methods:
                        key = (http_m, joined, h_sym)
                        if key in existing_keys:
                            continue
                        existing_keys.add(key)
                        ev = _ev(
                            repo_source_id=repo_source_id,
                            file_path=file_ast.relative_path,
                            line_start=sc.line_start,
                            line_end=sc.line_end,
                            symbol_name=h_sym,
                            confidence="inferred" if is_dyn else "documented",
                            excerpt=sc.excerpt,
                            extraction_method="framework_adapter_laravel",
                        )
                        routes.append(
                            CodeRouteCapability(
                                method=http_m,
                                path=joined,
                                is_dynamic_path=is_dyn,
                                handler_symbol=h_sym,
                                middleware=list(clean_mws),
                                auth_guards=list(auth_mws),
                                implementation_status="inferred"
                                if is_dyn
                                else "explicitly_implemented",
                                confidence="inferred" if is_dyn else h_conf,
                                evidence=[ev],
                            )
                        )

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
        form_request_fields: dict[str, list[str]] = {}
        self._extract_form_requests(
            ast_result=ast_result,
            resolver=resolver,
            repo_source_id=repo_source_id,
            validation_items=validation_items,
            auth_items=auth_items,
            form_request_fields=form_request_fields,
        )
        self._link_inline_validation_and_form_requests(
            ast_result=ast_result,
            resolver=resolver,
            repo_source_id=repo_source_id,
            form_request_fields=form_request_fields,
            validation_items=validation_items,
            relationships=relationships,
        )
        self._extract_eloquent_models_and_queries(
            ast_result=ast_result,
            resolver=resolver,
            repo_source_id=repo_source_id,
            persistence=persistence,
            relationships=relationships,
        )
        self._extract_laravel_auth_and_providers(
            ast_result=ast_result,
            resolver=resolver,
            repo_source_id=repo_source_id,
            auth_items=auth_items,
            services=services,
            relationships=relationships,
        )
        self._extract_laravel_http_responses_and_config(
            ast_result=ast_result,
            repo_source_id=repo_source_id,
            http_clients=http_clients,
            responses_errors=responses_errors,
            config_refs=config_refs,
            dynamic_constructs=dynamic_constructs,
        )

    def _extract_form_requests(
        self,
        *,
        ast_result: PhpAstScannerResult,
        resolver: SymbolResolver,
        repo_source_id: str,
        validation_items: list[ValidationCapability],
        auth_items: list[AuthMiddlewareCapability],
        form_request_fields: dict[str, list[str]],
    ) -> None:
        for file_ast in ast_result.files:
            has_form_req_import = any(
                "formrequest" in imp.fqn.lower() for imp in file_ast.use_imports
            )
            ret_by_sym: dict[str, list[dict[str, str]]] = defaultdict(list)
            for ret in file_ast.return_statements:
                if ret.symbol_name and ret.array_kv:
                    ret_by_sym[ret.symbol_name].append(ret.array_kv)

            for decl in file_ast.declarations:
                ext_low = (decl.extends or "").lower()
                if not (
                    ext_low.endswith("formrequest")
                    or (has_form_req_import and ext_low)
                    or any(
                        "formrequest" in a.lower()
                        for a in resolver.get_ancestors_and_traits(decl.fqn)
                    )
                ):
                    continue

                rules_sym = f"{decl.fqn}::rules"
                kv_list = ret_by_sym.get(rules_sym, [])
                if not kv_list:
                    continue
                rules_by_field: dict[str, list[str]] = {}
                for kv in kv_list:
                    for field_name, raw_rules in kv.items():
                        rules_by_field[field_name] = _parse_rule_value(raw_rules)

                if rules_by_field:
                    rules_m = next((m for m in decl.methods if m.name == "rules"), None)
                    ev = _ev(
                        repo_source_id=repo_source_id,
                        file_path=file_ast.relative_path,
                        line_start=rules_m.line_start if rules_m else decl.line_start,
                        line_end=rules_m.line_end if rules_m else decl.line_end,
                        symbol_name=rules_sym,
                        confidence="documented",
                        excerpt=f"{decl.name}::rules({', '.join(list(rules_by_field)[:6])})",
                        extraction_method="framework_adapter_laravel",
                    )
                    validation_items.append(
                        ValidationCapability(
                            target_symbol=decl.fqn,
                            rules_by_field=rules_by_field,
                            implementation_status="explicitly_implemented",
                            confidence="documented",
                            evidence=[ev],
                        )
                    )
                    form_request_fields[decl.fqn.lstrip("\\")] = list(rules_by_field.keys())

                auth_m = next((m for m in decl.methods if m.name == "authorize"), None)
                if auth_m and auth_m.has_non_trivial_body:
                    auth_sym = f"{decl.fqn}::authorize"
                    has_guard_call = any(
                        mc.symbol_name == auth_sym
                        and mc.method_name.lower() in {"can", "tokencan", "user", "check"}
                        for mc in file_ast.method_calls
                    )
                    if has_guard_call:
                        auth_items.append(
                            AuthMiddlewareCapability(
                                kind="custom",
                                name=f"FormRequest Authorize ({decl.name})",
                                header_or_mechanism=f"{decl.name}::authorize",
                                enforcement_scope=decl.fqn,
                                implementation_status="explicitly_implemented",
                                confidence="documented",
                                evidence=[
                                    _ev(
                                        repo_source_id=repo_source_id,
                                        file_path=file_ast.relative_path,
                                        line_start=auth_m.line_start,
                                        line_end=auth_m.line_end,
                                        symbol_name=auth_sym,
                                        confidence="documented",
                                        excerpt=f"class {decl.name}::authorize()",
                                        extraction_method="framework_adapter_laravel",
                                    )
                                ],
                            )
                        )

    def _link_inline_validation_and_form_requests(
        self,
        *,
        ast_result: PhpAstScannerResult,
        resolver: SymbolResolver,
        repo_source_id: str,
        form_request_fields: dict[str, list[str]],
        validation_items: list[ValidationCapability],
        relationships: list[ComponentRelationship],
    ) -> None:
        for file_ast in ast_result.files:
            # 1. Link FormRequest parameter hints on controller actions
            for decl in file_ast.declarations:
                for m in decl.methods:
                    action_sym = f"{decl.fqn}::{m.name}"
                    for p in m.params:
                        if not p.type_hint:
                            continue
                        p_fqn, _ = resolver.resolve_class_ref(p.type_hint, file_ast)
                        fields = form_request_fields.get(p_fqn.lstrip("\\"))
                        if not fields:
                            continue
                        short_p = p_fqn.rsplit("\\", 1)[-1]
                        ev = _ev(
                            repo_source_id=repo_source_id,
                            file_path=file_ast.relative_path,
                            line_start=m.line_start,
                            line_end=m.line_end,
                            symbol_name=action_sym,
                            confidence="documented",
                            excerpt=f"public function {m.name}({short_p} ${p.name})",
                            extraction_method="framework_adapter_laravel",
                        )
                        validation_items.append(
                            ValidationCapability(
                                target_symbol=action_sym,
                                rules_by_field={f: ["form_request"] for f in fields[:16]},
                                implementation_status="explicitly_implemented",
                                confidence="documented",
                                evidence=[ev],
                            )
                        )
                        relationships.append(
                            ComponentRelationship(
                                source_symbol=action_sym,
                                relation="calls",
                                target_symbol=p_fqn,
                                confidence="documented",
                                evidence=[ev],
                            )
                        )

            # 2. Inline `$request->validate([...])` & `Validator::make($data, [...])`
            for mc in file_ast.method_calls:
                if mc.method_name.lower() in {"validate", "validatewithbag"} and mc.array_kv:
                    rules_map = {
                        k: _parse_rule_value(v) for k, v in mc.array_kv.items() if k.strip()
                    }
                    if rules_map:
                        validation_items.append(
                            ValidationCapability(
                                target_symbol=mc.symbol_name or file_ast.relative_path,
                                rules_by_field=rules_map,
                                implementation_status="explicitly_implemented",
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
                                        extraction_method="framework_adapter_laravel",
                                    )
                                ],
                            )
                        )

            for sc in file_ast.static_calls:
                if (
                    sc.method_name.lower() == "make"
                    and "validator" in sc.class_name.lower()
                    and sc.array_kv
                ):
                    rules_map = {
                        k: _parse_rule_value(v) for k, v in sc.array_kv.items() if k.strip()
                    }
                    if rules_map:
                        validation_items.append(
                            ValidationCapability(
                                target_symbol=sc.symbol_name or file_ast.relative_path,
                                rules_by_field=rules_map,
                                implementation_status="explicitly_implemented",
                                confidence="documented",
                                evidence=[
                                    _ev(
                                        repo_source_id=repo_source_id,
                                        file_path=file_ast.relative_path,
                                        line_start=sc.line_start,
                                        line_end=sc.line_end,
                                        symbol_name=sc.symbol_name,
                                        confidence="documented",
                                        excerpt=sc.excerpt,
                                        extraction_method="framework_adapter_laravel",
                                    )
                                ],
                            )
                        )

    def _extract_eloquent_models_and_queries(
        self,
        *,
        ast_result: PhpAstScannerResult,
        resolver: SymbolResolver,
        repo_source_id: str,
        persistence: list[PersistenceCapability],
        relationships: list[ComponentRelationship],
    ) -> None:
        model_entries_by_fqn: dict[str, PersistenceCapability] = {}
        eloquent_ops_by_model: dict[str, set[str]] = defaultdict(set)

        # First collect static calls (`Order::create(...)`, `DB::table('orders')->...`)
        for file_ast in ast_result.files:
            for sc in file_ast.static_calls:
                cls_fqn = sc.class_name.lstrip("\\")
                m_low = sc.method_name.lower()
                if m_low in _ELOQUENT_READ_OPS:
                    eloquent_ops_by_model[cls_fqn].add("SELECT")
                elif m_low in _ELOQUENT_WRITE_OPS:
                    eloquent_ops_by_model[cls_fqn].add(
                        "DELETE" if m_low in {"delete", "destroy"} else "WRITE"
                    )
                if (
                    m_low == "table"
                    and "db" in cls_fqn.lower().rsplit("\\", 1)[-1]
                    and sc.first_str_arg
                ):
                    ev = _ev(
                        repo_source_id=repo_source_id,
                        file_path=file_ast.relative_path,
                        line_start=sc.line_start,
                        line_end=sc.line_end,
                        symbol_name=sc.symbol_name,
                        confidence="documented",
                        excerpt=sc.excerpt,
                        extraction_method="framework_adapter_laravel",
                    )
                    persistence.append(
                        PersistenceCapability(
                            entity_name=sc.first_str_arg,
                            table_or_collection=sc.first_str_arg,
                            persistence_style="eloquent",
                            operations=["QUERY"],
                            is_dynamic_query=sc.has_dynamic_arg,
                            implementation_status="explicitly_implemented",
                            confidence="documented",
                            evidence=[ev],
                        )
                    )
                    if sc.symbol_name:
                        relationships.append(
                            ComponentRelationship(
                                source_symbol=sc.symbol_name,
                                relation="persists",
                                target_symbol=f"table:{sc.first_str_arg}",
                                confidence="documented",
                                evidence=[ev],
                            )
                        )

        for file_ast in ast_result.files:
            has_eloquent_import = any(
                "illuminate\\database\\eloquent" in imp.fqn.lower()
                or "foundation\\auth\\user" in imp.fqn.lower()
                for imp in file_ast.use_imports
            )
            rel_calls_by_sym: dict[str, list[tuple[str, str | None, int]]] = defaultdict(list)
            for mc in file_ast.method_calls:
                if (
                    mc.symbol_name
                    and mc.object_expr.strip() == "$this"
                    and mc.method_name.lower() in _ELOQUENT_REL_METHODS
                ):
                    rel_calls_by_sym[mc.symbol_name].append(
                        (mc.method_name, mc.first_str_arg, mc.line_start)
                    )

            for decl in file_ast.declarations:
                if decl.kind != "class":
                    continue
                ext_fqn = (decl.extends or "").lstrip("\\")
                ext_low = ext_fqn.lower()
                is_eloquent_model = (
                    "illuminate\\database\\eloquent\\model" in ext_low
                    or "illuminate\\foundation\\auth\\user" in ext_low
                    or (
                        has_eloquent_import
                        and ext_low.rsplit("\\", 1)[-1] in {"model", "authenticatable", "pivot"}
                    )
                )
                if not is_eloquent_model:
                    continue

                table_name: str | None = None
                table_conf: FactConfidence = "inferred"
                columns: list[str] = []
                for prop in decl.properties:
                    if prop.name == "table" and prop.default_str:
                        table_name = prop.default_str
                        table_conf = "documented"
                    elif prop.name in {"fillable", "casts"} and prop.default_list:
                        for item in prop.default_list:
                            col = item.strip("'\"")
                            if col and not is_sensitive_identifier(col) and col not in columns:
                                columns.append(col)

                # Extract relationships (`$this->hasMany(Item::class)`)
                has_rel = False
                for m in decl.methods:
                    sym = f"{decl.fqn}::{m.name}"
                    for rel_kind, target_arg, line_no in rel_calls_by_sym.get(sym, []):
                        has_rel = True
                        if target_arg:
                            target_fqn, target_conf = resolver.resolve_class_ref(
                                target_arg, file_ast
                            )
                            relationships.append(
                                ComponentRelationship(
                                    source_symbol=decl.fqn.lstrip("\\"),
                                    relation="persists",
                                    target_symbol=target_fqn.lstrip("\\"),
                                    confidence=target_conf,
                                    evidence=[
                                        _ev(
                                            repo_source_id=repo_source_id,
                                            file_path=file_ast.relative_path,
                                            line_start=line_no,
                                            line_end=line_no,
                                            symbol_name=sym,
                                            confidence=target_conf,
                                            excerpt=f"$this->{rel_kind}({target_arg})",
                                            extraction_method="framework_adapter_laravel",
                                        )
                                    ],
                                )
                            )

                ops = sorted(eloquent_ops_by_model.get(decl.fqn.lstrip("\\"), {"MODEL"}))
                has_concrete_meta = bool(table_name or columns or has_rel or ops != ["MODEL"])
                ev = _ev(
                    repo_source_id=repo_source_id,
                    file_path=file_ast.relative_path,
                    line_start=decl.line_start,
                    line_end=decl.line_end,
                    symbol_name=decl.fqn,
                    confidence="documented" if has_concrete_meta else "inferred",
                    excerpt=f"class {decl.name} extends {decl.extends}",
                    extraction_method="framework_adapter_laravel",
                )
                cap = PersistenceCapability(
                    entity_name=decl.name,
                    table_or_collection=table_name,
                    persistence_style="eloquent",
                    operations=ops,
                    columns_or_fields=columns[:24],
                    is_dynamic_query=False,
                    implementation_status="explicitly_implemented"
                    if has_concrete_meta
                    else "partially_implemented",
                    confidence=table_conf if has_concrete_meta else "inferred",
                    evidence=[ev],
                )
                model_entries_by_fqn[decl.fqn.lstrip("\\")] = cap
                persistence.append(cap)
                if table_name:
                    relationships.append(
                        ComponentRelationship(
                            source_symbol=decl.fqn.lstrip("\\"),
                            relation="persists",
                            target_symbol=f"table:{table_name}",
                            confidence=table_conf,
                            evidence=[ev],
                        )
                    )

    def _extract_laravel_auth_and_providers(
        self,
        *,
        ast_result: PhpAstScannerResult,
        resolver: SymbolResolver,
        repo_source_id: str,
        auth_items: list[AuthMiddlewareCapability],
        services: list[ServiceCapability],
        relationships: list[ComponentRelationship],
    ) -> None:
        # Refine generic route_middleware items into rich Laravel auth kinds
        for auth in auth_items:
            if auth.enforcement_scope == "route_middleware":
                kind, mech = _classify_laravel_middleware(auth.name)
                if kind != "custom":
                    auth.kind = kind
                    if mech:
                        auth.header_or_mechanism = mech

        for file_ast in ast_result.files:
            # 1. Scoped controller `$this->middleware('auth:sanctum')->only/except(...)`
            #    plus `$this->authorize(...)` and `Gate::authorize/define(...)`
            for mc in file_ast.method_calls:
                m_low = mc.method_name.lower()
                if (
                    m_low == "middleware"
                    and mc.object_expr.strip() == "$this"
                    and mc.symbol_name
                    and "::" in mc.symbol_name
                ):
                    ctrl_cls = mc.symbol_name.split("::", 1)[0].lstrip("\\")
                    decl = resolver.classes_by_fqn.get(ctrl_cls)
                    # Inspect chained `only(...)` / `except(...)` on same line in file calls
                    only_actions: set[str] | None = None
                    except_actions: set[str] = set()
                    for sib in file_ast.method_calls:
                        if sib.line_start == mc.line_start and sib.symbol_name == mc.symbol_name:
                            sib_low = sib.method_name.lower()
                            if sib_low == "only":
                                if sib.first_str_arg and sib.first_str_arg.startswith("array("):
                                    only_actions = {
                                        p.strip()
                                        for p in sib.first_str_arg[6:-1].split(",")
                                        if p.strip()
                                    }
                                elif sib.all_str_args:
                                    only_actions = set(sib.all_str_args)
                            elif sib_low == "except":
                                if sib.first_str_arg and sib.first_str_arg.startswith("array("):
                                    except_actions = {
                                        p.strip()
                                        for p in sib.first_str_arg[6:-1].split(",")
                                        if p.strip()
                                    }
                                elif sib.all_str_args:
                                    except_actions = set(sib.all_str_args)

                    mw_name = mc.first_str_arg or "middleware"
                    kind, mech = _classify_laravel_middleware(mw_name)
                    ev = _ev(
                        repo_source_id=repo_source_id,
                        file_path=file_ast.relative_path,
                        line_start=mc.line_start,
                        line_end=mc.line_end,
                        symbol_name=mc.symbol_name,
                        confidence="documented",
                        excerpt=mc.excerpt,
                        extraction_method="framework_adapter_laravel",
                    )
                    if decl is not None and (only_actions is not None or except_actions):
                        for cm in decl.methods:
                            if cm.name == "__construct" or cm.visibility != "public":
                                continue
                            if only_actions is not None and cm.name not in only_actions:
                                continue
                            if cm.name in except_actions:
                                continue
                            target_sym = f"{decl.fqn}::{cm.name}"
                            auth_items.append(
                                AuthMiddlewareCapability(
                                    kind=kind,
                                    name=f"Controller Middleware ({mw_name})",
                                    header_or_mechanism=mech,
                                    enforcement_scope=target_sym,
                                    implementation_status="explicitly_implemented",
                                    confidence="documented",
                                    evidence=[ev],
                                )
                            )
                    else:
                        auth_items.append(
                            AuthMiddlewareCapability(
                                kind=kind,
                                name=f"Controller Middleware ({mw_name})",
                                header_or_mechanism=mech,
                                enforcement_scope=mc.symbol_name,
                                implementation_status="explicitly_implemented",
                                confidence="documented",
                                evidence=[ev],
                            )
                        )
                elif m_low == "authorize" and mc.object_expr.strip() == "$this" and mc.symbol_name:
                    ability = mc.first_str_arg or "policy"
                    auth_items.append(
                        AuthMiddlewareCapability(
                            kind="custom",
                            name=f"Policy Authorize ({ability})",
                            header_or_mechanism=f"authorize:{ability}",
                            enforcement_scope=mc.symbol_name,
                            implementation_status="explicitly_implemented",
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
                                    extraction_method="framework_adapter_laravel",
                                )
                            ],
                        )
                    )

            for sc in file_ast.static_calls:
                if sc.class_name.lstrip("\\").lower().endswith(
                    "gate"
                ) and sc.method_name.lower() in {"authorize", "define"}:
                    ability = sc.first_str_arg or sc.method_name
                    auth_items.append(
                        AuthMiddlewareCapability(
                            kind="custom",
                            name=f"Laravel Gate ({ability})",
                            header_or_mechanism=f"Gate::{sc.method_name}({ability})",
                            enforcement_scope=sc.symbol_name or file_ast.relative_path,
                            implementation_status="explicitly_implemented",
                            confidence="documented",
                            evidence=[
                                _ev(
                                    repo_source_id=repo_source_id,
                                    file_path=file_ast.relative_path,
                                    line_start=sc.line_start,
                                    line_end=sc.line_end,
                                    symbol_name=sc.symbol_name,
                                    confidence="documented",
                                    excerpt=sc.excerpt,
                                    extraction_method="framework_adapter_laravel",
                                )
                            ],
                        )
                    )

            # 2. ServiceProvider `$this->app->bind(Interface::class, Impl::class)`
            has_provider_import = any(
                "serviceprovider" in imp.fqn.lower() for imp in file_ast.use_imports
            )
            provider_classes = {
                decl.fqn.lstrip("\\")
                for decl in file_ast.declarations
                if (decl.extends or "").lower().endswith("serviceprovider") or has_provider_import
            }
            if provider_classes:
                for mc in file_ast.method_calls:
                    if (
                        mc.method_name.lower() in {"bind", "singleton", "scoped"}
                        and "app" in mc.object_expr.lower()
                        and mc.first_str_arg
                        and mc.second_str_arg
                    ):
                        iface_fqn, i_conf = resolver.resolve_class_ref(mc.first_str_arg, file_ast)
                        impl_fqn, c_conf = resolver.resolve_class_ref(mc.second_str_arg, file_ast)
                        conf: FactConfidence = (
                            "documented"
                            if i_conf == "documented" and c_conf == "documented"
                            else "inferred"
                        )
                        ev = _ev(
                            repo_source_id=repo_source_id,
                            file_path=file_ast.relative_path,
                            line_start=mc.line_start,
                            line_end=mc.line_end,
                            symbol_name=mc.symbol_name,
                            confidence=conf,
                            excerpt=mc.excerpt,
                            extraction_method="framework_adapter_laravel",
                        )
                        relationships.append(
                            ComponentRelationship(
                                source_symbol=iface_fqn.lstrip("\\"),
                                relation="injects",
                                target_symbol=impl_fqn.lstrip("\\"),
                                confidence=conf,
                                evidence=[ev],
                            )
                        )

    def _extract_laravel_http_responses_and_config(
        self,
        *,
        ast_result: PhpAstScannerResult,
        repo_source_id: str,
        http_clients: list[ExternalHttpCallCapability],
        responses_errors: list[ResponseErrorCapability],
        config_refs: list[ConfigReferenceCapability],
        dynamic_constructs: list[DynamicConstructRecord],
    ) -> None:
        # Mark existing generic-extracted Laravel Http:: calls as laravel_http
        existing_http_lines: set[tuple[str, int]] = set()
        for hc in http_clients:
            if hc.evidence:
                existing_http_lines.add((hc.evidence[0].file_path, hc.evidence[0].line_start))
                if "http::" in (hc.evidence[0].excerpt or "").lower():
                    hc.client_library = "laravel_http"

        seen_cfg: set[tuple[str, str, str]] = {
            (c.config_key, c.source_file, c.access_pattern) for c in config_refs
        }

        for file_ast in ast_result.files:
            has_http_facade = any(
                imp.fqn.lstrip("\\").lower() == "illuminate\\support\\facades\\http"
                for imp in file_ast.use_imports
            )
            base_url_by_sym: dict[str, str] = {}
            for sc in file_ast.static_calls:
                if (
                    sc.class_name.lstrip("\\").lower().endswith("http")
                    and sc.method_name.lower() == "baseurl"
                    and sc.first_str_arg
                ):
                    base_url_by_sym[sc.symbol_name or "__top__"] = sc.first_str_arg.rstrip("/")
            for mc in file_ast.method_calls:
                if (
                    ("http::" in mc.object_expr.lower() or "http::" in mc.excerpt.lower())
                    and mc.method_name.lower() == "baseurl"
                    and mc.first_str_arg
                ):
                    base_url_by_sym[mc.symbol_name or "__top__"] = mc.first_str_arg.rstrip("/")

            combined_http_calls: list[AstMethodCall | AstStaticCall] = [
                *file_ast.static_calls,
                *file_ast.method_calls,
            ]
            for call in combined_http_calls:
                if isinstance(call, AstStaticCall):
                    is_http_facade = call.class_name.lstrip("\\").lower().endswith("http") and (
                        has_http_facade or call.class_name == "Http"
                    )
                else:
                    is_chained_expr = call.object_expr.startswith(
                        ("Http::", "{expr:Expr_StaticCall}", "{expr:Expr_MethodCall}")
                    )
                    is_http_facade = is_chained_expr and (
                        "http::" in call.object_expr.lower() or "http::" in call.excerpt.lower()
                    )
                if not is_http_facade:
                    continue
                m_low = call.method_name.lower()
                if m_low not in _LARAVEL_HTTP_METHODS:
                    continue
                if (file_ast.relative_path, call.line_start) in existing_http_lines:
                    continue
                sym_k = call.symbol_name or "__top__"
                raw_target = call.first_str_arg
                if raw_target and raw_target.startswith(("array(", "array[")):
                    raw_target = None
                base = base_url_by_sym.get(sym_k)
                if raw_target and raw_target.startswith("/") and base:
                    raw_target = f"{base}{raw_target}"
                is_dyn = (
                    not raw_target
                    or "{dyn}" in raw_target
                    or not raw_target.startswith(("http://", "https://"))
                )
                auth_hints: list[str] = []
                low_ex = call.excerpt.lower()
                if "withtoken" in low_ex or "withbasicauth" in low_ex or "authorization" in low_ex:
                    auth_hints.append("Authorization")
                if "x-api-key" in low_ex:
                    auth_hints.append("X-API-Key")
                if "idempotency-key" in low_ex:
                    auth_hints.append("Idempotency-Key")
                ev = _ev(
                    repo_source_id=repo_source_id,
                    file_path=file_ast.relative_path,
                    line_start=call.line_start,
                    line_end=call.line_end,
                    symbol_name=call.symbol_name,
                    confidence="inferred" if is_dyn else "documented",
                    excerpt=call.excerpt,
                    extraction_method="framework_adapter_laravel",
                )
                http_clients.append(
                    ExternalHttpCallCapability(
                        client_library="laravel_http",
                        http_method=None if m_low == "send" else m_low.upper(),
                        target_url_or_expr=_normalize_url_or_text(raw_target) or "<dynamic>",
                        is_dynamic_target=is_dyn,
                        caller_symbol=call.symbol_name or file_ast.relative_path,
                        auth_header_hints=auth_hints,
                        implementation_status="inferred" if is_dyn else "explicitly_implemented",
                        confidence="inferred" if is_dyn else "documented",
                        evidence=[ev],
                    )
                )
                if is_dyn:
                    dynamic_constructs.append(
                        DynamicConstructRecord(
                            file_path=file_ast.relative_path,
                            line=call.line_start,
                            kind="dynamic_http_target",
                            reason=redact_php_evidence(
                                f"Laravel Http::{call.method_name}() target URL is dynamic.",
                                max_length=200,
                            )
                            or "Laravel Http target URL is dynamic.",
                        )
                    )

            # Laravel `response()->json([...], 422)` & `abort(403)` / `abort_if(..., 404)`
            for mc in file_ast.method_calls:
                if mc.method_name.lower() == "json" and "response(" in mc.object_expr.lower():
                    sym = mc.symbol_name or file_ast.relative_path
                    status = (
                        mc.second_str_arg
                        if mc.second_str_arg and _STATUS_CODE_RE.match(mc.second_str_arg)
                        else "200"
                    )
                    err_keys = [
                        k
                        for k in mc.array_keys
                        if k.lower() in {"error", "errors", "message", "code", "detail"}
                    ]
                    responses_errors.append(
                        ResponseErrorCapability(
                            handler_symbol=sym,
                            status_codes=[status],
                            content_types=["application/json"],
                            error_payload_keys=err_keys[:12],
                            implementation_status="explicitly_implemented",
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
                                    extraction_method="framework_adapter_laravel",
                                )
                            ],
                        )
                    )

            for fc in file_ast.function_calls:
                fn_low = fc.function_name.lower()
                if fn_low in {"abort", "abort_if", "abort_unless"}:
                    code_arg = next(
                        (a for a in fc.all_str_args if _STATUS_CODE_RE.match(a)),
                        None,
                    )
                    if code_arg:
                        responses_errors.append(
                            ResponseErrorCapability(
                                handler_symbol=fc.symbol_name or file_ast.relative_path,
                                status_codes=[code_arg],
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
                                        extraction_method="framework_adapter_laravel",
                                    )
                                ],
                            )
                        )
                elif fn_low in {"config", "env"} and fc.first_str_arg:
                    pat: Literal["config()", "env()"] = (
                        "config()" if fn_low == "config" else "env()"
                    )
                    key_name = fc.first_str_arg
                    d_key = (key_name, file_ast.relative_path, pat)
                    if d_key in seen_cfg:
                        continue
                    seen_cfg.add(d_key)
                    excerpt = fc.excerpt
                    if is_sensitive_identifier(key_name):
                        excerpt = f"{fn_low}('{key_name}' -> [VALUE_OMITTED])"
                    config_refs.append(
                        ConfigReferenceCapability(
                            config_key=key_name,
                            source_file=file_ast.relative_path,
                            access_pattern=pat,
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
                                    extraction_method="framework_adapter_laravel",
                                )
                            ],
                        )
                    )


def _parse_resource_action_list(raw: str | None) -> set[str]:
    """Parse Laravel resource `only` / `except` action names from string or `array(...)` summary."""
    if not raw:
        return set()
    cleaned = raw.strip()
    if cleaned.startswith("array(") and cleaned.endswith(")"):
        cleaned = cleaned[6:-1]
    return {part.strip().lower() for part in cleaned.split(",") if part.strip()}


def _extract_resource_action_filters(
    sc: AstStaticCall,
    file_ast: PhpParsedFileAst,
) -> tuple[set[str], set[str]]:
    """Extract `only` / `except` action filters from resource route options or chains."""
    only_actions = _parse_resource_action_list(sc.array_kv.get("only"))
    except_actions = _parse_resource_action_list(sc.array_kv.get("except"))

    for mc in file_ast.method_calls:
        m_low = mc.method_name.lower()
        if m_low not in {"only", "except"}:
            continue
        if (
            mc.line_start <= sc.line_start
            and mc.line_end >= sc.line_end
            and mc.object_expr.startswith("{expr:Expr_")
        ):
            parsed: set[str] = set()
            for arg in mc.all_str_args:
                parsed.update(_parse_resource_action_list(arg))
            if not parsed and mc.first_str_arg:
                parsed.update(_parse_resource_action_list(mc.first_str_arg))
            if m_low == "only":
                only_actions.update(parsed)
            else:
                except_actions.update(parsed)

    return only_actions, except_actions
