"""Symfony framework static adapter producing language-neutral CapabilityMap capabilities."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Literal

from app.schemas.capability_map import (
    AuthMiddlewareCapability,
    CodeRouteCapability,
    ComponentRelationship,
    ConfigReferenceCapability,
    ControllerCapability,
    DynamicConstructRecord,
    ExternalHttpCallCapability,
    PersistenceCapability,
    PhpAstScannerResult,
    ResponseErrorCapability,
    ServiceCapability,
    ValidationCapability,
)
from app.services.analysis.adapters.generic_php import (
    _STATUS_CODE_RE,
    GenericPhpAdapter,
    _ev,
    _normalize_url_or_text,
)
from app.services.analysis.composer_inspector import ComposerInspectionResult
from app.services.analysis.config_inspector import StaticConfigInspectionResult
from app.services.analysis.redaction import is_sensitive_identifier, redact_php_evidence
from app.services.analysis.symbol_table import SymbolResolver

_ORM_ASSOC_ATTRS = frozenset({"manytoone", "onetomany", "manytomany", "onetoone"})
_SYMFONY_HTTP_STATUS_MAP: dict[str, str] = {
    "HTTP_OK": "200",
    "HTTP_CREATED": "201",
    "HTTP_ACCEPTED": "202",
    "HTTP_NO_CONTENT": "204",
    "HTTP_BAD_REQUEST": "400",
    "HTTP_UNAUTHORIZED": "401",
    "HTTP_FORBIDDEN": "403",
    "HTTP_NOT_FOUND": "404",
    "HTTP_CONFLICT": "409",
    "HTTP_UNPROCESSABLE_ENTITY": "422",
    "HTTP_TOO_MANY_REQUESTS": "429",
    "HTTP_INTERNAL_SERVER_ERROR": "500",
    "HTTP_BAD_GATEWAY": "502",
    "HTTP_SERVICE_UNAVAILABLE": "503",
}


def _resolve_symfony_status(raw: str | None) -> str | None:
    if not raw:
        return None
    if _STATUS_CODE_RE.match(raw.strip()):
        return raw.strip()
    const_name = raw.rsplit("::", 1)[-1].upper()
    return _SYMFONY_HTTP_STATUS_MAP.get(const_name)


def _attr_short(attr_name: str) -> str:
    return attr_name.rsplit("\\", 1)[-1].lower()


def _parse_methods_arg(raw_m: str) -> list[str]:
    if raw_m.startswith("array(") and raw_m.endswith(")"):
        return [p.strip().upper() for p in raw_m[6:-1].split(",") if p.strip()] or ["ANY"]
    if raw_m.strip():
        return [raw_m.strip().upper()]
    return ["ANY"]


class SymfonyAdapter(GenericPhpAdapter):
    """Framework-aware static CapabilityMap extractor for Symfony PHP repositories."""

    name = "symfony"

    def _primary_framework_name(
        self,
    ) -> Literal["generic_php", "laravel", "symfony", "slim", "laminas", "unknown"]:
        return "symfony"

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
        # 1. Deduplicate identical (method, path) routes already emitted by config vs attributes
        dedup: dict[tuple[str, str], CodeRouteCapability] = {}
        unique_routes: list[CodeRouteCapability] = []
        for r in routes:
            key = (r.method.upper(), r.path)
            existing = dedup.get(key)
            if existing is None:
                dedup[key] = r
                unique_routes.append(r)
            else:
                if not existing.handler_symbol and r.handler_symbol:
                    existing.handler_symbol = r.handler_symbol
                    existing.implementation_status = r.implementation_status
                    existing.confidence = r.confidence
                for ev in r.evidence:
                    if ev not in existing.evidence and len(existing.evidence) < 6:
                        existing.evidence.append(ev)
        routes[:] = unique_routes

        # 2. Support class-level #[Route(...)] on invokable `__invoke()` Symfony controllers
        for file_ast in ast_result.files:
            for decl in file_ast.declarations:
                if decl.kind != "class":
                    continue
                if not any(m.name == "__invoke" for m in decl.methods):
                    continue
                for attr in decl.attributes:
                    if _attr_short(attr.name) != "route":
                        continue
                    raw_path = attr.named_args.get("path") or (
                        attr.str_args[0] if attr.str_args else None
                    )
                    if not raw_path or not raw_path.startswith("/"):
                        continue
                    methods = _parse_methods_arg(attr.named_args.get("methods", ""))
                    handler_sym = f"{decl.fqn}::__invoke"
                    route_handler_classes.add(decl.fqn.lstrip("\\"))
                    ev = _ev(
                        repo_source_id=repo_source_id,
                        file_path=file_ast.relative_path,
                        line_start=attr.line_start,
                        line_end=attr.line_end,
                        symbol_name=handler_sym,
                        confidence="documented",
                        excerpt=f"#[{attr.name}('{raw_path}')] {handler_sym}",
                        extraction_method="framework_adapter_symfony",
                    )
                    for m_up in methods:
                        if (m_up, raw_path) in dedup:
                            continue
                        new_r = CodeRouteCapability(
                            method=m_up,
                            path=raw_path,
                            is_dynamic_path="{" in raw_path,
                            handler_symbol=handler_sym,
                            implementation_status="explicitly_implemented",
                            confidence="documented",
                            evidence=[ev],
                        )
                        dedup[(m_up, raw_path)] = new_r
                        routes.append(new_r)
                        relationships.append(
                            ComponentRelationship(
                                source_symbol=f"{m_up} {raw_path}",
                                relation="routes_to",
                                target_symbol=handler_sym,
                                confidence="documented",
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
        self._extract_symfony_security(
            ast_result=ast_result,
            repo_source_id=repo_source_id,
            auth_items=auth_items,
            responses_errors=responses_errors,
            relationships=relationships,
        )
        self._extract_symfony_validation_constraints(
            ast_result=ast_result,
            resolver=resolver,
            repo_source_id=repo_source_id,
            validation_items=validation_items,
            relationships=relationships,
        )
        self._extract_doctrine_entities_and_repositories(
            ast_result=ast_result,
            resolver=resolver,
            repo_source_id=repo_source_id,
            persistence=persistence,
            relationships=relationships,
        )
        self._extract_symfony_http_services_and_responses(
            ast_result=ast_result,
            config_result=config_result,
            resolver=resolver,
            repo_source_id=repo_source_id,
            http_clients=http_clients,
            responses_errors=responses_errors,
            relationships=relationships,
        )

    def _extract_symfony_security(
        self,
        *,
        ast_result: PhpAstScannerResult,
        repo_source_id: str,
        auth_items: list[AuthMiddlewareCapability],
        responses_errors: list[ResponseErrorCapability],
        relationships: list[ComponentRelationship],
    ) -> None:
        for file_ast in ast_result.files:
            for decl in file_ast.declarations:
                if decl.kind != "class":
                    continue
                # 1. Class-level #[IsGranted(...)] or #[Security(...)]
                for attr in decl.attributes:
                    short = _attr_short(attr.name)
                    if short in {"isgranted", "security"}:
                        role_arg = (
                            attr.named_args.get("attribute")
                            or attr.named_args.get("expression")
                            or (attr.str_args[0] if attr.str_args else "ROLE_USER")
                        )
                        ev = _ev(
                            repo_source_id=repo_source_id,
                            file_path=file_ast.relative_path,
                            line_start=attr.line_start,
                            line_end=attr.line_end,
                            symbol_name=decl.fqn,
                            confidence="documented",
                            excerpt=f"#[{attr.name}('{role_arg}')]",
                            extraction_method="framework_adapter_symfony",
                        )
                        auth_items.append(
                            AuthMiddlewareCapability(
                                kind="custom",
                                name=f"Symfony Attribute ({role_arg})",
                                header_or_mechanism=role_arg,
                                enforcement_scope=decl.fqn,
                                implementation_status="explicitly_implemented",
                                confidence="documented",
                                evidence=[ev],
                            )
                        )
                        relationships.append(
                            ComponentRelationship(
                                source_symbol=decl.fqn,
                                relation="protected_by",
                                target_symbol=role_arg,
                                confidence="documented",
                                evidence=[ev],
                            )
                        )

                # 2. Method-level #[IsGranted(...)] (strictly scoped to that controller method)
                for m in decl.methods:
                    action_sym = f"{decl.fqn}::{m.name}"
                    for attr in m.attributes:
                        short = _attr_short(attr.name)
                        if short in {"isgranted", "security"}:
                            role_arg = (
                                attr.named_args.get("attribute")
                                or attr.named_args.get("expression")
                                or (attr.str_args[0] if attr.str_args else "ROLE_USER")
                            )
                            ev = _ev(
                                repo_source_id=repo_source_id,
                                file_path=file_ast.relative_path,
                                line_start=attr.line_start,
                                line_end=attr.line_end,
                                symbol_name=action_sym,
                                confidence="documented",
                                excerpt=f"#[{attr.name}('{role_arg}')]",
                                extraction_method="framework_adapter_symfony",
                            )
                            auth_items.append(
                                AuthMiddlewareCapability(
                                    kind="custom",
                                    name=f"Symfony Attribute ({role_arg})",
                                    header_or_mechanism=role_arg,
                                    enforcement_scope=action_sym,
                                    implementation_status="explicitly_implemented",
                                    confidence="documented",
                                    evidence=[ev],
                                )
                            )
                            relationships.append(
                                ComponentRelationship(
                                    source_symbol=action_sym,
                                    relation="protected_by",
                                    target_symbol=role_arg,
                                    confidence="documented",
                                    evidence=[ev],
                                )
                            )

                # 3. Custom Symfony Authenticator (AbstractAuthenticator / AuthenticatorInterface)
                is_auth_cls = any(
                    "abstractauthenticator" in ref.lower()
                    or "authenticatorinterface" in ref.lower()
                    for ref in [*decl.implements, decl.extends or ""]
                )
                if is_auth_cls:
                    has_auth_logic = any(
                        m.name in {"supports", "authenticate"} and m.has_non_trivial_body
                        for m in decl.methods
                    )
                    auth_items.append(
                        AuthMiddlewareCapability(
                            kind="custom",
                            name=f"Symfony Authenticator ({decl.name})",
                            header_or_mechanism=decl.fqn,
                            enforcement_scope=decl.fqn,
                            implementation_status="explicitly_implemented"
                            if has_auth_logic
                            else "partially_implemented",
                            confidence="documented",
                            evidence=[
                                _ev(
                                    repo_source_id=repo_source_id,
                                    file_path=file_ast.relative_path,
                                    line_start=decl.line_start,
                                    line_end=decl.line_end,
                                    symbol_name=decl.fqn,
                                    confidence="documented",
                                    excerpt=f"class {decl.name}",
                                    extraction_method="framework_adapter_symfony",
                                )
                            ],
                        )
                    )

            # 4. $this->denyAccessUnlessGranted(...) and exception helpers
            for mc in file_ast.method_calls:
                m_low = mc.method_name.lower()
                if m_low in {"denyaccessunlessgranted", "isgranted"} and mc.symbol_name:
                    role_val = mc.first_str_arg or "ROLE_USER"
                    auth_items.append(
                        AuthMiddlewareCapability(
                            kind="custom",
                            name=f"Symfony AccessCheck ({role_val})",
                            header_or_mechanism=role_val,
                            enforcement_scope=mc.symbol_name,
                            implementation_status="explicitly_implemented"
                            if m_low == "denyaccessunlessgranted"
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
                                    extraction_method="framework_adapter_symfony",
                                )
                            ],
                        )
                    )
                elif m_low == "createaccessdeniedexception" and mc.symbol_name:
                    responses_errors.append(
                        ResponseErrorCapability(
                            handler_symbol=mc.symbol_name,
                            status_codes=["403"],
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
                                    extraction_method="framework_adapter_symfony",
                                )
                            ],
                        )
                    )
                elif m_low == "createnotfoundexception" and mc.symbol_name:
                    responses_errors.append(
                        ResponseErrorCapability(
                            handler_symbol=mc.symbol_name,
                            status_codes=["404"],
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
                                    extraction_method="framework_adapter_symfony",
                                )
                            ],
                        )
                    )

    def _extract_symfony_validation_constraints(
        self,
        *,
        ast_result: PhpAstScannerResult,
        resolver: SymbolResolver,
        repo_source_id: str,
        validation_items: list[ValidationCapability],
        relationships: list[ComponentRelationship],
    ) -> None:
        dto_fields_by_fqn: dict[str, dict[str, list[str]]] = {}

        # 1. Extract `#[Assert\*]` attributes on properties across DTOs & entities
        for file_ast in ast_result.files:
            has_assert_import = any(
                "validator\\constraints" in imp.fqn.lower() or imp.alias.lower() == "assert"
                for imp in file_ast.use_imports
            )
            for decl in file_ast.declarations:
                rules_by_field: dict[str, list[str]] = defaultdict(list)
                first_line = decl.line_start
                for prop in decl.properties:
                    for attr in prop.attributes:
                        a_low = attr.name.lower()
                        is_assert = (
                            "constraints\\" in a_low
                            or a_low.startswith("assert\\")
                            or (has_assert_import and "\\" not in attr.name)
                        )
                        if not is_assert:
                            continue
                        rule_name = attr.name.rsplit("\\", 1)[-1]
                        if rule_name not in rules_by_field[prop.name]:
                            rules_by_field[prop.name].append(rule_name)
                        first_line = min(first_line, attr.line_start)
                if rules_by_field:
                    fqn_norm = decl.fqn.lstrip("\\")
                    dto_fields_by_fqn[fqn_norm] = dict(rules_by_field)
                    validation_items.append(
                        ValidationCapability(
                            target_symbol=decl.fqn,
                            rules_by_field=dict(rules_by_field),
                            implementation_status="explicitly_implemented",
                            confidence="documented",
                            evidence=[
                                _ev(
                                    repo_source_id=repo_source_id,
                                    file_path=file_ast.relative_path,
                                    line_start=first_line,
                                    line_end=decl.line_end,
                                    symbol_name=decl.fqn,
                                    confidence="documented",
                                    excerpt=(
                                        f"{decl.name} Assert rules: "
                                        f"{', '.join(list(rules_by_field)[:6])}"
                                    ),
                                    extraction_method="framework_adapter_symfony",
                                )
                            ],
                        )
                    )

        # 2. Propagate DTO Assert rules onto controller methods using typed param or $validator
        for file_ast in ast_result.files:
            for decl in file_ast.declarations:
                for m in decl.methods:
                    action_sym = f"{decl.fqn}::{m.name}"
                    has_map_attr = any(
                        "maprequestpayload" in tag.lower() or "mapquerystring" in tag.lower()
                        for tag in [m.return_type or "", *[a.name for a in m.attributes]]
                    )
                    for p in m.params:
                        if not p.type_hint:
                            continue
                        p_fqn, _ = resolver.resolve_class_ref(p.type_hint, file_ast)
                        fields_map = dto_fields_by_fqn.get(p_fqn.lstrip("\\"))
                        if not fields_map:
                            continue
                        ev = _ev(
                            repo_source_id=repo_source_id,
                            file_path=file_ast.relative_path,
                            line_start=m.line_start,
                            line_end=m.line_end,
                            symbol_name=action_sym,
                            confidence="documented",
                            excerpt=f"function {m.name}({p_fqn.rsplit(chr(92), 1)[-1]} ${p.name})",
                            extraction_method="framework_adapter_symfony",
                        )
                        validation_items.append(
                            ValidationCapability(
                                target_symbol=action_sym,
                                rules_by_field=fields_map,
                                implementation_status="explicitly_implemented"
                                if has_map_attr or fields_map
                                else "partially_implemented",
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

    def _extract_doctrine_entities_and_repositories(
        self,
        *,
        ast_result: PhpAstScannerResult,
        resolver: SymbolResolver,
        repo_source_id: str,
        persistence: list[PersistenceCapability],
        relationships: list[ComponentRelationship],
    ) -> None:
        entity_fqns: set[str] = set()
        for file_ast in ast_result.files:
            has_orm_import = any(
                "doctrine\\orm\\mapping" in imp.fqn.lower() for imp in file_ast.use_imports
            )
            for decl in file_ast.declarations:
                if decl.kind != "class":
                    continue
                orm_entity_attr = next(
                    (
                        a
                        for a in decl.attributes
                        if _attr_short(a.name) == "entity"
                        and ("orm" in a.name.lower() or has_orm_import)
                    ),
                    None,
                )
                if orm_entity_attr is None:
                    continue

                entity_fqns.add(decl.fqn.lstrip("\\"))
                table_attr = next(
                    (a for a in decl.attributes if _attr_short(a.name) == "table"),
                    None,
                )
                table_name = (
                    table_attr.named_args.get("name")
                    or (table_attr.str_args[0] if table_attr and table_attr.str_args else None)
                    if table_attr
                    else None
                )
                columns: list[str] = []
                for prop in decl.properties:
                    has_col_attr = any(
                        _attr_short(a.name) in {"column", "id"} for a in prop.attributes
                    )
                    if has_col_attr and not is_sensitive_identifier(prop.name):
                        columns.append(prop.name)
                    for attr in prop.attributes:
                        if _attr_short(attr.name) in _ORM_ASSOC_ATTRS:
                            raw_target = attr.named_args.get("targetEntity") or prop.type_hint
                            if raw_target and raw_target not in {"Collection", "array"}:
                                t_fqn, t_conf = resolver.resolve_class_ref(raw_target, file_ast)
                                relationships.append(
                                    ComponentRelationship(
                                        source_symbol=decl.fqn.lstrip("\\"),
                                        relation="persists",
                                        target_symbol=t_fqn.lstrip("\\"),
                                        confidence=t_conf,
                                        evidence=[
                                            _ev(
                                                repo_source_id=repo_source_id,
                                                file_path=file_ast.relative_path,
                                                line_start=attr.line_start,
                                                line_end=attr.line_end,
                                                symbol_name=decl.fqn,
                                                confidence=t_conf,
                                                excerpt=f"#[{attr.name}] ${prop.name}",
                                                extraction_method="framework_adapter_symfony",
                                            )
                                        ],
                                    )
                                )

                ev = _ev(
                    repo_source_id=repo_source_id,
                    file_path=file_ast.relative_path,
                    line_start=orm_entity_attr.line_start,
                    line_end=decl.line_end,
                    symbol_name=decl.fqn,
                    confidence="documented",
                    excerpt=f"#[ORM\\Entity] class {decl.name}",
                    extraction_method="framework_adapter_symfony",
                )
                persistence.append(
                    PersistenceCapability(
                        entity_name=decl.name,
                        table_or_collection=table_name,
                        persistence_style="doctrine",
                        operations=["ENTITY"],
                        columns_or_fields=columns[:24],
                        is_dynamic_query=False,
                        implementation_status="explicitly_implemented"
                        if columns or table_name
                        else "partially_implemented",
                        confidence="documented",
                        evidence=[ev],
                    )
                )
                if table_name:
                    relationships.append(
                        ComponentRelationship(
                            source_symbol=decl.fqn.lstrip("\\"),
                            relation="persists",
                            target_symbol=f"table:{table_name}",
                            confidence="documented",
                            evidence=[ev],
                        )
                    )

            # Doctrine ServiceEntityRepository / EntityManagerInterface calls
            for decl in file_ast.declarations:
                if "serviceentityrepository" in (decl.extends or "").lower():
                    for sc in file_ast.static_calls:
                        if (
                            sc.symbol_name == f"{decl.fqn}::__construct"
                            and sc.class_name.lower() == "parent"
                            and sc.second_str_arg
                        ):
                            ent_fqn, ent_conf = resolver.resolve_class_ref(
                                sc.second_str_arg, file_ast
                            )
                            relationships.append(
                                ComponentRelationship(
                                    source_symbol=decl.fqn.lstrip("\\"),
                                    relation="persists",
                                    target_symbol=ent_fqn.lstrip("\\"),
                                    confidence=ent_conf,
                                    evidence=[
                                        _ev(
                                            repo_source_id=repo_source_id,
                                            file_path=file_ast.relative_path,
                                            line_start=sc.line_start,
                                            line_end=sc.line_end,
                                            symbol_name=decl.fqn,
                                            confidence=ent_conf,
                                            excerpt=sc.excerpt,
                                            extraction_method="framework_adapter_symfony",
                                        )
                                    ],
                                )
                            )

            for mc in file_ast.method_calls:
                m_low = mc.method_name.lower()
                if m_low in {"persist", "remove", "flush", "getrepository"} and (
                    "em" in mc.object_expr.lower()
                    or "entitymanager" in mc.object_expr.lower()
                    or "doctrine" in mc.object_expr.lower()
                ):
                    target_ent: str | None = None
                    if m_low == "getrepository" and mc.first_str_arg:
                        target_ent, _ = resolver.resolve_class_ref(mc.first_str_arg, file_ast)
                    persistence.append(
                        PersistenceCapability(
                            entity_name=target_ent or (mc.symbol_name or "doctrine_em"),
                            table_or_collection=None,
                            persistence_style="doctrine",
                            operations=[m_low.upper()],
                            is_dynamic_query=False,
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
                                    extraction_method="framework_adapter_symfony",
                                )
                            ],
                        )
                    )

    def _extract_symfony_http_services_and_responses(
        self,
        *,
        ast_result: PhpAstScannerResult,
        config_result: StaticConfigInspectionResult | None,
        resolver: SymbolResolver,
        repo_source_id: str,
        http_clients: list[ExternalHttpCallCapability],
        responses_errors: list[ResponseErrorCapability],
        relationships: list[ComponentRelationship],
    ) -> None:
        # 1. Upgrade generic HttpClient calls backed by Symfony HttpClientInterface
        existing_http_lines: set[tuple[str, int]] = set()
        for hc in http_clients:
            if hc.evidence:
                existing_http_lines.add((hc.evidence[0].file_path, hc.evidence[0].line_start))
            if hc.caller_symbol and "::" in hc.caller_symbol:
                owner_cls = hc.caller_symbol.split("::", 1)[0].lstrip("\\")
                file_ast = next(
                    (
                        f
                        for f in ast_result.files
                        if any(d.fqn == owner_cls for d in f.declarations)
                    ),
                    None,
                )
                if file_ast and any(
                    "symfony\\contracts\\httpclient" in imp.fqn.lower()
                    for imp in file_ast.use_imports
                ):
                    hc.client_library = "symfony_http_client"
                    if (
                        hc.evidence
                        and any(
                            k in (hc.evidence[0].excerpt or "").lower()
                            for k in ("auth_bearer", "auth_basic", "authorization")
                        )
                        and "Authorization" not in hc.auth_header_hints
                    ):
                        hc.auth_header_hints.append("Authorization")

        for file_ast in ast_result.files:
            has_sym_http = any(
                "symfony\\contracts\\httpclient" in imp.fqn.lower()
                for imp in file_ast.use_imports
            )
            if has_sym_http:
                for mc in file_ast.method_calls:
                    if (
                        mc.method_name.lower() == "request"
                        and (file_ast.relative_path, mc.line_start) not in existing_http_lines
                        and mc.first_str_arg
                    ):
                        raw_url = mc.second_str_arg
                        is_dyn = (
                            mc.has_dynamic_arg
                            or not raw_url
                            or not raw_url.startswith(("http://", "https://"))
                        )
                        auth_hints: list[str] = []
                        low_ex = mc.excerpt.lower()
                        if (
                            "auth_bearer" in low_ex
                            or "auth_basic" in low_ex
                            or "authorization" in low_ex
                        ):
                            auth_hints.append("Authorization")
                        http_clients.append(
                            ExternalHttpCallCapability(
                                client_library="symfony_http_client",
                                http_method=mc.first_str_arg.upper(),
                                target_url_or_expr=_normalize_url_or_text(raw_url) or "<dynamic>",
                                is_dynamic_target=is_dyn,
                                caller_symbol=mc.symbol_name or file_ast.relative_path,
                                auth_header_hints=auth_hints,
                                implementation_status="inferred"
                                if is_dyn
                                else "explicitly_implemented",
                                confidence="inferred" if is_dyn else "documented",
                                evidence=[
                                    _ev(
                                        repo_source_id=repo_source_id,
                                        file_path=file_ast.relative_path,
                                        line_start=mc.line_start,
                                        line_end=mc.line_end,
                                        symbol_name=mc.symbol_name,
                                        confidence="inferred" if is_dyn else "documented",
                                        excerpt=mc.excerpt,
                                        extraction_method="framework_adapter_symfony",
                                    )
                                ],
                            )
                        )

            # 2. `$this->json([...], Response::HTTP_UNPROCESSABLE_ENTITY)` & JsonResponse HTTP_*
            for mc in file_ast.method_calls:
                if (
                    mc.method_name.lower() == "json"
                    and mc.object_expr.strip() == "$this"
                    and mc.symbol_name
                ):
                    code = _resolve_symfony_status(mc.second_str_arg) or "200"
                    err_keys = [
                        k
                        for k in mc.array_keys
                        if k.lower() in {"error", "errors", "message", "code", "detail"}
                    ]
                    responses_errors.append(
                        ResponseErrorCapability(
                            handler_symbol=mc.symbol_name,
                            status_codes=[code],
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
                                    extraction_method="framework_adapter_symfony",
                                )
                            ],
                        )
                    )

            for inst in file_ast.instantiations:
                if "jsonresponse" in inst.class_name.lower() and inst.symbol_name:
                    inst_code = _resolve_symfony_status(inst.second_str_arg)
                    if inst_code:
                        responses_errors.append(
                            ResponseErrorCapability(
                                handler_symbol=inst.symbol_name,
                                status_codes=[inst_code],
                                content_types=["application/json"],
                                implementation_status="explicitly_implemented",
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
                                        extraction_method="framework_adapter_symfony",
                                    )
                                ],
                            )
                        )
                elif "httpexception" in inst.class_name.lower() and inst.symbol_name:
                    exc_code = _resolve_symfony_status(inst.first_str_arg)
                    if exc_code:
                        responses_errors.append(
                            ResponseErrorCapability(
                                handler_symbol=inst.symbol_name,
                                status_codes=[exc_code],
                                exception_classes=[inst.class_name],
                                implementation_status="explicitly_implemented",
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
                                        extraction_method="framework_adapter_symfony",
                                    )
                                ],
                            )
                        )

        # 3. `services.yaml` DI bindings -> `injects` edges
        if config_result and config_result.service_bindings:
            for iface_fqn, impl_fqn in config_result.service_bindings.items():
                relationships.append(
                    ComponentRelationship(
                        source_symbol=iface_fqn,
                        relation="injects",
                        target_symbol=impl_fqn,
                        confidence="documented",
                        evidence=[
                            _ev(
                                repo_source_id=repo_source_id,
                                file_path="config/services.yaml",
                                line_start=1,
                                line_end=1,
                                symbol_name=iface_fqn,
                                confidence="documented",
                                excerpt=redact_php_evidence(f"{iface_fqn}: @{impl_fqn}"),
                                extraction_method="config_file",
                            )
                        ],
                    )
                )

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
        # Attach Symfony `security.yaml` `access_control` rules matching each route's path
        if not config_result or not config_result.sym_access_controls:
            return
        for rule in config_result.sym_access_controls:
            pattern = str(rule.get("path", "")).strip()
            roles = rule.get("roles", [])
            if not pattern or not isinstance(roles, list):
                continue
            try:
                compiled = re.compile(pattern)
            except re.error:
                continue
            for route in routes:
                if route.path.startswith("/") and compiled.search(route.path):
                    for role in roles:
                        role_s = str(role).strip()
                        if role_s and role_s not in route.auth_guards:
                            route.auth_guards.append(role_s)
                        if role_s and role_s not in route.middleware:
                            route.middleware.append(role_s)
