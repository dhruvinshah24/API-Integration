"""Deterministic multi-signal GapMatcher comparing ServiceSpec against CapabilityMap."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import SplitResult, urlsplit

from app.schemas.capability_map import (
    AuthMiddlewareCapability,
    CapabilityMap,
    CodeEvidenceRef,
    CodeRouteCapability,
    ControllerCapability,
    ExternalHttpCallCapability,
    FactConfidence,
    ServiceCapability,
)
from app.schemas.documentation import EndpointSpec, EvidenceRef, ServiceSpec
from app.schemas.planning import (
    GapEvidenceRef,
    GapItem,
    GapMatrix,
    GapStatus,
    GapSummaryCounts,
    MatchedCapabilityRef,
    OutboundOperationEvidence,
    RiskLevel,
)
from app.services.analysis.redaction import redact_php_evidence
from app.services.planning.evidence_review import header_wording
from app.services.planning.provenance_validator import IndexedCapabilities, build_capability_index
from app.services.planning.requirement_extractor import (
    CanonicalRequirement,
    compute_gap_input_fingerprint,
    extract_canonical_requirements,
    normalize_api_path,
)

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_BODY_TYPE_RULES = {
    "integer": {"integer", "int", "is_int"},
    "number": {"numeric", "is_float", "is_int"},
    "string": {"string", "is_string"},
    "boolean": {"boolean", "bool", "is_bool"},
    "array": {"array", "is_array"},
}


@dataclass(frozen=True, slots=True)
class _CoverageProfile:
    analyzed_php_files: int
    truncated: bool
    syntax_error_count: int
    version_mismatch_count: int
    dynamic_construct_count: int
    is_incomplete: bool
    limitations: tuple[str, ...]


def _build_coverage_profile(cap: CapabilityMap) -> _CoverageProfile:
    cov = cap.coverage
    lims: list[str] = list(cov.limitations)
    if cov.analyzed_php_files == 0:
        lims.append("Zero PHP files were analysed in repository coverage.")
    if cov.truncated:
        lims.append("Repository AST output was truncated by configured safety limits.")
    if cov.syntax_error_files:
        lims.append(f"{len(cov.syntax_error_files)} PHP file(s) had syntax errors.")
    if cov.version_mismatch_files:
        lims.append(f"{len(cov.version_mismatch_files)} PHP file(s) had PHP version mismatches.")
    if cov.unresolved_dynamic_constructs:
        lims.append(
            f"{len(cov.unresolved_dynamic_constructs)} unresolved dynamic construct(s) detected."
        )

    is_incomplete = (
        cov.analyzed_php_files == 0
        or cov.truncated
        or bool(cov.syntax_error_files)
        or bool(cov.version_mismatch_files)
    )
    return _CoverageProfile(
        analyzed_php_files=cov.analyzed_php_files,
        truncated=cov.truncated,
        syntax_error_count=len(cov.syntax_error_files),
        version_mismatch_count=len(cov.version_mismatch_files),
        dynamic_construct_count=len(cov.unresolved_dynamic_constructs),
        is_incomplete=is_incomplete,
        limitations=tuple(dict.fromkeys(lims)),
    )


def _format_doc_location(ev: EvidenceRef) -> str:
    if ev.page_number is not None:
        return f"page:{ev.page_number}"
    if ev.line_start is not None:
        return (
            f"lines:{ev.line_start}-{ev.line_end}"
            if ev.line_end and ev.line_end > ev.line_start
            else f"line:{ev.line_start}"
        )
    if ev.anchor:
        return f"#{ev.anchor.lstrip('#')}"
    if ev.schema_path:
        return ev.schema_path
    return ev.heading or ev.format


def _combine_evidence_refs(
    doc_ev: list[EvidenceRef],
    code_ev: list[CodeEvidenceRef],
) -> tuple[list[CodeEvidenceRef], list[GapEvidenceRef]]:
    dedup_code: list[CodeEvidenceRef] = []
    seen_code: set[tuple[str, int, int, str | None]] = set()
    for ce in code_ev:
        key = (ce.file_path, ce.line_start, ce.line_end, ce.symbol_name)
        if key not in seen_code:
            seen_code.add(key)
            cleaned_excerpt = redact_php_evidence(ce.excerpt, max_length=300)
            dedup_code.append(ce.model_copy(update={"excerpt": cleaned_excerpt}))

    unified: list[GapEvidenceRef] = []
    for de in doc_ev[:8]:
        unified.append(
            GapEvidenceRef(
                source_kind="documentation",
                source_id=de.source_id,
                location=_format_doc_location(de),
                symbol_or_path=de.filename,
                confidence=de.confidence or "documented",
                excerpt=de.excerpt,
            )
        )
    for ce in dedup_code[:8]:
        unified.append(
            GapEvidenceRef(
                source_kind="code",
                source_id=ce.repo_source_id,
                location=f"{ce.file_path}:{ce.line_start}-{ce.line_end}",
                symbol_or_path=ce.file_path,
                confidence=ce.confidence,
                excerpt=ce.excerpt,
            )
        )
    return dedup_code, unified


def _route_handler_symbols(
    cap: CapabilityMap,
    route: CodeRouteCapability,
) -> set[str]:
    syms: set[str] = set()
    if route.handler_symbol:
        syms.add(route.handler_symbol)
        if "::" in route.handler_symbol:
            syms.add(route.handler_symbol.split("::", 1)[0])
    route_key = f"{route.method.upper()} {route.path}"
    for rel in cap.relationships:
        if rel.source_symbol == route_key and rel.target_symbol:
            syms.add(rel.target_symbol)
            if "::" in rel.target_symbol:
                syms.add(rel.target_symbol.split("::", 1)[0])
        elif route.handler_symbol and rel.source_symbol in syms and rel.target_symbol:
            syms.add(rel.target_symbol)
    return syms


def _controller_is_stub(
    cap: CapabilityMap,
    handler_symbol: str | None,
) -> ControllerCapability | ServiceCapability | None:
    if not handler_symbol:
        return None
    cls_name = handler_symbol.split("::", 1)[0].lstrip("\\").lower()
    for ctrl in cap.controllers:
        if ctrl.class_fqn.lstrip("\\").lower() == cls_name and (
            not ctrl.methods or ctrl.implementation_status != "explicitly_implemented"
        ):
            return ctrl
    for svc in cap.services:
        if svc.class_fqn.lstrip("\\").lower() == cls_name and (
            not svc.public_methods or svc.implementation_status != "explicitly_implemented"
        ):
            return svc
    return None


def _path_tokens(norm_path: str) -> list[str]:
    return [tok for tok in _NON_ALNUM_RE.split(norm_path.lower()) if tok and tok != "*"]


def _name_only_stubs_for_endpoint(
    req: CanonicalRequirement,
    cap: CapabilityMap,
    cap_idx: IndexedCapabilities,
) -> list[tuple[MatchedCapabilityRef, list[CodeEvidenceRef]]]:
    raw_path = str(req.metadata.get("norm_path") or "")
    tokens = [t for t in _path_tokens(raw_path) if t not in {"api", "v1", "v2", "v3"}]
    op_id = str(req.metadata.get("operation_id") or "").lower()
    hints = set(tokens)
    if op_id:
        hints.add(op_id)
    if not hints:
        return []

    matches: list[tuple[MatchedCapabilityRef, list[CodeEvidenceRef]]] = []
    for idx, ctrl in enumerate(cap.controllers):
        fqn_low = ctrl.class_fqn.lower()
        if any(len(h) >= 4 and h in fqn_low for h in hints):
            matches.append(
                (
                    MatchedCapabilityRef(
                        capability_id=cap_idx.controller_ids[idx],
                        capability_section="controllers",
                        symbol_or_path=ctrl.class_fqn,
                        implementation_status=ctrl.implementation_status,
                        confidence=ctrl.confidence,
                        match_signals=["name_similarity_only_unverified"],
                    ),
                    list(ctrl.evidence),
                )
            )
    for idx, svc in enumerate(cap.services):
        fqn_low = svc.class_fqn.lower()
        if any(len(h) >= 4 and h in fqn_low for h in hints):
            matches.append(
                (
                    MatchedCapabilityRef(
                        capability_id=cap_idx.service_ids[idx],
                        capability_section="services",
                        symbol_or_path=svc.class_fqn,
                        implementation_status=svc.implementation_status,
                        confidence=svc.confidence,
                        match_signals=["name_similarity_only_unverified"],
                    ),
                    list(svc.evidence),
                )
            )
    return matches


def _is_inbound_webhook_endpoint(norm_path: str) -> bool:
    return norm_path.startswith(("/webhook", "/webhooks"))


def _is_inbound_auth_middleware(am: AuthMiddlewareCapability) -> bool:
    name_low = am.name.lower()
    scope_low = (am.enforcement_scope or "").lower()
    if am.kind in {"sanctum", "session", "custom"}:
        return True
    if "sanctum" in name_low or "passport" in name_low or "auth:" in name_low:
        return True
    return "routes/" in scope_low or "middleware" in scope_low


def _find_near_path_http_mismatches(
    norm_target: str,
    req_method: str,
    cap: CapabilityMap,
    base_urls: tuple[str, ...],
) -> list[tuple[int, ExternalHttpCallCapability, list[str]]]:
    """Find outbound HTTP calls differing only by singular/plural (e.g. /refund vs /refunds)."""
    hits: list[tuple[int, ExternalHttpCallCapability, list[str]]] = []
    target_stripped = norm_target.rstrip("/") or "/"
    for idx, client in enumerate(cap.external_http_clients):
        if not client.target_url_or_expr or client.callable_reachability or (
            client.outbound_flow and client.outbound_flow.origin_certainty == "ambiguous"
        ):
            continue
        if client.http_method and client.http_method.upper() != req_method:
            continue
        bases = [base for base in base_urls if _literal_http_url(base)]
        if (
            bases
            and _literal_http_url(client.target_url_or_expr)
            and not any(
                _matches_literal_base_url(base, client.target_url_or_expr) for base in bases
            )
        ):
            continue
        norm_client_path, _ = normalize_api_path(client.target_url_or_expr)
        if norm_client_path == norm_target:
            continue
        client_stripped = norm_client_path.rstrip("/") or "/"
        is_singular_plural = (
            client_stripped == f"{target_stripped}s"
            or f"{client_stripped}s" == target_stripped
            or client_stripped.endswith(f"{target_stripped}s")
            or (target_stripped != "/" and f"{client_stripped}s".endswith(target_stripped))
        )
        if is_singular_plural:
            hits.append((idx, client, ["outbound_http_path_mismatch"]))
    return hits


def _collect_route_candidates(
    norm_target: str,
    cap: CapabilityMap,
    base_urls: tuple[str, ...],
) -> tuple[
    list[tuple[int, CodeRouteCapability, list[str]]],
    list[tuple[int, ExternalHttpCallCapability, list[str]]],
]:
    route_hits: list[tuple[int, CodeRouteCapability, list[str]]] = []
    for idx, route in enumerate(cap.routes):
        norm_code_path, _ = normalize_api_path(route.path)
        if norm_code_path == norm_target:
            sigs = ["path_template_match"]
            if route.is_dynamic_path:
                sigs.append("dynamic_path_expression")
            route_hits.append((idx, route, sigs))

    http_hits: list[tuple[int, ExternalHttpCallCapability, list[str]]] = []
    for idx, client in enumerate(cap.external_http_clients):
        if not client.target_url_or_expr or client.callable_reachability or (
            client.outbound_flow and client.outbound_flow.origin_certainty == "ambiguous"
        ):
            continue
        if _matches_operation_target(norm_target, client.target_url_or_expr, base_urls):
            sigs = ["outbound_http_target_match"]
            if client.is_dynamic_target:
                sigs.append("dynamic_target_expression")
            http_hits.append((idx, client, sigs))
    return route_hits, http_hits


def _literal_http_url(value: str) -> SplitResult | None:
    """Return an HTTP URL with a usable origin even when its path is dynamic."""
    try:
        url = urlsplit(value)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or any(char in url.hostname for char in "{}$ ")
        ):
            return None
        _ = url.port  # Invalid explicit ports raise ValueError on access.
    except ValueError:
        return None
    return url


def _has_unverified_outbound(
    cap: CapabilityMap, method: str, path: str, base_urls: tuple[str, ...]
) -> bool:
    return any(
        client.call_site_id
        and client.callable_reachability in {"conditional", "unverified_entry"}
        and (client.http_method or "").upper() == method
        and _matches_operation_target(path, client.target_url_or_expr or "", base_urls)
        for client in cap.external_http_clients
    )


def _matches_literal_base_url(base: str, target: str) -> bool:
    """Require the same HTTP origin and a path prefix at a segment boundary."""
    expected, observed = _literal_http_url(base), _literal_http_url(target)
    if expected is None or observed is None:
        return False
    default_port = 443 if expected.scheme == "https" else 80
    if (expected.scheme, expected.hostname, expected.port or default_port) != (
        observed.scheme,
        observed.hostname,
        observed.port or default_port,
    ):
        return False
    prefix = expected.path.rstrip("/")
    return not prefix or observed.path == prefix or observed.path.startswith(f"{prefix}/")


def _matches_operation_target(norm_target: str, target: str, base_urls: tuple[str, ...]) -> bool:
    observed = _literal_http_url(target)
    bases = [base for base in base_urls if _literal_http_url(base)]
    norm_client_path, _ = normalize_api_path(target)
    if observed is not None and bases:
        for base in bases:
            if not _matches_literal_base_url(base, target):
                continue
            # Some source documents include the server prefix in operation paths.
            path_relative_to_base = observed.path[len(urlsplit(base).path.rstrip("/")) :]
            if norm_target in {norm_client_path, normalize_api_path(path_relative_to_base)[0]}:
                return True
        return False
    if observed is not None:
        return norm_client_path == norm_target
    # Dynamic configuration may supply an origin and prefix at runtime.
    return norm_client_path == norm_target or (
        norm_target != "/" and norm_client_path.endswith(norm_target)
    )


def _absent_classification(
    cov: _CoverageProfile,
    *,
    category_label: str,
    uncertainty: list[str],
    missing_rule: str,
    missing_action: str,
    risk_level: RiskLevel,
) -> tuple[GapStatus, FactConfidence, str, str, RiskLevel, str, str]:
    if cov.analyzed_php_files == 0 or cov.truncated:
        uncertainty.extend(cov.limitations)
        return (
            "undetermined",
            "unknown",
            f"Cannot determine {category_label} status because repository "
            "analysis coverage is incomplete.",
            "Insufficient AST coverage prevents confirming whether this "
            "requirement is implemented.",
            "medium",
            "Re-run PHP AST analysis with valid non-truncated PHP sources.",
            "RULE-COVERAGE-UNDETERMINED",
        )
    if (
        cov.syntax_error_count > 0
        or cov.version_mismatch_count > 0
        or cov.dynamic_construct_count > 0
    ):
        uncertainty.extend(cov.limitations)
        return (
            "requires_investigation",
            "inferred",
            f"No static evidence found for {category_label}, but parser reported "
            "syntax or dynamic construct gaps.",
            "Dynamic routing, syntax errors, or version mismatches may hide an "
            "existing implementation.",
            "medium",
            f"Inspect flagged PHP files manually or resolve parser warnings before "
            f"implementing {category_label}.",
            "RULE-COVERAGE-INVESTIGATE",
        )
    return (
        "missing",
        "documented",
        f"No matching PHP implementation evidence found for {category_label} "
        "across clean AST coverage.",
        f"Missing {category_label} causes integration failure or incomplete contract compliance.",
        risk_level,
        missing_action,
        missing_rule,
    )


def _eval_endpoint(
    req: CanonicalRequirement,
    cap: CapabilityMap,
    cap_idx: IndexedCapabilities,
    cov: _CoverageProfile,
) -> GapItem:
    req_method = str(req.metadata.get("method") or "").upper()
    norm_path = str(req.metadata.get("norm_path") or "/")
    is_inbound_webhook = _is_inbound_webhook_endpoint(norm_path)
    route_hits, http_hits = _collect_route_candidates(norm_path, cap, req.metadata["base_urls"])
    near_http_hits = (
        []
        if is_inbound_webhook
        else _find_near_path_http_mismatches(norm_path, req_method, cap, req.metadata["base_urls"])
    )
    matched_refs: list[MatchedCapabilityRef] = []
    code_ev: list[CodeEvidenceRef] = []
    uncertainty: list[str] = []

    for c in req.related_conflicts:
        uncertainty.append(f"Documentation conflict: {c.summary}")

    method_routes = [(i, r, s) for i, r, s in route_hits if r.method.upper() in {req_method, "ANY"}]
    wrong_method_routes = [
        (i, r, s) for i, r, s in route_hits if r.method.upper() not in {req_method, "ANY"}
    ]
    method_http = [
        (i, h, s) for i, h, s in http_hits if (h.http_method or "").upper() == req_method
    ]
    wrong_method_http = [
        (i, h, s)
        for i, h, s in http_hits
        if h.http_method
        and h.http_method.upper() != req_method
        and h.http_method.upper() not in req.metadata.get("documented_methods", [])
    ]
    unlinked_http = [
        (idx, client)
        for idx, client in enumerate(cap.external_http_clients)
        if client.callable_reachability
        and (client.http_method or "").upper() == req_method
        and _matches_operation_target(
            norm_path, client.target_url_or_expr or "", req.metadata["base_urls"]
        )
    ]

    for i, r, s in method_routes:
        sig_label = (
            "http_method_exact" if is_inbound_webhook else "incoming_route_only_not_outbound"
        )
        matched_refs.append(
            MatchedCapabilityRef(
                capability_id=cap_idx.route_ids[i],
                capability_section="routes",
                symbol_or_path=f"{r.method} {r.path}",
                implementation_status=r.implementation_status,
                confidence=r.confidence,
                match_signals=[*s, sig_label],
            )
        )
        code_ev.extend(r.evidence)
    for i, h, s in method_http:
        matched_refs.append(
            MatchedCapabilityRef(
                capability_id=cap_idx.http_client_ids[i],
                capability_section="external_http_clients",
                symbol_or_path=f"{h.http_method or 'HTTP'} {h.target_url_or_expr}",
                implementation_status=h.implementation_status,
                confidence=h.confidence,
                match_signals=[*s, "http_method_exact"],
            )
        )
        code_ev.extend(h.evidence)

    status: GapStatus
    conf: FactConfidence
    rule_id: str
    explanation: str
    risk_level: RiskLevel
    risk_impact: str
    next_action: str

    if not method_http and unlinked_http and not is_inbound_webhook:
        for idx, client in unlinked_http:
            matched_refs.append(
                MatchedCapabilityRef(
                    capability_id=cap_idx.http_client_ids[idx],
                    capability_section="external_http_clients",
                    symbol_or_path=client.target_url_or_expr,
                    implementation_status=client.implementation_status,
                    confidence=client.confidence,
                    match_signals=["outbound_call_path_unverified"],
                )
            )
            code_ev.extend(client.evidence)
        status, conf, rule_id = "requires_investigation", "inferred", "RULE-EP-CALL-PATH-UNVERIFIED"
        explanation = f"Found a candidate for {req_method} {norm_path} on an unverified call path."
        uncertainty.append("An application entry or branch leading to this call is unverified.")
        risk_level = "medium"
        risk_impact = "The application may never send this request."
        next_action = "Trace this call from an entry point and verify any branch conditions."
    elif not method_http and near_http_hits:
        for i, h, s in near_http_hits:
            matched_refs.append(
                MatchedCapabilityRef(
                    capability_id=cap_idx.http_client_ids[i],
                    capability_section="external_http_clients",
                    symbol_or_path=f"{h.http_method or req_method} {h.target_url_or_expr}",
                    implementation_status=h.implementation_status,
                    confidence=h.confidence,
                    match_signals=s,
                )
            )
            code_ev.extend(h.evidence)
        if method_routes:
            uncertainty.append(
                f"Incoming PHP route {req_method} {norm_path} exists, but outbound client targets "
                "a mismatched path."
            )
        status = "conflicting_implementation"
        conf = "documented"
        rule_id = "RULE-EP-PATH-MISMATCH"
        explanation = (
            f"Outbound HTTP client calls a mismatched path instead of canonical "
            f"{req_method} {norm_path}."
        )
        risk_level = "high"
        risk_impact = "Calling a deprecated or mismatched endpoint path causes 404/400 API errors."
        next_action = (
            f"Update outbound HTTP client call to target canonical {req_method} {norm_path}."
        )

    elif not matched_refs and (wrong_method_http or (is_inbound_webhook and wrong_method_routes)):
        for i, r, s in wrong_method_routes if is_inbound_webhook else []:
            matched_refs.append(
                MatchedCapabilityRef(
                    capability_id=cap_idx.route_ids[i],
                    capability_section="routes",
                    symbol_or_path=f"{r.method} {r.path}",
                    implementation_status=r.implementation_status,
                    confidence=r.confidence,
                    match_signals=[*s, "http_method_mismatch"],
                )
            )
            code_ev.extend(r.evidence)
        for i, h, s in wrong_method_http:
            matched_refs.append(
                MatchedCapabilityRef(
                    capability_id=cap_idx.http_client_ids[i],
                    capability_section="external_http_clients",
                    symbol_or_path=f"{h.http_method} {h.target_url_or_expr}",
                    implementation_status=h.implementation_status,
                    confidence=h.confidence,
                    match_signals=[*s, "http_method_mismatch"],
                )
            )
            code_ev.extend(h.evidence)
        status = "conflicting_implementation"
        conf = "documented"
        rule_id = "RULE-EP-WRONG-METHOD"
        explanation = (
            f"Path matches {norm_path}, but existing PHP code uses a different HTTP method "
            f"instead of required {req_method}."
        )
        risk_level = "high"
        risk_impact = "HTTP method mismatch causes 405 Method Not Allowed or failed API calls."
        next_action = f"Update or add a {req_method} handler/client call for {norm_path}."

    elif method_http or (is_inbound_webhook and method_routes):
        has_dynamic = any(r.is_dynamic_path for _, r, _ in method_routes) or any(
            h.is_dynamic_target for _, h, _ in method_http
        )
        stub_handlers = (
            [
                st
                for _, r, _ in method_routes
                if (st := _controller_is_stub(cap, r.handler_symbol)) is not None
            ]
            if is_inbound_webhook
            else []
        )
        unresolved_doc_conflict = any(
            c.resolution_status == "unresolved_conflict" for c in req.related_conflicts
        )
        explicit_http = any(
            h.implementation_status == "explicitly_implemented" and h.confidence == "documented"
            for _, h, _ in method_http
        )
        explicit_route = is_inbound_webhook and any(
            r.implementation_status == "explicitly_implemented" and r.confidence == "documented"
            for _, r, _ in method_routes
        )
        if unresolved_doc_conflict:
            status = "conflicting_implementation"
            conf = "documented"
            rule_id = "RULE-DOC-CONFLICT"
            explanation = (
                "Endpoint matches code, but uploaded documentation contains unresolved conflicts."
            )
            risk_level = "high"
            risk_impact = (
                "Ambiguous API contract across sources risks integrating against wrong behavior."
            )
            next_action = (
                "Resolve conflicting API specification sources before modifying integration logic."
            )
        elif method_http and (
            missing_headers := [
                name
                for name in req.metadata.get("headers", [])
                if not all(
                    name.lower() in {hint.lower() for hint in h.auth_header_hints}
                    for _, h, _ in method_http
                )
            ]
        ):
            status, conf, rule_id = "partially_implemented", "documented", "RULE-EP-EXTEND-HEADERS"
            explanation = (
                f"Found an outbound {req_method} {norm_path} request. "
                f"Required headers were not observed: {', '.join(missing_headers)}."
            )
            risk_level, risk_impact = (
                "medium",
                "The provider may reject requests without the required headers.",
            )
            next_action = f"Add {', '.join(missing_headers)} to the existing request."
            if has_dynamic:
                uncertainty.append("The configured base URL requires confirmation.")
        elif has_dynamic or stub_handlers:
            status = "requires_investigation"
            conf = "inferred"
            rule_id = "RULE-EP-DYNAMIC-OR-STUB" if has_dynamic else "RULE-EP-STUB-HANDLER"
            uncertainty.append(
                "Matched outbound HTTP call/route uses dynamic expression or lacks "
                "full confirmation."
            )
            explanation = (
                f"Matched candidate for {req_method} {norm_path}, but dynamic expressions or "
                "partial/stub evidence prevents confirming full implementation."
            )
            risk_level = "medium"
            risk_impact = (
                "Endpoint URL resolution or handler body may be incomplete or conditional."
            )
            next_action = (
                f"Verify runtime path resolution and outbound client logic "
                f"for {req_method} {norm_path}."
            )
        elif explicit_http or explicit_route:
            status = "already_implemented"
            conf = "documented"
            rule_id = "RULE-EP-EXACT-MATCH"
            explanation = (
                f"Verified explicit outbound {req_method} {norm_path} call with AST evidence."
                if explicit_http
                else (
                    f"Verified explicit inbound webhook route {req_method} {norm_path} "
                    "with AST evidence."
                )
            )
            risk_level = "low"
            risk_impact = "Core endpoint call/route exists; verify finer parameter/auth gap items."
            next_action = (
                "Retain existing endpoint implementation and confirm downstream payload checks."
            )
        else:
            status = "partially_implemented"
            conf = "inferred"
            rule_id = "RULE-EP-PARTIAL-MATCH"
            explanation = (
                f"Found partial or inferred outbound evidence for {req_method} {norm_path} "
                "without full confirmation."
            )
            risk_level = "medium"
            risk_impact = "Outbound HTTP call is only partially verified."
            next_action = f"Complete outbound HTTP client logic for {req_method} {norm_path}."

    elif method_routes:
        status, conf, explanation, risk_impact, risk_level, next_action, rule_id = (
            _absent_classification(
                cov,
                category_label=f"outbound {req_method} {norm_path}",
                uncertainty=uncertainty,
                missing_rule="RULE-EP-INCOMING-ROUTE-ONLY",
                missing_action=f"Implement an outbound client call for {req_method} {norm_path}.",
                risk_level="medium",
            )
        )
        uncertainty.append(
            "An incoming PHP route does not prove the target application calls the third-party API."
        )
        explanation += " The matching incoming route is local-only evidence."
    else:
        stubs = _name_only_stubs_for_endpoint(req, cap, cap_idx)
        if stubs:
            for m_ref, ev_list in stubs:
                matched_refs.append(m_ref)
                code_ev.extend(ev_list)
            status = "requires_investigation"
            conf = "inferred"
            rule_id = "RULE-EP-NAME-ONLY-GUARD"
            uncertainty.append(
                "Matched only by controller/service class name; no matching "
                "route or HTTP call observed."
            )
            explanation = (
                f"Found name-similar PHP class(es) without an observed {req_method} {norm_path} "
                "route or HTTP call; refusing to claim implementation from naming alone."
            )
            risk_level = "medium"
            risk_impact = "Stub or similarly named class may be unrelated or unimplemented."
            next_action = (
                f"Inspect candidate classes and wire explicit {req_method} "
                f"{norm_path} endpoint logic."
            )
        else:
            (
                status,
                conf,
                explanation,
                risk_impact,
                risk_level,
                next_action,
                rule_id,
            ) = _absent_classification(
                cov,
                category_label=f"endpoint {req_method} {norm_path}",
                uncertainty=uncertainty,
                missing_rule="RULE-EP-MISSING",
                missing_action=f"Implement {req_method} {norm_path} endpoint/client integration.",
                risk_level="high",
            )

    dedup_code, unified_ev = _combine_evidence_refs(req.doc_evidence, code_ev)
    return GapItem(
        requirement_id=req.requirement_id,
        requirement_description=req.requirement_description,
        category=req.category,
        service_spec_fact=req.fact_ref,
        doc_evidence=req.doc_evidence,
        matched_capabilities=matched_refs,
        code_evidence=dedup_code,
        evidence_refs=unified_ev,
        status=status,
        confidence=conf,
        explanation=explanation,
        risk_level=risk_level,
        risk_or_impact=risk_impact,
        recommended_next_action=next_action,
        uncertainty_notes=list(dict.fromkeys(uncertainty)),
        matching_rule_id=rule_id,
    )


def _request_validation_links(
    req: CanonicalRequirement,
    client: ExternalHttpCallCapability,
    cap: CapabilityMap,
) -> list[int]:
    """Confirm supported field constraints in the same callable before transmission."""
    if client.call_site_id:
        # A same-symbol, earlier validator does not prove which value was sent.
        return []
    schemas = req.metadata.get("body_schemas", [])
    if len(schemas) != 1:
        return []
    (schema,) = schemas
    properties = schema.get("properties", {})
    required_fields = schema.get("required", [])
    if (
        not isinstance(properties, dict)
        or not isinstance(required_fields, list)
        or not all(isinstance(field, str) for field in required_fields)
    ):
        return []
    required = set(required_fields)
    fields = required or set(properties)
    if (
        schema.get("type") != "object"
        or set(schema) - {"type", "properties", "required", "title", "description"}
        or not fields
        or not fields.issubset(client.payload_fields)
        or not client.caller_symbol
    ):
        return []

    links: list[int] = []
    for idx, val in enumerate(cap.validation_rules):
        if (
            (val.target_symbol or "").lstrip("\\") != client.caller_symbol.lstrip("\\")
            or val.implementation_status != "explicitly_implemented"
            or val.confidence != "documented"
            or not any(
                check.file_path == call.file_path and check.line_end < call.line_start
                for check in val.evidence
                for call in client.evidence
            )
        ):
            continue
        for field in fields:
            prop = properties.get(field, {})
            rules = set(val.rules_by_field.get(field, []))
            field_type = prop.get("type") if isinstance(prop, dict) else None
            type_rules = _BODY_TYPE_RULES.get(field_type) if isinstance(field_type, str) else None
            if (
                not type_rules
                or set(prop) - {"type", "title", "description"}
                or not rules & type_rules
                or (field in required and not rules & {"required", "required_key"})
            ):
                break
        else:
            links.append(idx)
    return links


def _nested_required_payload_paths(
    schema: dict[str, object], prefix: str = "", depth: int = 0
) -> set[str]:
    """Read explicit required child keys without treating optional parents as required."""
    if depth >= 8:
        return set()
    if schema.get("type") == "array":
        item = schema.get("items")
        return (
            _nested_required_payload_paths(item, f"{prefix}[]", depth + 1)
            if prefix and isinstance(item, dict)
            else set()
        )
    properties = schema.get("properties")
    required = schema.get("required")
    if not isinstance(properties, dict) or not isinstance(required, list):
        return set()
    paths: set[str] = set()
    for name in required:
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", name):
            continue
        path = f"{prefix}.{name}" if prefix else name
        if prefix:
            paths.add(path)
        child = properties.get(name)
        if isinstance(child, dict):
            paths.update(_nested_required_payload_paths(child, path, depth + 1))
    return paths


def _incomplete_contract(value: object, depth: int = 0) -> bool:
    if not isinstance(value, dict):
        return True
    if depth > 10 or any(k in value for k in (
        "oneOf", "anyOf", "allOf", "$ref", "$circular_ref", "if", "not",
    )):
        return True
    props = value.get("properties", {})
    return (
        not isinstance(props, dict)
        or any(_incomplete_contract(child, depth+1) for child in props.values())
        or ("items" in value and _incomplete_contract(value["items"], depth+1))
    )


def _segment_call(client: ExternalHttpCallCapability, path: str) -> bool:
    """Prove the static route shape only. Never infer the value or encoding of a path ID."""
    flow = client.outbound_flow
    target = client.target_url_or_expr or ""
    url = _literal_http_url(target)
    if (flow and flow.receiver_url and flow.receiver_url.base and flow.receiver_url.segments
            and flow.target == target and flow.origin_certainty == "definite"
            and not flow.uncertainty and len(client.evidence) == 1):
        return (normalize_api_path(flow.receiver_url.suffix)[0] == path
                and path.count("{*}") == len(flow.receiver_url.segments))
    if client.factory_flow and url and not url.query and not url.fragment:
        return (bool(client.invocation_evidence) and len(client.evidence) == 1
                and url.path.split("/").count("{dyn}") == len(client.factory_flow.segments)
                and normalize_api_path(target)[0] == path)
    if not (flow and url and flow.origin_certainty == "definite" and not flow.uncertainty
            and len(flow.alternatives) == 1 and flow.target == target and len(client.evidence) == 1
            and not url.query and not url.fragment and url.path.split("/").count("{dyn}") == 1
            and target.count("{") == 1 and normalize_api_path(target)[0] == path):
        return False
    prefix, suffix = target.split("{dyn}")
    if flow.encoded_segment and flow.encoded_segment.variable:
        return True
    def literal(s: str) -> str:
        return "['\\\"]" + re.escape(s) + "['\\\"]"
    pattern = literal(prefix) + r"\s*\.\s*\$[A-Za-z_]\w*\s*"
    if suffix:
        pattern += r"\.\s*" + literal(suffix)
    verb = re.escape(client.php_method or "")
    return bool(re.search(
        rf"->{verb}\(\s*{pattern}\s*[,)]", client.evidence[0].excerpt or ""
    ))


def _simple_string_body(schema: dict[str, Any], fields: set[str]) -> bool:
    """Only the exact flat string contract proved by the typed early guard."""
    props = schema.get("properties")
    return (
        schema.get("type") == "object"
        and not set(schema) - {"type", "properties", "required", "description", "title"}
        and isinstance(props, dict) and bool(fields) and set(props) == fields
        and set(schema.get("required", [])) == fields
        and all(isinstance(p, dict) and p.get("type") == "string"
                and not set(p) - {"type", "minLength", "description", "title"}
                and p.get("minLength", 0) in (0, 1) for p in props.values())
    )


def _branch_review(item: GapItem, client: ExternalHttpCallCapability) -> None:
    """Separate static implementation limits from permission to edit."""
    flow = client.outbound_flow
    if not flow or not flow.receiver_url or not flow.receiver_url.provider_branch:
        return
    branch = flow.receiver_url.provider_branch
    fact = item.service_spec_fact
    details = fact.details_json
    item.matching_rule_id = "RULE-PROVIDER-CONDITIONAL"
    item.uncertainty_notes = [
        *item.uncertainty_notes,
        f"Registration via {branch.registry} at {branch.registration}.",
        f"Conditional dispatch via {branch.contract} at {branch.selector}.",
        f"Typed consumer at {branch.caller}. Verify the actual selected binding.",
    ]
    if branch.binding_trace:
        item.uncertainty_notes.append(branch.binding_trace)
    if not branch.registry_declared:
        item.uncertainty_notes.append(
            f"No unique declaration of {branch.registry} in the analyzed sources. "
            "Obtain the registry source and verify the key written by register() "
            "against the selector before proposing changes."
        )
    item.risk_or_impact = (
        "Reimplementing the request could duplicate an existing provider path. "
        "The selected binding and application outcome still need verification."
    )
    check = "Exercise the registered provider and a different provider with HTTP fakes."
    if flow.guard_info and flow.guard_info.success_reads and item.category == "response_handling":
        item.uncertainty_notes.append("Verify the extracted values reach the intended consumer.")
    if item.category == "authentication" and client.bearer_token:
        check = ("Verify the Authorization header scheme using a test token. "
                 "Verify rejection without logging credentials.")
    elif item.category == "request_payload":
        mapped = set(details.get("required_fields", [])).intersection(client.payload_fields)
        if mapped:
            check = ("Assert mapped required fields " + ", ".join(sorted(mapped))
                     + " and their values. Test invalid inputs before adding guards.")
    elif item.category == "request_parameter" and flow.receiver_url.segments:
        check = ("Verify the stored ID after creation and its position in the lookup path. "
                 "Exercise absent, invalid and encoded values.")
    elif (guard := flow.guard_info) and item.category in {"response_handling","error_handling"}:
        if item.category == "response_handling":
            check = (f"Fake HTTP {guard.success_status} and inspect downstream state. "
                     "Test a missing or malformed success body and non-success responses.")
        else:
            status = details.get("status_code")
            check = f"Fake HTTP {status} with valid and malformed JSON. "
            schema = details.get("schema")
            if isinstance(schema,dict) and isinstance(schema.get("properties"),dict):
                error = schema["properties"].get("error")
                if (isinstance(error,dict) and isinstance(schema.get("required"),list)
                        and "error" in schema["required"]
                        and isinstance(error.get("required"),list)
                        and all(isinstance(k, str) for k in error["required"])
                        and {"message","code"}.issubset(error["required"])
                        and details.get("media_type") == "application/json"
                        and str(status).startswith(("4","5")) and 200<=guard.success_status<300):
                    item.explanation += " The schema requires error.code and error.message."
                    if guard.failure == "return_false":
                        item.status = "partially_implemented"
                        item.explanation += " This branch collapses failures without reading JSON."
                        check += ("Distinguish a normal pending result from a provider failure at "
                                  "the caller before changing its return contract.")
                    elif "error.message" in guard.fields and "error.code" not in guard.fields:
                        item.status = "partially_implemented"
                        item.explanation += " Only the message is extracted by this helper."
                        item.uncertainty_notes.append(
                            f"Shared failure path {flow.receiver_url.file}::{guard.helper} "
                            f"line {guard.throw_line} throws {guard.exception}."
                        )
                        check += (f"Review shared {client.caller_symbol} helper {guard.helper} "
                                  f"at line {guard.throw_line} once. Check missing keys, "
                                  "non-JSON responses, exception mapping and whether the caller "
                                  "needs the provider code. Do not infer a retry policy.")
    item.recommended_next_action = f"{fact.fact_key} - {check} Confirm {branch.caller}."


def _receiver_notes(
    req: CanonicalRequirement, item: GapItem, clients: dict[str, ExternalHttpCallCapability],
    operations: set[tuple[str, str]],
) -> None:
    method, path = req.metadata.get("method"), req.metadata.get("norm_path")
    if item.status != "requires_investigation":
        return
    section = req.fact_ref.spec_section
    def related(c: ExternalHttpCallCapability) -> bool:
        flow = c.outbound_flow
        return bool(flow and flow.receiver_url and c.http_method and (
            c.http_method, normalize_api_path(flow.receiver_url.suffix)[0]
        ) in operations)

    if section == "auth_schemes" and item.service_spec_fact.details_json.get("scheme") == "bearer":
        candidates = [c for c in clients.values() if c.outbound_flow
                      and c.outbound_flow.receiver_url and c.outbound_flow.receiver_url.base
                      and related(c) and c.bearer_token
                      and c.callable_reachability == "unverified_entry"
                      and c.outbound_flow.receiver_url.base in req.metadata.get("base_urls", ())]
        if candidates:
            item.code_evidence, item.evidence_refs = _combine_evidence_refs(
                item.doc_evidence,
                item.code_evidence + [e for c in candidates[:5] for e in c.evidence],
            )
            item.explanation = (
                "Bearer injection is present on individual calls at the documented base. "
                "Provider selection and full operation coverage remain unverified."
            )
            item.recommended_next_action = "Check token injection separately on each operation."
        return
    if section == "base_urls":
        url = item.service_spec_fact.details_json.get("url")
        declared = [c for c in clients.values() if c.outbound_flow and c.outbound_flow.receiver_url
                    and related(c) and c.outbound_flow.receiver_url.base == url
                    and url and c.evidence
                    and c.callable_reachability == "unverified_entry"]
        if not declared:
            return
        c = declared[0]
        if not c.outbound_flow or not c.outbound_flow.receiver_url:
            return
        prop = c.outbound_flow.receiver_url
        item.code_evidence, item.evidence_refs = _combine_evidence_refs(
            item.doc_evidence, item.code_evidence + c.evidence
        )
        item.explanation = (f"{prop.owner}::${prop.property} declares the documented base URL "
                            f"at {prop.file}:{prop.declaration_line}. Dispatch is unverified.")
        item.recommended_next_action = "Preserve the declaration. Trace provider selection."
        return
    if not method or not path:
        return
    hits = [c for c in clients.values() if c.http_method == method and c.outbound_flow
            and c.outbound_flow.receiver_url and c.outbound_flow.receiver_url.base
            and _matches_operation_target(path, c.target_url_or_expr or "",
                                          req.metadata.get("base_urls", ()))]
    if len(hits) != 1:
        return
    client = hits[0]
    flow = client.outbound_flow
    if not flow or not flow.receiver_url:
        return
    origin = flow.receiver_url
    notes = [f"Static target from {origin.owner}::${origin.property} "
             f"({origin.file}:{origin.declaration_line})."]
    if client.callable_reachability != "unverified_entry":
        return
    key = next(key for key, value in clients.items() if value is client)
    if not item.matched_capabilities:
        item.matched_capabilities.append(MatchedCapabilityRef(
            capability_id=key, capability_section="external_http_clients",
            symbol_or_path=client.target_url_or_expr or path,
            implementation_status=client.implementation_status, confidence=client.confidence,
            match_signals=["outbound_call_path_unverified"],
        ))
    if origin.handler_references:
        notes.append("Handler reference at " + origin.handler_references[0] + ".")
    notes.append(f"{client.caller_symbol} builds {method} {origin.suffix}.")
    if client.bearer_token:
        notes.append("Bearer authentication is present on this call.")
    if origin.segments:
        notes.append("Path source " + ", ".join(origin.segments)
                     + ". Runtime presence, type and encoding remain unverified.")
    if item.category in {"response_handling", "error_handling"} and flow.guard_info:
        guard = flow.guard_info
        notes.append(f"Line {guard.guard_line} checks HTTP {guard.success_status}.")
        if guard.success_reads:
            notes.append("Success JSON reads " + ", ".join(guard.success_reads)
                         + ". Missing or malformed values remain unverified.")
        if guard.failure == "throw":
            notes.append(f"{guard.helper} reads {', '.join(guard.fields)} and throws "
                         f"{guard.exception} at line {guard.throw_line}. "
                         "Malformed body handling and downstream propagation are unverified.")
        else:
            notes.append("Other statuses return false without distinguishing provider errors.")
        notes.extend(origin.test_fakes[:2])
    item.code_evidence, item.evidence_refs = _combine_evidence_refs(
        item.doc_evidence, item.code_evidence + client.evidence
    )
    if item.category == "request_payload":
        required = req.fact_ref.details_json.get("required_fields", [])
        missing = set(required) - set(client.payload_fields)
        if missing:
            notes.append("Required mappings not established: " + ", ".join(sorted(missing)) + ".")
        notes.append("Mapped fields " + ", ".join(client.payload_fields[:24])
                     + ". Runtime validation is unverified.")
    notes.append("Provider dispatch is unverified.")
    item.explanation = " ".join(notes)[:1500]
    item.recommended_next_action = (
        f"Trace provider selection for {method} {origin.suffix} and verify with an HTTP fake. "
        "Preserve existing mappings."
    )
    if item.category in {"error_handling", "response_handling"}:
        item.recommended_next_action = (
            f"Test {method} {origin.suffix} with documented and malformed responses. "
            "Check exception propagation and application state."
        )
    _branch_review(item, client)


def _local_operation(
    req: CanonicalRequirement, item: GapItem, cap: CapabilityMap, ids: list[str],
    cov: _CoverageProfile, *, local_guards: bool = False,
) -> None:
    method = req.metadata.get("method")
    path = req.metadata.get("norm_path")
    bases = req.metadata.get("base_urls", ())
    if (not method or not path or cov.is_incomplete or req.related_conflicts
            or _has_unverified_outbound(cap, method, path, bases)):
        return
    hits = [(i, c) for i, c in enumerate(cap.external_http_clients)
            if c.http_method == method and _matches_operation_target(
                path, c.target_url_or_expr or "", bases)]
    if len(hits) != 1:
        return
    i, client = hits[0]
    flow = client.outbound_flow
    if (not flow or flow.origin_certainty != "definite" or client.callable_reachability
            or not client.call_site_id or not client.invocation_evidence
            or client.confidence != "documented" or len(client.evidence) != 1
            or client.implementation_status != "explicitly_implemented"
            or (client.is_dynamic_target and not _segment_call(client, path))):
        return
    section = req.fact_ref.spec_section
    guarded = [
        r for r in cap.responses_and_errors
        if local_guards and r.rejects_other_status and r.evidence
        and r.upstream_client_symbol == client.caller_symbol
        and r.handler_symbol in {ev.symbol_name for ev in client.invocation_evidence}
        and len(r.status_codes) == 1 and r.status_codes[0].startswith("2")
    ]
    rejection = guarded[0] if len(guarded) == 1 else None
    if section == "required_headers" and item.matching_rule_id == "RULE-COVERAGE-INVESTIGATE":
        name = str(req.metadata.get("header_name"))
        if (not req.metadata.get("required") or not flow.headers_complete or flow.uncertainty
                or name.lower() in {h.lower() for h in client.auth_header_hints}):
            return
        item.status = "missing"
        item.matching_rule_id = "RULE-HDR-LOCAL-ABSENCE"
        item.risk_or_impact = f"The provider may reject or misroute requests without {name}."
        item.explanation = f"{client.caller_symbol} constructs the request without {name}."
        item.recommended_next_action = f"Supply {name} on this operation and assert its value."
        item.uncertainty_notes = ["Static client scope only. Verify runtime middleware separately."]
    elif (section == "endpoints.responses.schemas"
          and item.matching_rule_id == "RULE-ERRBODY-VERIFY"):
        details = item.service_spec_fact.details_json
        code = str(details.get("status_code"))
        fields = ", ".join(str(f) for f in details.get("fields", []))
        owners = {ev.symbol_name for ev in client.invocation_evidence}
        body_refs = [ev for r in cap.responses_and_errors
                  if r.upstream_client_symbol == client.caller_symbol and r.handler_symbol in owners
                  and code in r.status_codes for ev in r.evidence]
        item.code_evidence.extend(body_refs)
        item.recommended_next_action = (
            f"{method} {path}: fake {code} with and without {fields or 'the documented fields'}. "
            "Verify parsing and the failure path without advancing local state."
        )
        schema = details.get("schema")
        required = schema.get("required") if isinstance(schema, dict) else None
        keys = ", ".join(map(str, required)) if isinstance(required, list) else ""
        item.explanation = (
            f"HTTP {code} · Provider documents {details.get('media_type') or 'an error body'}"
            + (f" with required fields [{keys}]" if keys else "") + ". "
        )
        parsed: list[str] = []
        thrown = []
        for response in cap.responses_and_errors:
            if (response.upstream_client_symbol != client.caller_symbol
                    or response.handler_symbol not in owners):
                continue
            for ref in response.evidence:
                line = (ref.excerpt or "").strip()
                guard = re.match(
                    r"if\s*\(\s*(\$\w+)->status\(\)\s*(===|!==)\s*(\d{3})\b", line
                )
                if not guard:
                    continue
                variable, operator, target = guard.groups()
                direct = operator == "===" and target == code
                fallback = operator == "!==" and target.startswith("2") and target != code
                if not (direct or fallback):
                    continue
                tail = line[guard.end():]
                if not re.match(r"\s*(?:\|\|[^;{}]+)?\)\s*throw new [\\\w]+\(", tail):
                    continue
                if ref not in item.code_evidence:
                    item.code_evidence.append(ref)
                thrown.append(f"{response.handler_symbol} throws on "
                              + (f"HTTP {code}" if direct else f"non-{target} responses"))
                if direct:
                    parsed.extend(k for k in re.findall(
                        re.escape(variable) + r"""->json\(['"](\w+)['"]\)""", tail
                    ) if k in details.get("fields", []))
        item.explanation += (
            f"PHP reads {', '.join(parsed)} in this status branch. Schema validation unconfirmed. "
            if parsed else "PHP error-body parsing not established. "
        )
        if rejection and code.startswith(("4", "5")) and not thrown:
            item.code_evidence.extend(rejection.evidence)
            item.explanation += (
                f"{rejection.handler_symbol} returns false for non-{rejection.status_codes[0]} "
                "responses. Verify caller behavior separately."
            )
        else:
            item.explanation += ((thrown[0] + ". Verify caller propagation with a fake.")
                                 if thrown else "Error propagation unverified.")
    elif (section == "endpoints.responses" and rejection
          and item.matching_rule_id == "RULE-RESP-CALLER-UNVERIFIED"
          and rejection.status_codes[0] in req.metadata.get("status_codes", [])):
        code = rejection.status_codes[0]
        item.code_evidence.extend(rejection.evidence)
        item.matching_rule_id = "RULE-RESP-RETURN-GUARD"
        item.explanation = (
            f"{rejection.handler_symbol} returns false on non-{code} responses."
        )
        if rejection.checked_json_fields:
            item.explanation += (
                f" HTTP {code} guard checks JSON fields "
                + ", ".join(rejection.checked_json_fields) + "."
            )
        item.recommended_next_action = (
            f"Preserve the HTTP {code} guard. Test success and rejection with HTTP fakes "
            "and verify the resulting saved state."
        )
        item.uncertainty_notes = ["Static checks do not establish runtime state transitions."]
        item.risk_or_impact = "The caller must preserve state on a rejected response."
    elif (section == "endpoints.responses"
          and item.matching_rule_id == "RULE-RESP-CALLER-UNVERIFIED"):
        checks = {r.handler_symbol for r in cap.responses_and_errors
                  if r.upstream_client_symbol == client.caller_symbol and r.status_codes}
        callers = {ref.symbol_name for ref in client.invocation_evidence}
        if len(checks) != 1 or not checks <= callers:
            return
        codes = {code for r in cap.responses_and_errors
                 if r.upstream_client_symbol == client.caller_symbol for code in r.status_codes}
        expected = set(item.service_spec_fact.details_json.get("status_codes", []))
        if not codes < expected or not codes:
            return
        item.status = "partially_implemented"
        item.matching_rule_id = "RULE-RESP-TYPED-GUARDS"
        item.explanation = (
            f"{next(iter(checks))} compares HTTP {', '.join(sorted(codes))}. "
            f"No distinct comparison verified for {', '.join(sorted(expected - codes))}. "
            "A status guard does not prove body handling."
        )
        item.recommended_next_action = item.explanation + " Preserve guards and test each outcome."
    elif section == "endpoints.request" and flow.payload_complete:
        schemas = req.metadata.get("body_schemas", [])
        if len(schemas) != 1 or not isinstance(schemas[0], dict):
            return
        absent = _nested_required_payload_paths(schemas[0]) - set(flow.payload_sources)
        if absent:
            item.explanation += " Missing nested mappings: " + ", ".join(sorted(absent)) + "."
            item.recommended_next_action += " Include " + ", ".join(sorted(absent)) + "."
        required = set(req.metadata.get("required_fields", []))
        if (local_guards and not absent and not flow.uncertainty
                and item.matching_rule_id == "RULE-REQ-MAPPED-ONLY"
                and required == set(flow.payload_sources) == set(client.payload_fields)
                and _simple_string_body(schemas[0], required)
                and required <= {g.path for g in flow.payload_guards
                                 if g.rule == "nonblank_string"}):
            item.status = "already_implemented"
            item.matching_rule_id = "RULE-REQ-TYPED-NONBLANK"
            item.confidence = "documented"
            item.explanation = (
                f"{client.caller_symbol} rejects blank string input before mapping "
                f"{', '.join(sorted(required))} to the outgoing body."
            )
            item.recommended_next_action = "Preserve the guard. Test blank input sends no request."
            item.uncertainty_notes = []
            item.risk_level = "low"
            item.risk_or_impact = "The required request body is statically accounted for."
            item.code_evidence.extend(client.payload_evidence)
        callers = {ev.symbol_name for ev in client.invocation_evidence}
        for validator in cap.validation_rules:
            if (validator.target_symbol in callers and validator.evidence and required
                    and item.matching_rule_id == "RULE-REQ-MAPPED-ONLY"
                    and not absent and required <= set(client.payload_fields)
                    and all("required" in validator.rules_by_field.get(key, [])
                            for key in required)):
                item.status = "requires_investigation"
                item.matching_rule_id = "RULE-REQ-CALLER-GUARD"
                item.explanation = (
                    f"{validator.target_symbol} validates {', '.join(sorted(required))}. "
                    f"{client.caller_symbol} already sends the field(s)."
                )
                item.recommended_next_action = (
                    f"{method} {path}: trace the validated values through the service. "
                    "Reject invalid input before sending. Avoid duplicating existing guards."
                )
                item.code_evidence.extend(validator.evidence)
                break
    elif section == "endpoints" and item.matching_rule_id == "RULE-EP-DYNAMIC-OR-STUB":
        item.explanation = (
            f"{client.caller_symbol} sends {method} {client.target_url_or_expr}. "
            "The route shape matches. Runtime ID substitution is unverified."
        )
        item.recommended_next_action = "Capture the concrete request and check the encoded ID."
    elif section == "endpoints.parameters" and req.metadata.get("location") == "path":
        item.explanation = (
            f"{client.caller_symbol} uses {client.target_url_or_expr}. "
            "Verify the ID source, non-empty guard and path encoding."
        )
        item.recommended_next_action = item.explanation
    else:
        return
    item.code_evidence, item.evidence_refs = _combine_evidence_refs(
        item.doc_evidence, item.code_evidence + client.evidence + client.invocation_evidence
    )
    if ids[i] not in {m.capability_id for m in item.matched_capabilities}:
        item.matched_capabilities.append(MatchedCapabilityRef(
            capability_id=ids[i], capability_section="external_http_clients",
            symbol_or_path=client.caller_symbol or path,
            match_signals=["outbound_http_request_target"],
            confidence=client.confidence, implementation_status=client.implementation_status,
        ))


def _separate_operation(
    item: GapItem, ep: EndpointSpec | None, cap: CapabilityMap,
) -> None:
    if not ep or not item.doc_evidence:
        return
    verified = [op for op in item.outbound_operations if op.mapping == "verified"]
    if len(verified) != 1 or len(item.outbound_operations) != 1:
        return
    call = verified[0]
    if item.service_spec_fact.spec_section == "endpoints.parameters":
        params = [p for p in ep.parameters if p.location == "path" and p.required]
        if (len(params) != 1 or item.service_spec_fact.details_json.get("location") != "path"
                or item.service_spec_fact.details_json.get("name") != params[0].name
                or item.matching_rule_id != "RULE-COVERAGE-INVESTIGATE"):
            return
        schema = params[0].schema_def
        client = next(
            (c for c in cap.external_http_clients if c.call_site_id == call.call_site_id), None
        )
        flow = client.outbound_flow if client else None
        if (not flow or not flow.encoded_segment or not flow.segment_guard
                or not call.invocation_sources or schema.get("type") != "string"
                or schema.get("minLength", 0) not in (0, 1)
                or set(schema) - {"type", "minLength", "description", "title"}):
            return
        item.status = "already_implemented"
        item.matching_rule_id = "RULE-PATH-ENCODED-NONBLANK"
        item.explanation = (
            f"{call.call_source.symbol_name} rejects blank input at line "
            f"{flow.segment_guard.line_start} and encodes the {params[0].name} segment "
            f"at line {flow.encoded_segment.line_start}. Runtime ID validity is unverified."
        )
        item.uncertainty_notes = []
        item.risk_level = "low"
        item.risk_or_impact = "The local guard does not verify that the remote ID exists."
        item.recommended_next_action = "Preserve the guard. Test blank and slash-containing IDs."
        return
    if item.matching_rule_id in {"RULE-EP-EXTEND-HEADERS", "RULE-EP-DYNAMIC-OR-STUB"}:
        if not any(
            not route.is_dynamic_path and ev in call.invocation_sources
            for route in cap.routes for ev in route.evidence
        ):
            return
        if (not call.invocation_sources or call.http_method != ep.method.upper()
                or not _literal_http_url(call.target or "")
                or not any("http_method_exact" in m.match_signals
                           for m in item.matched_capabilities)):
            return
        if item.matching_rule_id == "RULE-EP-DYNAMIC-OR-STUB" and (
            "{dyn}" not in (call.target or "")
        ):
            return
        if "{dyn}" in (call.target or "") and not any(
            p.location == "path" and p.required for p in ep.parameters
        ):
            return
        item.status = "already_implemented"
        item.matching_rule_id = "RULE-EP-TRANSPORT"
        item.explanation = (
            f"{call.call_source.symbol_name} sends {ep.method.upper()} {call.target}. "
            "Only the HTTP method and route shape are confirmed."
        )
        item.risk_level = "low"
        item.risk_or_impact = "Transport presence does not establish contract compliance."
        item.uncertainty_notes = []
        item.recommended_next_action = (
            "Preserve the operation. Review its headers, parameters and response separately."
        )
    elif item.matching_rule_id == "RULE-RESP-RETURN-GUARD":
        if (len(ep.responses) == 1 and ep.responses[0].status_code == "204"
                and not ep.responses[0].schemas_by_content_type
                and not ep.responses[0].content_types
                and set(item.service_spec_fact.details_json.get("status_codes", [])) == {"204"}):
            item.status = "already_implemented"
            item.confidence = "documented"
            item.risk_level = "low"
            item.explanation += " HTTP 204 has no documented response body."
    elif item.matching_rule_id == "RULE-RESP-TYPED-GUARDS":
        # A status inequality followed by a throw protects the failure path.
        # It is not a reason to implement one branch per documented status.
        successes = [r for r in ep.responses if r.status_code.startswith("2")]
        if len(successes) != 1:
            return
        success = successes[0]
        # A positive success gate is not evidence of a missing failure branch.
        # Require the same response variable and a declared field on that status.
        positive = re.compile(
            r"if\s*\(\s*(\$\w+)->status\(\)\s*===\s*" + re.escape(success.status_code)
            + r"""\s*&&\s*\1->json\(['"](\w+)['"]\)\s*===\s*['"][\w-]+['"]\s*\)\s*\{"""
        )
        required_keys = success.schemas_by_content_type.get("application/json", {}).get(
            "required", []
        )
        if required_keys and any(
            (match := positive.fullmatch(ref.excerpt or ""))
            and set(required_keys) == {match.group(2)}
            and ref.symbol_name in {ev.symbol_name for ev in call.invocation_sources}
            for ref in item.code_evidence
        ):
            item.status = "requires_investigation"
            item.matching_rule_id = "RULE-RESP-VERIFY-GUARD"
            item.recommended_next_action = (
                f"Test HTTP {success.status_code} with each documented state and simulate "
                "failures. Verify persistence before proposing any change."
            )
            item.uncertainty_notes = ["A success comparison does not prove failure handling."]
            return
        guards = [ref for ref in item.code_evidence if re.search(
            r"->status\(\)\s*!==\s*" + re.escape(success.status_code) + r"\b",
            ref.excerpt or "",
        )]
        if len(guards) != 1:
            return
        guard = guards[0]
        text = guard.excerpt or ""
        json_keys = set(re.findall(r"""->json\(['"](\w+)['"]\)""", text))
        schema = success.schemas_by_content_type.get("application/json") or {}
        required = set(schema.get("required", []))
        if json_keys and required - json_keys:
            missing = ", ".join(sorted(required - json_keys))
            item.explanation += f" Success guard does not verify required keys [{missing}]."
            item.recommended_next_action = (
                f"Validate {missing} before accepting HTTP {success.status_code}. "
                "Preserve the existing failure guard."
            )
            return
        item.status = "requires_investigation"
        item.matching_rule_id = "RULE-RESP-VERIFY-GUARD"
        item.recommended_next_action = (
            f"Verify the existing non-{success.status_code} guard in {guard.symbol_name} "
            "with HTTP fakes before proposing edits. Assert failures leave saved state unchanged."
        )
        item.recommended_next_action += " " + " ".join(
            f"HTTP {response.status_code} · {response.description or 'check rejection'}."
            for response in ep.responses if response.status_code.startswith(("4", "5"))
        )
        if success.status_code == "204":
            item.recommended_next_action += " Preserve empty-body success. Never decode HTTP 204."
        item.uncertainty_notes = ["The comparison alone cannot prove persistence behavior."]


def _linked_handles(cap: CapabilityMap) -> dict[tuple[str, int, str], str]:
    """Only reconcile first-pass warnings at the proven dispatch, init and caller."""
    result: dict[tuple[str, int, str], str] = {}
    if not cap.repository_index:
        return result
    for client in cap.external_http_clients:
        if not client.curl_defect or not client.evidence:
            continue
        call = client.evidence[0]
        for site in cap.repository_index.observations:
            if (site.transport == "cURL handle" and len(site.evidence) == 2
                    and site.evidence[0].file_path == call.file_path
                    and site.evidence[0].line_start == call.line_start):
                for ref in site.evidence + client.invocation_evidence:
                    kind = "dynamic_http_target" if ref in site.evidence else "dynamic_route"
                    result[ref.file_path, ref.line_start, kind] = (
                        f"GET {client.target_url_or_expr} via {client.caller_symbol}"
                    )
    return result


def _scope_warnings(
    item: GapItem, cap: CapabilityMap, limits: tuple[str, ...],
    linked: dict[tuple[str, int, str], str] | None = None,
) -> None:
    """Repository uncertainty affects confidence but does not locate a defect."""
    item.uncertainty_notes = [
        n for n in item.uncertainty_notes
        if n not in limits and n != "Static evidence only. Runtime delivery remains unverified."
    ]
    if item.matching_rule_id == "RULE-COVERAGE-INVESTIGATE":
        item.explanation = "No conclusive implementation evidence for this requirement."
        item.risk_or_impact = "An existing implementation may be missed."
        item.recommended_next_action = "Trace the relevant caller before proposing changes."
    if item.status == "optional_unselected":
        return
    sites = {(ref.file_path, ref.line_start) for ref in item.code_evidence
             if ref.line_start == ref.line_end}
    for entry in cap.coverage.unresolved_dynamic_constructs:
        if (entry.file_path, entry.line) in sites:
            note = (f"Requirement evidence at {entry.file_path}:{entry.line} includes an "
                    f"unresolved {entry.kind}. Verify its target before relying on it.")
            resolved = (entry.file_path, entry.line, entry.kind) in (linked or {})
            if resolved or item.matching_rule_id in {
                "RULE-STATIC-DISPATCH", "RULE-STATIC-URL"} and entry.kind in {
                "dynamic_http_target", "dynamic_route",
            }:
                note = (
                    f"Dynamic inputs at {entry.file_path}:{entry.line}. The caller and outbound "
                    "template are linked statically. Verify actual routing and runtime values."
                )
            if note not in item.uncertainty_notes:
                item.uncertainty_notes.append(note)


def _dynamic_notes(
    cap: CapabilityMap, linked: dict[tuple[str, int, str], str] | None = None,
) -> list[str]:
    notes = []
    index = cap.repository_index
    if linked is None:
        linked = _linked_handles(cap)
    for entry in cap.coverage.unresolved_dynamic_constructs:
        if target := linked.get((entry.file_path, entry.line, entry.kind)):
            notes.append(
                f"{entry.file_path}:{entry.line} · {target}. Static route and handle linked. "
                "Verify runtime routing and values. This observation grants no edit authority."
            )
            continue
        owners = [s.name for s in index.symbols if s.path == entry.file_path
                  and s.kind in {"method", "function"} and s.start <= entry.line <= s.end
                  ] if index else []
        owner = owners[0] if len(owners) == 1 else "file scope or unresolved owner"
        if entry.file_path == "public/index.php" and not owners:
            owner = "front controller, file scope"
        affected = sorted({
            f"{c.http_method} {c.target_url_or_expr}" for c in cap.external_http_clients
            for ref in c.evidence + c.invocation_evidence
            if ref.file_path == entry.file_path and ref.symbol_name in owners
        })
        impact = ", ".join(affected) or "No direct link to a mapped operation"
        notes.append(f"{entry.file_path}:{entry.line} · {owner} · {entry.kind}. "
                     f"{entry.reason} {impact}. No edit scope inferred.")
    if index:
        observed = [edge for edge in index.edges if edge.kind == "observed"]
        known = {"status", "json", "validate", "withErrors", "withHeaders", "withToken",
                 "fake", "assertSent", "save", "create"}
        typical = sum(e.target in known for e in observed)
        if observed:
            notes.append(
                f"Of {len(observed)} repository-wide unresolved method sites, {typical} "
                f"have framework-style names. Other sites: {len(observed)-typical}. "
                "Names do not prove receiver identity or missing integration paths."
            )
    return notes


def _qualify_operation(
    req: CanonicalRequirement, item: GapItem, oauth: set[str], uncertain: set[str],
) -> None:
    """Keep transport observations separate from policy and consumer behavior."""
    if req.related_conflicts or item.status == "conflicting_implementation":
        return
    section = req.fact_ref.spec_section
    op = f"{req.metadata.get('method')} {req.metadata.get('raw_path')}"
    schemes = set(req.metadata.get("auth_scheme_names", ()))
    if section == "constraints" and req.metadata.get("category") == "callback":
        explanation = "Callback documented. Handler wiring and delivery guarantees unknown."
        action = (
            "Locate the inbound route and verify authentication and event identity. "
            "Replay duplicate deliveries and assert one committed side effect. "
            "Test rollback and redelivery after failure before proposing edits."
        )
        rule = "RULE-CALLBACK-VERIFY"
    elif ((section == "auth_schemes" and req.fact_ref.fact_key in oauth)
            or (section == "endpoints.auth" and schemes & oauth)):
        explanation = (
            "The contract references OAuth2. A header alone cannot establish token "
            "acquisition, refresh, scope or correct injection on each request."
        )
        action = (
            "Trace the configured grant and scopes. Fake an expired token and verify "
            "refresh and replay safety without exposing credentials."
        )
        rule = "RULE-OAUTH-LIFECYCLE-VERIFY"
    elif item.status == "missing" and (
        (op in uncertain and section in {
            "endpoints.responses", "endpoints.responses.schemas",
            "endpoints.parameters", "endpoints.request",
        })
        or (section == "endpoints.parameters" and not req.metadata.get("required"))
    ):
        if op in uncertain:
            explanation = f"{op} has no verified call path. Absence cannot be inferred here."
            if section == "endpoints.responses":
                codes = req.fact_ref.details_json.get("status_codes", [])
                explanation += " Check the documented outcomes " + ", ".join(map(str, codes)) + "."
            action = "Establish the operation and caller before proposing dependent changes."
        else:
            explanation = "An optional parameter alone does not establish a missing feature."
            action = "Check consumer needs and conditional requirements before implementing."
        rule = "RULE-CONSUMER-VERIFY"
    else:
        return
    item.status = "requires_investigation"
    item.confidence = "unknown"
    item.matching_rule_id = rule
    item.explanation = explanation
    item.recommended_next_action = action
    item.uncertainty_notes.append(explanation)
    item.risk_or_impact = "Preserve existing behavior until the consumer contract is verified."


def _factory_evidence(
    req: CanonicalRequirement,
    item: GapItem,
    cap: CapabilityMap,
    clients: dict[str, ExternalHttpCallCapability],
    cov: _CoverageProfile,
) -> None:
    """Separate request construction from ID validity and success-body guards."""
    if (
        cov.is_incomplete
        or req.related_conflicts
        or not item.doc_evidence
        or item.status == "conflicting_implementation"
    ):
        return
    section = req.fact_ref.spec_section
    method = req.metadata.get("method")
    path = req.metadata.get("norm_path")
    bases = req.metadata.get("base_urls", ())
    if section == "base_urls":
        matches = [
            (key, c)
            for key, c in clients.items()
            if c.factory_flow
            and _matches_literal_base_url(req.fact_ref.fact_key, c.target_url_or_expr or "")
        ]
        if not matches or item.status == "already_implemented":
            return
        matches = matches[:1]
    elif method and path and bases:
        matches = [
            (key, c)
            for key, c in clients.items()
            if c.http_method == method
            and _matches_operation_target(path, c.target_url_or_expr or "", bases)
        ]
    else:
        return
    if len(matches) != 1:
        return
    key, client = matches[0]
    flow = client.factory_flow
    if (
        not flow
        or not client.invocation_evidence
        or client.callable_reachability
        or not client.call_site_id
        or not client.caller_symbol
        or not client.evidence
        or client.confidence != "documented"
    ):
        return
    status: GapStatus = "already_implemented"
    reason = f"{client.caller_symbol} uses {flow.factory.symbol_name}."
    action = "Preserve this mapping. Check actual values with an HTTP fake."
    evidence = [*client.evidence, flow.factory, *client.invocation_evidence, *flow.supporting]
    if section == "base_urls":
        reason += " The shared builder sets the documented base URL."
    elif section == "endpoints":
        reason += f" {method} route structure matches. Runtime substitution is unverified."
    elif section == "endpoints.parameters" and req.metadata.get("location") == "path":
        variables = re.findall(r"\{([^}]+)\}", str(req.metadata.get("raw_path")))
        part = req.fact_ref.fact_key.split()[-1]
        if part not in variables or len(variables) != len(flow.segments):
            return
        var = flow.segments[variables.index(part)]
        reason += f" {part} maps through ${var}. Runtime value and encoding remain unverified."
    elif section == "endpoints.request":
        required = set(req.metadata.get("required_fields", []))
        schemas = req.metadata.get("body_schemas", [])
        if not required or len(schemas) != 1 or _incomplete_contract(schemas[0]):
            return
        props = schemas[0].get("properties", {})
        if (
            not isinstance(props, dict)
            or not required <= set(client.payload_fields)
            or not all(
                isinstance(props.get(k), dict) and props[k].get("type") == "string"
                and set(props[k]) <= {"type", "description", "example", "title"}
                for k in required
            )
            or not required.intersection(flow.validated_fields)
        ):
            return
        reason += " Mapped required fields: " + ", ".join(sorted(required)) + "."
        reason += " Caller validation observed for " + ", ".join(flow.validated_fields) + "."
        action = (
            "Preserve existing checks. Test alternate callers and model-derived values separately."
        )
    elif section == "endpoints.responses.schemas" and flow.error_sources:
        details = req.fact_ref.details_json
        code = str(details.get("status_code"))
        schema = details.get("schema", {})
        if (
            not isinstance(schema, dict)
            or "message" not in details.get("fields", [])
            or set(schema.get("required", [])) - {"message", "errors", "documentation_url"}
        ):
            return
        if not re.fullmatch("[45][0-9]{2}", code):
            return
        evidence.extend(flow.error_sources)
        reason += (
            f" throw() propagates HTTP {code} to a shared failure path reading status and JSON."
        )
        action = "Test the diagnostic and fallback. Status-specific recovery is unverified."
    elif section == "endpoints.responses":
        codes = [
            str(c)
            for c in req.fact_ref.details_json.get("status_codes", [])
            if str(c).startswith("2")
        ]
        if len(codes) != 1 or not client.json_response_evidence:
            return
        status = "partially_implemented"
        reason += (
            f" throw()->json() decodes without enforcing HTTP {codes[0]} or the success shape."
        )
        action = (
            f"Require HTTP {codes[0]} in {client.caller_symbol.split('::')[-1]} and "
            "validate required response fields before returning. "
            "Preserve the existing error path. Fake an unexpected success status and malformed "
            "JSON and verify no success or state change."
        )
    else:
        return
    item.status = status
    item.matching_rule_id = "RULE-REQUEST-FACTORY"
    item.explanation = reason
    item.recommended_next_action = action
    item.risk_or_impact = "Verify runtime values and downstream behavior with isolated HTTP tests."
    item.confidence = "inferred"
    item.uncertainty_notes = ["Static construction only. Runtime values are unverified."]
    item.code_evidence, item.evidence_refs = _combine_evidence_refs(item.doc_evidence, evidence)
    item.matched_capabilities = [
        MatchedCapabilityRef(
            capability_id=key,
            capability_section="external_http_clients",
            symbol_or_path=client.caller_symbol,
            match_signals=["outbound_http_request_target", "http_method_exact"],
            confidence=client.confidence,
            implementation_status=client.implementation_status,
        )
    ]


def _review_integrity(
    req: CanonicalRequirement, item: GapItem, clients: dict[str, ExternalHttpCallCapability],
    conflicts: set[str], cov: _CoverageProfile,
) -> None:
    """Separate definite omissions from unverified structure, including mixed call sites."""
    operation = f"{req.metadata.get('method')} {req.metadata.get('raw_path')}"
    problem = ""
    if operation in conflicts:
        problem = "Source documents disagree on this operation. Reconcile the competing contracts."
    elif not item.doc_evidence and item.status != "undetermined":
        problem = "No document reference supports this requirement. Locate its source."
    elif cov.is_incomplete and item.status == "missing":
        problem = "Incomplete repository analysis cannot establish absence. Inspect skipped files."
    elif req.fact_ref.spec_section == "endpoints.request":
        schemas = req.metadata.get("body_schemas", [])
        calls = [clients[m.capability_id] for m in item.matched_capabilities
                 if m.capability_id in clients]
        if len(schemas)!=1 or _incomplete_contract(schemas[0]):
            problem = "Resolve the request schema alternatives or recursive references first."
        elif calls:
            required = set(req.metadata.get("required_fields", []))
            shapes = [set(c.payload_fields) for c in calls]
            missing = required - shapes[0].intersection(*shapes[1:])
            unverified = any(
                c.outbound_flow and c.outbound_flow.payload_complete is False for c in calls
            )
            if not required:
                problem = "No mandatory body keys established. Verify optional mapping needs."
                if len(calls) == 1 and (factory := calls[0].factory_flow):
                    props = schemas[0].get("properties") or {}
                    filtered = [k for k in factory.filtered_fields if isinstance(props, dict)
                                and isinstance(props.get(k), dict)
                                and props[k].get("type") == "string"]
                    if filtered:
                        problem = (
                            f"{operation} · Trace {', '.join(filtered)} into "
                            f"{calls[0].caller_symbol}. A caller uses filter() without a callback. "
                            'Test whether "0" is lost before serialization. Confirm conditional '
                            "requirements before changing optional fields."
                        )
                        item.code_evidence, item.evidence_refs = _combine_evidence_refs(
                            item.doc_evidence, item.code_evidence + factory.supporting
                        )
            elif missing and unverified:
                problem = "Request shape is incomplete. Trace dynamic keys before claiming absence."
            elif missing and any(missing & shape for shape in shapes):
                problem = "Call sites disagree. Identify the branch missing each field."
            elif missing and not any(shapes) and all(
                c.outbound_flow and c.outbound_flow.payload_complete is True for c in calls
            ):
                problem = (
                    "The request body is empty. Verify the input source for "
                    + ", ".join(sorted(missing))
                    + " on this operation before mapping. Other requests are not evidence."
                )
            elif missing and item.status=="partially_implemented" and len(calls)==1:
                client = calls[0]
                if client.caller_symbol:
                    item.explanation += f" {client.caller_symbol} sends {operation}."
                props = schemas[0].get("properties", {})
                for key in sorted(missing):
                    choices = props.get(key, {}).get("enum")
                    if isinstance(choices,list) and 0 < len(choices) <= 12 and all(
                        isinstance(v,str) and re.fullmatch(r"[\w -]{1,40}",v) for v in choices
                    ):
                        item.explanation += f" {key} permits {', '.join(choices)}."
            elif item.status=="already_implemented" and (
                unverified or _nested_required_payload_paths(schemas[0])
                - set[str].intersection(*(set(c.outbound_flow.payload_sources)
                                     if c.outbound_flow else set() for c in calls))
            ):
                problem = "Nested or dynamic fields remain unverified. Inspect the serialized body."
    if problem:
        item.status = "requires_investigation"
        item.confidence = "unknown"
        item.matching_rule_id = "RULE-EVIDENCE-INCOMPLETE"
        item.explanation = problem
        item.recommended_next_action = problem
        item.risk_or_impact = "An unsupported change could break existing provider behavior."
        item.uncertainty_notes.append(problem)


def _match_endpoint_request(
    req: CanonicalRequirement,
    cap: CapabilityMap,
    cap_idx: IndexedCapabilities,
    cov: _CoverageProfile,
) -> GapItem:
    req_method = str(req.metadata.get("method") or "").upper()
    norm_path = str(req.metadata.get("norm_path") or "/")
    expected_fields = [str(f) for f in req.metadata.get("all_fields", [])]
    required_fields = [str(f) for f in req.metadata.get("required_fields", [])]
    route_hits, http_hits = _collect_route_candidates(norm_path, cap, req.metadata["base_urls"])
    method_routes = [(i, r) for i, r, _ in route_hits if r.method.upper() in {req_method, "ANY"}]
    method_http = [(i, h) for i, h, _ in http_hits if (h.http_method or "").upper() == req_method]
    is_inbound_webhook = _is_inbound_webhook_endpoint(norm_path)

    matched_refs: list[MatchedCapabilityRef] = []
    code_ev: list[CodeEvidenceRef] = []
    observed_fields: set[str] = set()
    handler_syms: set[str] = set()
    validated_calls = 0
    linked_validations: set[int] = set()
    shapes: list[set[str]] = []
    observed_guards: set[tuple[str, str]] = set()

    for i, r in method_routes if is_inbound_webhook or not method_http else []:
        matched_refs.append(
            MatchedCapabilityRef(
                capability_id=cap_idx.route_ids[i],
                capability_section="routes",
                symbol_or_path=f"{r.method} {r.path}",
                implementation_status=r.implementation_status,
                confidence=r.confidence,
                match_signals=["route_request_params"],
            )
        )
        observed_fields.update(r.request_params)
        handler_syms.update(_route_handler_symbols(cap, r))
        code_ev.extend(r.evidence)
    for i, h in method_http:
        matched_refs.append(
            MatchedCapabilityRef(
                capability_id=cap_idx.http_client_ids[i],
                capability_section="external_http_clients",
                symbol_or_path=f"{h.http_method or req_method} {h.target_url_or_expr}",
                implementation_status=h.implementation_status,
                confidence=h.confidence,
                match_signals=["outbound_http_request_target"],
            )
        )
        observed_fields.update(h.payload_fields)
        shapes.append(set(h.outbound_flow.payload_sources) if h.outbound_flow else set())
        if h.outbound_flow:
            observed_guards.update(
                (guard.path, guard.rule) for guard in h.outbound_flow.payload_guards
            )
        if links := _request_validation_links(req, h, cap):
            validated_calls += 1
            linked_validations.update(links)
        code_ev.extend(h.payload_evidence)
        code_ev.extend(h.evidence)

    for idx, val in enumerate(cap.validation_rules):
        tsym = (val.target_symbol or "").lstrip("\\")
        if idx in linked_validations or (
            handler_syms
            and (tsym in handler_syms or any(h.endswith(tsym) for h in handler_syms if tsym))
        ):
            matched_refs.append(
                MatchedCapabilityRef(
                    capability_id=cap_idx.validation_ids[idx],
                    capability_section="validation_rules",
                    symbol_or_path=val.target_symbol or "inline_validation",
                    implementation_status=val.implementation_status,
                    confidence=val.confidence,
                    match_signals=["validation_rules_linked"],
                )
            )
            if is_inbound_webhook:
                observed_fields.update(val.rules_by_field)
            code_ev.extend(val.evidence)

    uncertainty: list[str] = []
    target_set = set(required_fields or expected_fields)
    if not target_set:
        target_set = set(expected_fields)
    covered = target_set & observed_fields
    verified_fields = (
        set.intersection(*(set(h.payload_fields) for _, h in method_http))
        if method_http and any(h.call_site_id for _, h in method_http)
        else observed_fields
    )
    missing_fields = sorted(target_set - verified_fields)
    if observed_guards:
        guards = ", ".join(f"{path} ({rule})" for path, rule in sorted(observed_guards))
        uncertainty.append(
            f"Observed early checks for {guards}. Full schema validation is unverified."
        )
    schemas = req.metadata.get("body_schemas", [])
    if len(schemas) == 1 and isinstance(schemas[0], dict) and any(shapes):
        nested = _nested_required_payload_paths(schemas[0])
        if nested:
            common = set.intersection(*shapes)
            matched_nested = sorted(nested & common)
            unverified = sorted(nested - common)
            if matched_nested:
                uncertainty.append(
                    f"Observed nested request keys [{', '.join(matched_nested)}]. "
                    "Key evidence does not establish value types or constraints."
                )
            if unverified:
                uncertainty.append(
                    f"Nested request keys unverified on some calls [{', '.join(unverified)}]."
                )

    if not method_http and not is_inbound_webhook and _has_unverified_outbound(
        cap, req_method, norm_path, req.metadata["base_urls"]
    ):
        status, conf, rule_id = (
            "requires_investigation", "inferred", "RULE-REQ-CALL-PATH-UNVERIFIED"
        )
        explanation = "The candidate request has an unverified entry or branch."
        risk_level = "medium"
        risk_impact = "Payload transmission to the provider is unverified."
        next_action = "Verify the call path before assessing request mapping."
    elif method_routes and not method_http and not is_inbound_webhook:
        status, conf, explanation, risk_impact, risk_level, next_action, rule_id = (
            _absent_classification(
                cov,
                category_label=f"outbound request payload for {req_method} {norm_path}",
                uncertainty=uncertainty,
                missing_rule="RULE-REQ-INCOMING-ONLY",
                missing_action=f"Implement outbound payload mapping for {req_method} {norm_path}.",
                risk_level="medium",
            )
        )
        explanation += " The matching incoming handler does not supply outbound request evidence."
    elif matched_refs and target_set and not missing_fields:
        if method_http and validated_calls != len(method_http):
            status, conf, rule_id = "partially_implemented", "inferred", "RULE-REQ-MAPPED-ONLY"
            explanation = (
                f"Observed outbound payload fields [{', '.join(sorted(target_set))}]. "
                "Applicable request body validation was not verified on every matching call."
            )
            uncertainty.append(
                "Payload field names alone do not verify requiredness or type checks."
            )
            risk_level = "medium"
            risk_impact = "The provider may reject missing or incorrectly typed values."
            next_action = (
                f"Verify required fields and types before sending {req_method} {norm_path}."
            )
        else:
            status = "already_implemented"
            conf = "documented"
            rule_id = "RULE-REQ-FIELDS-MATCH"
            explanation = (
                f"All required request fields ({', '.join(sorted(target_set))}) "
                "are validated/mapped."
            )
            risk_level = "low"
            risk_impact = "Request payload validation matches documented fields."
            next_action = "No additional request field mapping needed."
    elif matched_refs and (covered or observed_fields):
        status = "partially_implemented"
        conf = "documented"
        rule_id = "RULE-REQ-PARTIAL-VALIDATION"
        explanation = (
            f"Observed fields [{', '.join(sorted(observed_fields))}], "
            f"missing documented fields [{', '.join(missing_fields)}]."
        )
        risk_level = "medium"
        risk_impact = "The provider may reject requests with missing or invalid payload fields."
        next_action = (
            f"Map the missing fields: {', '.join(missing_fields)}. "
            "Verify existing input validation before adding new guards."
        )
    elif matched_refs:
        status = (
            "requires_investigation"
            if any(h.call_site_id for _, h in method_http) else "partially_implemented"
        )
        conf = "inferred"
        rule_id = "RULE-REQ-NO-VALIDATION-SEEN"
        explanation = (
            f"No request-specific mapping was verified for [{', '.join(sorted(target_set))}]."
        )
        risk_level = "medium"
        risk_impact = "Missing input validation risks malformed outbound or inbound payloads."
        next_action = f"Implement explicit validation rules for {', '.join(sorted(target_set))}."
    else:
        (
            status,
            conf,
            explanation,
            risk_impact,
            risk_level,
            next_action,
            rule_id,
        ) = _absent_classification(
            cov,
            category_label=f"request payload for {req_method} {norm_path}",
            uncertainty=uncertainty,
            missing_rule="RULE-REQ-MISSING",
            missing_action=(
                f"Implement request validation & DTO mapping for {req_method} {norm_path}."
            ),
            risk_level="medium",
        )

    dedup_code, unified_ev = _combine_evidence_refs(req.doc_evidence, code_ev)
    return GapItem(
        requirement_id=req.requirement_id,
        requirement_description=req.requirement_description,
        category=req.category,
        service_spec_fact=req.fact_ref,
        doc_evidence=req.doc_evidence,
        matched_capabilities=matched_refs,
        code_evidence=dedup_code,
        evidence_refs=unified_ev,
        status=status,
        confidence=conf,
        explanation=explanation,
        risk_level=risk_level,
        risk_or_impact=risk_impact,
        recommended_next_action=next_action,
        uncertainty_notes=list(dict.fromkeys(uncertainty)),
        matching_rule_id=rule_id,
    )


def _match_endpoint_response(
    req: CanonicalRequirement,
    cap: CapabilityMap,
    cap_idx: IndexedCapabilities,
    cov: _CoverageProfile,
    rules_version: str,
) -> GapItem:
    req_method = str(req.metadata.get("method") or "").upper()
    norm_path = str(req.metadata.get("norm_path") or "/")
    expected_codes = {str(c) for c in req.metadata.get("status_codes", [])}
    route_hits, http_hits = _collect_route_candidates(norm_path, cap, req.metadata["base_urls"])
    method_routes = [(i, r) for i, r, _ in route_hits if r.method.upper() in {req_method, "ANY"}]
    method_http = [(i, h) for i, h, _ in http_hits if (h.http_method or "").upper() == req_method]
    is_inbound_webhook = _is_inbound_webhook_endpoint(norm_path)

    matched_refs: list[MatchedCapabilityRef] = []
    code_ev: list[CodeEvidenceRef] = []
    observed_codes: set[str] = set()
    upstream_checks: set[str] = set()
    upstream_proxy = False
    handler_syms: set[str] = set()

    for i, r in method_routes if is_inbound_webhook or not method_http else []:
        matched_refs.append(
            MatchedCapabilityRef(
                capability_id=cap_idx.route_ids[i],
                capability_section="routes",
                symbol_or_path=f"{r.method} {r.path}",
                implementation_status=r.implementation_status,
                confidence=r.confidence,
                match_signals=["route_response_statuses"],
            )
        )
        observed_codes.update(r.response_statuses)
        handler_syms.update(_route_handler_symbols(cap, r))
        code_ev.extend(r.evidence)

    for i, client in method_http:
        matched_refs.append(
            MatchedCapabilityRef(
                capability_id=cap_idx.http_client_ids[i],
                capability_section="external_http_clients",
                symbol_or_path=client.caller_symbol or norm_path,
                implementation_status=client.implementation_status,
                confidence=client.confidence,
                match_signals=[
                    "outbound_json_decode"
                    if client.json_response_evidence
                    else "outbound_http_request_target"
                ],
            )
        )
        code_ev.extend(client.evidence + client.json_response_evidence)
    for idx, resp in enumerate(cap.responses_and_errors):
        hs = (resp.handler_symbol or "").lstrip("\\")
        if resp.upstream_client_symbol:
            if any(
                (client.caller_symbol or "").lstrip("\\").casefold()
                == resp.upstream_client_symbol.lstrip("\\").casefold()
                for _, client in method_http
            ):
                matched_refs.append(
                    MatchedCapabilityRef(
                        capability_id=cap_idx.response_ids[idx],
                        capability_section="responses_and_errors",
                        symbol_or_path=hs,
                        implementation_status=resp.implementation_status,
                        confidence=resp.confidence,
                        match_signals=[
                            "upstream_status_comparison"
                            if resp.status_codes
                            else "upstream_status_proxy"
                        ],
                    )
                )
                upstream_checks.update(resp.status_codes)
                upstream_proxy |= not resp.status_codes
                code_ev.extend(resp.evidence)
            # A comparison does not prove that the code handles or emits the status.
            continue
        if handler_syms and (hs in handler_syms or any(h.endswith(hs) for h in handler_syms if hs)):
            matched_refs.append(
                MatchedCapabilityRef(
                    capability_id=cap_idx.response_ids[idx],
                    capability_section="responses_and_errors",
                    symbol_or_path=resp.handler_symbol or "response",
                    implementation_status=resp.implementation_status,
                    confidence=resp.confidence,
                    match_signals=["response_error_linked"],
                )
            )
            observed_codes.update(resp.status_codes)
            code_ev.extend(resp.evidence)

    uncertainty: list[str] = []
    matched_codes = expected_codes & observed_codes
    missing_codes = sorted(expected_codes - observed_codes)
    unexpected_success_codes = {c for c in observed_codes if c.startswith("2")} - expected_codes
    expected_success_codes = {c for c in expected_codes if c.startswith("2")}

    if method_routes and not method_http and not is_inbound_webhook:
        status, conf, explanation, risk_impact, risk_level, next_action, rule_id = (
            _absent_classification(
                cov,
                category_label=f"outbound response handling for {req_method} {norm_path}",
                uncertainty=uncertainty,
                missing_rule="RULE-RESP-INCOMING-ONLY",
                missing_action=f"Handle upstream responses for {req_method} {norm_path}.",
                risk_level="medium",
            )
        )
        explanation += " Local response status codes are not evidence of upstream handling."
    elif matched_refs and expected_codes and not missing_codes:
        status = "already_implemented"
        conf = "documented"
        rule_id = "RULE-RESP-EXACT-MATCH"
        explanation = (
            f"Response status codes [{', '.join(sorted(expected_codes))}] matched in handler."
        )
        risk_level = "low"
        risk_impact = "Response handling aligns with specification."
        next_action = "No response status changes required."
    elif (
        matched_refs
        and observed_codes
        and expected_success_codes
        and unexpected_success_codes
        and not (expected_success_codes & observed_codes)
    ):
        status = "conflicting_implementation"
        conf = "documented"
        rule_id = "RULE-RESP-STATUS-CONFLICT"
        explanation = (
            f"Documented success status(es) {sorted(expected_success_codes)} conflict with "
            f"observed PHP status(es) {sorted(observed_codes)}."
        )
        risk_level = "medium"
        risk_impact = "Mismatched HTTP status codes violate API contract expectations."
        next_action = f"Align PHP handler status codes to {', '.join(sorted(expected_codes))}."
    elif matched_refs and matched_codes:
        status = "partially_implemented"
        conf = "documented"
        rule_id = "RULE-RESP-PARTIAL"
        explanation = (
            f"Matched statuses [{', '.join(sorted(matched_codes))}], "
            f"missing documented [{', '.join(missing_codes)}]."
        )
        risk_level = "medium"
        risk_impact = "Missing error or success status handling leaves edge cases unhandled."
        next_action = f"Add response/exception handling for: {', '.join(missing_codes)}."
    elif method_http and not method_routes and matched_refs and not observed_codes and (
        rules_version in {
            "gap-rules-1.11", "gap-rules-1.12", "gap-rules-1.13", "gap-rules-1.14",
            "gap-rules-1.15", "gap-rules-1.16"
        } or (
            rules_version == "gap-rules-1.10"
            and not (upstream_checks or upstream_proxy or any(
                h.json_response_evidence for _, h in method_http
            ))
        )
    ):
        status = "requires_investigation"
        conf = "inferred"
        rule_id = "RULE-RESP-CALLER-UNVERIFIED"
        explanation = (
            f"The outbound call is verified, but the analyzer could not link a caller "
            f"to handling of documented HTTP statuses {', '.join(sorted(expected_codes))}."
        )
        if upstream_checks:
            explanation = (
                "The downstream caller compares the upstream status against "
                f"{', '.join(sorted(upstream_checks))}. The complete behavior for HTTP "
                f"{', '.join(sorted(expected_codes))} still requires verification."
            )
        elif upstream_proxy:
            explanation = "The downstream caller forwards the upstream status. Verify its behavior."
        risk_level = "medium"
        risk_impact = "The caller may already handle the provider response."
        next_action = (
            f"Trace the caller for {req_method} {norm_path} "
            "and verify the response with HTTP fakes."
        )
    elif matched_refs:
        status = "partially_implemented"
        conf = "inferred"
        rule_id = "RULE-RESP-UNOBSERVED"
        explanation = (
            f"Endpoint exists but documented statuses {sorted(expected_codes)} "
            "were not explicitly seen."
        )
        risk_level = "medium"
        risk_impact = "Response serialization/error mapping could not be confirmed statically."
        next_action = f"Verify and handle response codes: {', '.join(sorted(expected_codes))}."
        if upstream_checks:
            explanation = (
                "The downstream caller compares the upstream status against "
                f"{', '.join(sorted(upstream_checks))}. Handling of documented statuses "
                f"{', '.join(sorted(expected_codes))} is not established."
            )
            next_action = (
                f"Align upstream status handling in the caller for {req_method} {norm_path}."
            )
        elif upstream_proxy:
            explanation = (
                "The downstream caller explicitly forwards the upstream status. "
                "Contract-specific response behavior still requires verification."
            )
            next_action = f"Verify response behavior in the caller for {req_method} {norm_path}."
        elif any(h.json_response_evidence for _, h in method_http):
            explanation = (
                "The client decodes the JSON response. "
                f"Verify handling of HTTP {', '.join(sorted(expected_codes))}."
            )
    else:
        (
            status,
            conf,
            explanation,
            risk_impact,
            risk_level,
            next_action,
            rule_id,
        ) = _absent_classification(
            cov,
            category_label=f"response handling for {req_method} {norm_path}",
            uncertainty=uncertainty,
            missing_rule="RULE-RESP-MISSING",
            missing_action=f"Implement response and error handling for {req_method} {norm_path}.",
            risk_level="medium",
        )

    unspecified = req.metadata.get("unspecified_bodies", [])
    if unspecified:
        explanation += f" Response body format unspecified for HTTP {', '.join(unspecified)}."
    unspecified_schemas = req.metadata.get("unspecified_schemas", [])
    if unspecified_schemas:
        explanation += f" Error body schema unspecified for HTTP {', '.join(unspecified_schemas)}."

    dedup_code, unified_ev = _combine_evidence_refs(req.doc_evidence, code_ev)
    return GapItem(
        requirement_id=req.requirement_id,
        requirement_description=req.requirement_description,
        category=req.category,
        service_spec_fact=req.fact_ref,
        doc_evidence=req.doc_evidence,
        matched_capabilities=matched_refs,
        code_evidence=dedup_code,
        evidence_refs=unified_ev,
        status=status,
        confidence=conf,
        explanation=explanation,
        risk_level=risk_level,
        risk_or_impact=risk_impact,
        recommended_next_action=next_action,
        uncertainty_notes=list(dict.fromkeys(uncertainty)),
        matching_rule_id=rule_id,
    )


def _match_authentication(
    req: CanonicalRequirement,
    cap: CapabilityMap,
    cap_idx: IndexedCapabilities,
    cov: _CoverageProfile,
) -> GapItem:
    uncertainty: list[str] = [f"Documentation conflict: {c.summary}" for c in req.related_conflicts]
    matched_refs: list[MatchedCapabilityRef] = []
    code_ev: list[CodeEvidenceRef] = []

    if req.fact_ref.spec_section == "endpoints.auth":
        req_method = str(req.metadata.get("method") or "").upper()
        norm_path = str(req.metadata.get("norm_path") or "/")
        is_inbound_webhook = _is_inbound_webhook_endpoint(norm_path)
        route_hits, http_hits = _collect_route_candidates(norm_path, cap, req.metadata["base_urls"])
        method_routes = [
            (i, r) for i, r, _ in route_hits if r.method.upper() in {req_method, "ANY"}
        ]
        guarded = [(i, r) for i, r in method_routes if r.auth_guards or r.middleware]
        client_auth = [
            (i, h)
            for i, h, _ in http_hits
            if (h.http_method or "").upper() == req_method
            and (
                h.bearer_token
                or "authorization: bearer" in {hint.lower() for hint in h.auth_header_hints}
                or (
                    req.metadata.get("requires_bearer")
                    and any(
                        re.search(
                            r"\bauthorization\s*[:=]>?\s*['\"]?bearer\b", ev.excerpt or "", re.I
                        )
                        for ev in h.evidence
                    )
                )
                or (not req.metadata.get("requires_bearer") and h.auth_header_hints)
            )
        ]
        has_correct_method = any(
            (h.http_method or "").upper() == req_method for _, h, _ in http_hits
        )
        wrong_method_bearer = [
            (i, h)
            for i, h, _ in http_hits
            if not is_inbound_webhook
            and not has_correct_method
            and req.metadata.get("requires_bearer")
            and h.http_method
            and h.bearer_token
            and h.confidence == "documented"
            and h.implementation_status == "explicitly_implemented"
        ]
        for i, r in guarded:
            matched_refs.append(
                MatchedCapabilityRef(
                    capability_id=cap_idx.route_ids[i],
                    capability_section="routes",
                    symbol_or_path=f"{r.method} {r.path}",
                    implementation_status=r.implementation_status,
                    confidence=r.confidence,
                    match_signals=[
                        "route_auth_guard_attached"
                        if is_inbound_webhook
                        else "incoming_route_auth_only"
                    ],
                )
            )
            code_ev.extend(r.evidence)
        for i, h in client_auth:
            matched_refs.append(
                MatchedCapabilityRef(
                    capability_id=cap_idx.http_client_ids[i],
                    capability_section="external_http_clients",
                    symbol_or_path=f"{h.http_method or 'HTTP'} {h.target_url_or_expr}",
                    implementation_status=h.implementation_status,
                    confidence=h.confidence,
                    match_signals=["outbound_auth_header_hint"],
                )
            )
            code_ev.extend(h.evidence)
        if any(c.resolution_status == "unresolved_conflict" for c in req.related_conflicts):
            status: GapStatus = "conflicting_implementation"
            conf: FactConfidence = "documented"
            rule_id = "RULE-AUTH-DOC-CONFLICT"
            explanation = (
                "Endpoint authentication has an unresolved conflict across documentation sources."
            )
            risk_level: RiskLevel = "high"
            risk_impact = "Applying wrong auth scheme rejects valid requests or bypasses security."
            next_action = "Confirm authoritative endpoint auth scheme across sources."
        elif client_auth or (is_inbound_webhook and guarded):
            status = "already_implemented"
            conf = "documented"
            rule_id = "RULE-EPAUTH-MATCH"
            explanation = (
                f"Outbound auth header evidence present on {req_method} {norm_path}."
                if client_auth
                else f"Inbound webhook guard present on {req_method} {norm_path}."
            )
            risk_level = "low"
            risk_impact = "Outbound client or webhook includes authentication hints."
            next_action = "Verify token/credential injection matches documented scheme."
        elif wrong_method_bearer:
            for i, h in wrong_method_bearer:
                matched_refs.append(
                    MatchedCapabilityRef(
                        capability_id=cap_idx.http_client_ids[i],
                        capability_section="external_http_clients",
                        symbol_or_path=f"{h.http_method} {h.target_url_or_expr}",
                        implementation_status=h.implementation_status,
                        confidence=h.confidence,
                        match_signals=["bearer_on_wrong_method"],
                    )
                )
                code_ev.extend(h.evidence)
            status, conf, rule_id = (
                "partially_implemented",
                "documented",
                "RULE-EPAUTH-WRONG-METHOD",
            )
            explanation = (
                f"Bearer authentication is configured on the existing wrong-method call to "
                f"{norm_path}. The documented {req_method} request is absent."
            )
            risk_level = "medium"
            risk_impact = "Correcting the HTTP method must preserve Bearer authentication."
            next_action = (
                "Preserve configured Bearer authentication when correcting "
                f"{req_method} {norm_path}."
            )
        elif guarded and not is_inbound_webhook:
            status = "requires_investigation"
            conf = "inferred"
            rule_id = "RULE-EPAUTH-INCOMING-ONLY"
            uncertainty.append(
                "Incoming Laravel middleware (e.g. auth:sanctum) protects the local route, "
                "not outbound API requests."
            )
            explanation = (
                f"Incoming route {req_method} {norm_path} has route auth middleware, but no "
                "outbound HTTP client authentication header was observed."
            )
            risk_level = "high"
            risk_impact = "Missing outbound auth header causes 401/403 errors from third-party API."
            next_action = (
                f"Verify outbound Authorization/API-Key header wiring for {req_method} {norm_path}."
            )
        elif method_routes or http_hits:
            status = "missing"
            conf = "documented"
            rule_id = "RULE-EPAUTH-MISSING-GUARD"
            explanation = (
                f"Endpoint {req_method} {norm_path} exists but has no outbound auth header hint."
            )
            risk_level = "high"
            risk_impact = (
                "Unauthenticated outbound call violates third-party API security requirements."
            )
            next_action = f"Attach outbound authentication headers to {req_method} {norm_path}."
        else:
            (
                status,
                conf,
                explanation,
                risk_impact,
                risk_level,
                next_action,
                rule_id,
            ) = _absent_classification(
                cov,
                category_label=f"auth on {req_method} {norm_path}",
                uncertainty=uncertainty,
                missing_rule="RULE-EPAUTH-MISSING",
                missing_action=(
                    f"Implement endpoint and auth enforcement for {req_method} {norm_path}."
                ),
                risk_level="high",
            )
    else:
        scheme_type = str(req.metadata.get("scheme_type") or "").lower()
        header_name = str(req.metadata.get("header_or_param_name") or "").lower()
        scheme_kw = str(req.metadata.get("scheme") or "").lower()
        target_kinds = {
            "http": {"bearer", "basic"} if not scheme_kw else {scheme_kw},
            "apikey": {"api_key"},
            "oauth2": {"oauth2"},
            "hmac": {"hmac"},
        }.get(scheme_type, {scheme_type})

        kind_matches: list[tuple[int, AuthMiddlewareCapability]] = []
        other_outbound_auth: list[tuple[int, AuthMiddlewareCapability]] = []
        # Provider projection can be inactive when no call targets this API.
        # A token sent to a different literal service is not a shared credential.
        bases = [b for b in req.metadata.get("base_urls", ()) if _literal_http_url(b)]
        foreign = {
            idx for idx, call in enumerate(cap.external_http_clients)
            if bases and (url := call.target_url_or_expr) and _literal_http_url(url)
            and not any(_matches_literal_base_url(b, url) for b in bases)
        }
        foreign_symbols = {
            (ev.file_path, ev.symbol_name)
            for idx in foreign for ev in cap.external_http_clients[idx].evidence
            if ev.symbol_name
        }
        for idx, am in enumerate(cap.auth_and_middleware):
            if am.kind != "hmac" and am.evidence and all(
                (ev.file_path, ev.symbol_name) in foreign_symbols for ev in am.evidence
            ):
                continue
            # Incoming route middleware (auth:sanctum) and webhook HMAC verification
            # must never satisfy outbound API authentication schemes.
            if am.kind == "hmac":
                if scheme_type != "hmac":
                    continue
            elif _is_inbound_auth_middleware(am):
                continue
            am_text = f"{am.name} {am.header_or_mechanism or ''}".lower()
            if am.kind in target_kinds or (header_name and header_name in am_text):
                kind_matches.append((idx, am))
            elif am.kind != "custom":
                other_outbound_auth.append((idx, am))

        client_header_hits = [
            (idx, h)
            for idx, h in enumerate(cap.external_http_clients)
            if idx not in foreign and not h.callable_reachability and any(
                (header_name and header_name in hint.lower())
                or (scheme_kw and scheme_kw in hint.lower())
                or ("authorization" in hint.lower() and "bearer" in target_kinds)
                for hint in h.auth_header_hints
            )
        ]

        for idx, am in kind_matches:
            matched_refs.append(
                MatchedCapabilityRef(
                    capability_id=cap_idx.auth_ids[idx],
                    capability_section="auth_and_middleware",
                    symbol_or_path=f"{am.kind}:{am.name}",
                    implementation_status=am.implementation_status,
                    confidence=am.confidence,
                    match_signals=["auth_kind_or_header_match"],
                )
            )
            code_ev.extend(am.evidence)
        for idx, h in client_header_hits:
            matched_refs.append(
                MatchedCapabilityRef(
                    capability_id=cap_idx.http_client_ids[idx],
                    capability_section="external_http_clients",
                    symbol_or_path=f"{h.client_library} auth_hints",
                    implementation_status=h.implementation_status,
                    confidence=h.confidence,
                    match_signals=["outbound_client_auth_header"],
                )
            )
            code_ev.extend(h.evidence)

        has_unresolved_doc_conflict = any(
            c.resolution_status == "unresolved_conflict" for c in req.related_conflicts
        )
        if has_unresolved_doc_conflict:
            for idx, am in other_outbound_auth:
                matched_refs.append(
                    MatchedCapabilityRef(
                        capability_id=cap_idx.auth_ids[idx],
                        capability_section="auth_and_middleware",
                        symbol_or_path=f"{am.kind}:{am.name}",
                        implementation_status=am.implementation_status,
                        confidence=am.confidence,
                        match_signals=["conflicting_auth_evidence"],
                    )
                )
                code_ev.extend(am.evidence)
            status = "conflicting_implementation"
            conf = "documented"
            rule_id = "RULE-AUTH-DOC-CONFLICT"
            explanation = "Unresolved authentication scheme conflict across documentation sources."
            risk_level = "critical"
            risk_impact = "Authentication mismatch blocks all protected API calls."
            next_action = "Confirm the canonical authentication scheme with the API provider."
        elif matched_refs:
            exact_explicit = any(
                m.implementation_status == "explicitly_implemented" and m.confidence == "documented"
                for m in matched_refs
            )
            if exact_explicit:
                status = "already_implemented"
                conf = "documented"
                rule_id = "RULE-AUTH-EXACT-MATCH"
                explanation = (
                    f"Verified outbound {req.fact_ref.fact_key} authentication mechanism "
                    "in PHP HTTP client/auth AST."
                )
                risk_level = "low"
                risk_impact = "Authentication pattern matches documented scheme."
                next_action = "Confirm credential injection via environment configuration."
            else:
                status = "partially_implemented"
                conf = "inferred"
                rule_id = "RULE-AUTH-PARTIAL"
                explanation = (
                    "Found partial or inferred outbound auth evidence matching "
                    f"'{req.fact_ref.fact_key}'."
                )
                risk_level = "medium"
                risk_impact = "Auth enforcement or header wiring is only partially confirmed."
                next_action = (
                    f"Complete full middleware/header verification for {req.fact_ref.fact_key}."
                )
        elif other_outbound_auth and not cov.is_incomplete:
            for idx, am in other_outbound_auth:
                matched_refs.append(
                    MatchedCapabilityRef(
                        capability_id=cap_idx.auth_ids[idx],
                        capability_section="auth_and_middleware",
                        symbol_or_path=f"{am.kind}:{am.name}",
                        implementation_status=am.implementation_status,
                        confidence=am.confidence,
                        match_signals=["incompatible_auth_kind"],
                    )
                )
                code_ev.extend(am.evidence)
            status = "conflicting_implementation"
            conf = "documented"
            rule_id = "RULE-AUTH-MISMATCH"
            explanation = (
                f"Required '{req.fact_ref.fact_key}' ({scheme_type}) conflicts with existing PHP "
                "outbound auth implementation(s)."
            )
            risk_level = "high"
            risk_impact = "Incompatible auth scheme will fail API authentication."
            next_action = (
                f"Implement {req.fact_ref.fact_key} auth alongside or replacing legacy auth."
            )
        else:
            (
                status,
                conf,
                explanation,
                risk_impact,
                risk_level,
                next_action,
                rule_id,
            ) = _absent_classification(
                cov,
                category_label=f"authentication scheme '{req.fact_ref.fact_key}'",
                uncertainty=uncertainty,
                missing_rule="RULE-AUTH-MISSING",
                missing_action=(
                    f"Implement {req.fact_ref.fact_key} outbound auth client configuration."
                ),
                risk_level="critical",
            )

    dedup_code, unified_ev = _combine_evidence_refs(req.doc_evidence, code_ev)
    return GapItem(
        requirement_id=req.requirement_id,
        requirement_description=req.requirement_description,
        category=req.category,
        service_spec_fact=req.fact_ref,
        doc_evidence=req.doc_evidence,
        matched_capabilities=matched_refs,
        code_evidence=dedup_code,
        evidence_refs=unified_ev,
        status=status,
        confidence=conf,
        explanation=explanation,
        risk_level=risk_level,
        risk_or_impact=risk_impact,
        recommended_next_action=next_action,
        uncertainty_notes=list(dict.fromkeys(uncertainty)),
        matching_rule_id=rule_id,
    )


def _match_secondary_requirement(
    req: CanonicalRequirement,
    cap: CapabilityMap,
    cap_idx: IndexedCapabilities,
    cov: _CoverageProfile,
) -> GapItem:
    matched_refs: list[MatchedCapabilityRef] = []
    code_ev: list[CodeEvidenceRef] = []
    uncertainty: list[str] = [f"Documentation conflict: {c.summary}" for c in req.related_conflicts]

    if req.fact_ref.spec_section == "unknown_fields":
        uncertainty.append("Specification lacked structured details for this core section.")
        _, unified_ev = _combine_evidence_refs(req.doc_evidence, [])
        return GapItem(
            requirement_id=req.requirement_id,
            requirement_description=req.requirement_description,
            category=req.category,
            service_spec_fact=req.fact_ref,
            doc_evidence=req.doc_evidence,
            matched_capabilities=[],
            code_evidence=[],
            evidence_refs=unified_ev,
            status="undetermined",
            confidence="unknown",
            explanation=req.fact_ref.summary,
            risk_level="high",
            risk_or_impact=(
                "Missing documentation contract prevents verifying or planning implementation."
            ),
            recommended_next_action="Upload complete OpenAPI/Postman API specifications.",
            uncertainty_notes=uncertainty,
            matching_rule_id="RULE-SPEC-UNKNOWN-FIELD",
        )

    status: GapStatus
    conf: FactConfidence
    rule_id: str
    explanation: str
    risk_level: RiskLevel = "medium"
    risk_impact: str
    next_action: str

    if req.category == "configuration" and req.fact_ref.spec_section == "base_urls":
        target_url = str(req.metadata.get("url") or "")
        declared_defaults: list[str] = []
        related_clients = {
            idx
            for method, path in req.metadata.get("endpoint_paths", [])
            for idx, client, _ in _collect_route_candidates(path, cap, req.metadata["base_urls"])[1]
            if client.http_method == method
        }
        linked_config_keys = {
            cap.external_http_clients[idx].target_config_key
            for idx in related_clients
            if cap.external_http_clients[idx].is_dynamic_target
        } - {None}
        for idx, client in enumerate(cap.external_http_clients):
            if client.callable_reachability:
                continue
            target = client.target_url_or_expr or ""
            literal_match = not client.is_dynamic_target and _matches_literal_base_url(
                target_url, target
            )
            dynamic_candidate = client.is_dynamic_target and idx in related_clients
            if literal_match or dynamic_candidate:
                matched_refs.append(
                    MatchedCapabilityRef(
                        capability_id=cap_idx.http_client_ids[idx],
                        capability_section="external_http_clients",
                        symbol_or_path=client.target_url_or_expr,
                        implementation_status=client.implementation_status,
                        confidence=client.confidence,
                        match_signals=[
                            "base_url_literal_match"
                            if literal_match
                            else "base_url_dynamic_endpoint_candidate"
                        ],
                    )
                )
                code_ev.extend(client.evidence)
        for idx, cfg in enumerate(cap.config_references):
            key = cfg.config_key
            if cfg.declared_url_default or not any(
                part in key.lower() for part in ("url", "endpoint", "base", "host")
            ):
                continue
            # Older records can have the key in the target expression itself.
            if any(
                not client.callable_reachability
                and client.is_dynamic_target
                and (
                    any(
                        f"{quote}{key}{quote}" in (client.target_url_or_expr or "")
                        for quote in ("'", '"')
                    )
                    or (
                        client_idx in related_clients
                        and any(
                            access.file_path == call.file_path
                            and access.symbol_name == call.symbol_name
                            and call.line_start <= access.line_start <= call.line_end
                            for access in cfg.evidence
                            for call in client.evidence
                        )
                    )
                )
                for client_idx, client in enumerate(cap.external_http_clients)
            ):
                matched_refs.append(
                    MatchedCapabilityRef(
                        capability_id=cap_idx.config_ids[idx],
                        capability_section="config_references",
                        symbol_or_path=cfg.config_key,
                        implementation_status=cfg.implementation_status,
                        confidence=cfg.confidence,
                        match_signals=["config_base_url_key"],
                    )
                )
                code_ev.extend(cfg.evidence)
        defaults_by_key: dict[str, list[int]] = {}
        for idx, cfg in enumerate(cap.config_references):
            if cfg.config_key in linked_config_keys and cfg.declared_url_default:
                defaults_by_key.setdefault(cfg.config_key, []).append(idx)
        for indexes in defaults_by_key.values():
            if len(indexes) != 1:
                continue
            (idx,) = indexes
            cfg = cap.config_references[idx]
            default = cfg.declared_url_default
            if not default or not cfg.environment_override:
                continue
            matched_refs.append(
                MatchedCapabilityRef(
                    capability_id=cap_idx.config_ids[idx],
                    capability_section="config_references",
                    symbol_or_path=cfg.config_key,
                    implementation_status=cfg.implementation_status,
                    confidence=cfg.confidence,
                    match_signals=["config_declared_url_default"],
                )
            )
            code_ev.extend(cfg.evidence)
            comparison = (
                "matches" if default.rstrip("/") == target_url.rstrip("/") else "differs from"
            )
            declared_defaults.append(
                f"The default '{default}' in {cfg.source_file} {comparison} "
                f"the documented URL. {cfg.environment_override} can override this default."
            )

        has_non_dynamic_literal = any(
            "base_url_literal_match" in m.match_signals for m in matched_refs
        )
        if any(c.resolution_status == "unresolved_conflict" for c in req.related_conflicts):
            status, conf, rule_id = "conflicting_implementation", "documented", "RULE-CFG-CONFLICT"
            explanation = "Multiple conflicting base URLs documented across sources."
            risk_impact = "Connecting to wrong environment URL compromises sandbox/prod isolation."
            next_action = "Confirm active environment base URL configuration."
        elif has_non_dynamic_literal:
            status, conf, rule_id = "already_implemented", "documented", "RULE-CFG-URL-MATCH"
            explanation = (
                f"Matched literal base URL '{req.fact_ref.fact_key}' in outbound HTTP client AST."
            )
            risk_level = "low"
            risk_impact = "Configured base URL aligns with documentation."
            next_action = "Keep the documented origin for this operation."
        elif matched_refs:
            status, conf, rule_id = "partially_implemented", "inferred", "RULE-CFG-KEY-ONLY"
            uncertainty.append(
                "Dynamic config key or sandbox fallback cannot establish the runtime "
                "production URL statically."
            )
            explanation = (
                f"Found a dynamic outbound target or configuration reference without verifying "
                f"'{req.fact_ref.fact_key}'."
            )
            if declared_defaults:
                explanation = " ".join(dict.fromkeys(declared_defaults))
            risk_impact = "Target URL comes from environment/config value unseen statically."
            next_action = f"Confirm runtime config value resolves to '{req.fact_ref.fact_key}'."
        else:
            (
                status,
                conf,
                explanation,
                risk_impact,
                risk_level,
                next_action,
                rule_id,
            ) = _absent_classification(
                cov,
                category_label=f"base URL '{req.fact_ref.fact_key}'",
                uncertainty=uncertainty,
                missing_rule="RULE-CFG-MISSING",
                missing_action=f"Add configuration entry for '{req.fact_ref.fact_key}'.",
                risk_level="medium",
            )

    elif req.fact_ref.spec_section == "required_headers":
        hdr = str(req.metadata.get("header_name") or "").lower()
        base_urls = req.metadata["base_urls"]
        operations = (
            [(req.metadata["method"], req.metadata["norm_path"])]
            if req.metadata.get("method")
            else req.metadata["endpoint_paths"]
        )
        candidates_by_operation = [
            {
                i: h
                for i, h, _ in _collect_route_candidates(path, cap, base_urls)[1]
                if (h.http_method or "").upper() == method
            }
            for method, path in operations
            if not _is_inbound_webhook_endpoint(path)
        ]
        header_clients = {
            i: h for candidates in candidates_by_operation for i, h in candidates.items()
        }
        if not operations:
            bases = [base for base in base_urls if _literal_http_url(base)]
            header_clients = {
                i: h
                for i, h in enumerate(cap.external_http_clients)
                if not h.callable_reachability
                and (not bases or any(
                    _matches_literal_base_url(base, h.target_url_or_expr or "") for base in bases
                ))
            }
        defaults: dict[str, set[str]] = defaultdict(set)
        for config in cap.config_references:
            if config.declared_url_default:
                defaults[config.config_key].add(config.declared_url_default)

        def target_has_origin_evidence(client: ExternalHttpCallCapability) -> bool:
            target = client.target_url_or_expr or ""
            if client.call_site_id:
                return _literal_http_url(target) is not None
            if not base_urls or _literal_http_url(target) is not None:
                return True
            if client.outbound_flow is not None:
                return False
            declared = defaults.get(client.target_config_key or "", set())
            if not target.startswith("{dyn}/") or len(declared) != 1:
                return False
            (default,) = declared
            default_target = default.rstrip("/") + target.removeprefix("{dyn}")
            return any(_matches_literal_base_url(base, default_target) for base in base_urls)

        unresolved_scope = any(
            _has_unverified_outbound(cap, method, path, base_urls)
            for method, path in operations
        )
        full_scope = bool(candidates_by_operation) and not unresolved_scope and all(
            candidates
            and all(
                hdr in {hint.lower() for hint in h.auth_header_hints}
                and h.implementation_status == "explicitly_implemented"
                and h.confidence == "documented"
                and target_has_origin_evidence(h)
                for h in candidates.values()
            )
            for candidates in candidates_by_operation
        )
        for idx, h in sorted(header_clients.items()):
            if hdr in {hint.lower() for hint in h.auth_header_hints}:
                matched_refs.append(
                    MatchedCapabilityRef(
                        capability_id=cap_idx.http_client_ids[idx],
                        capability_section="external_http_clients",
                        symbol_or_path=h.target_url_or_expr or h.client_library,
                        implementation_status=h.implementation_status,
                        confidence=h.confidence,
                        match_signals=["outbound_header_hint_match"],
                    )
                )
                code_ev.extend(h.evidence)
        if matched_refs and "idempotency" in hdr:
            status, conf, rule_id = "partially_implemented", "inferred", "RULE-HDR-TRANSMIT-ONLY"
            uncertainty.append(
                "Header transmission alone does not prove idempotency key generation or "
                "persistence/deduplication guarantees."
            )
            explanation = (
                f"Observed outbound '{req.metadata.get('header_name')}' header transmission; "
                "key generation and persistence guarantees remain unverified."
            )
            risk_level = "medium"
            risk_impact = (
                "Duplicate retries can still occur if key generation or persistence is incomplete."
            )
            next_action = (
                f"Verify '{req.metadata.get('header_name')}' generation, sourcing, and "
                "retry/persistence handling."
            )
        elif matched_refs and full_scope:
            status, conf, rule_id = "already_implemented", "documented", "RULE-HDR-MATCH"
            explanation = (
                f"Observed '{req.metadata.get('header_name')}' on matching outbound calls."
            )
            risk_level = "low"
            risk_impact = "Required header usage observed."
            next_action = "Confirm header propagation on every relevant API call."
            if any(h.is_dynamic_target and h.target_config_key for h in header_clients.values()):
                uncertainty.append(
                    "An environment override can change the configured base URL at runtime."
                )
        elif matched_refs:
            status, conf, rule_id = "partially_implemented", "inferred", "RULE-HDR-PARTIAL-SCOPE"
            explanation = (
                f"Observed '{req.metadata.get('header_name')}' on an outbound call, "
                "but delivery to the documented target on every applicable request is unverified."
            )
            risk_impact = "Some requests may omit the required header or use an unresolved target."
            next_action = "Verify or complete header propagation on the remaining calls."
            if any(h.target_config_key for h in header_clients.values()):
                uncertainty.append(
                    "An environment override can change the configured base URL at runtime."
                )
        else:
            (
                status,
                conf,
                explanation,
                risk_impact,
                risk_level,
                next_action,
                rule_id,
            ) = _absent_classification(
                cov,
                category_label=f"required header '{req.metadata.get('header_name')}'",
                uncertainty=uncertainty,
                missing_rule="RULE-HDR-MISSING",
                missing_action=f"Include and validate header '{req.metadata.get('header_name')}'.",
                risk_level="medium",
            )
            if not header_clients and unresolved_scope:
                status, conf, rule_id = (
                    "requires_investigation", "inferred", "RULE-HDR-CALL-PATH-UNVERIFIED"
                )
                explanation = "The candidate request has an unverified entry or branch."
                next_action = "Verify the call path and header on the actual outbound request."
            name = req.metadata.get("header_name")
            if req.metadata.get("method") and header_clients:
                for client in header_clients.values():
                    code_ev.extend(client.evidence)
                uncertainty.append(f"The matching call does not show '{name}' propagation.")
                if status == "requires_investigation":
                    next_action = (
                        f"Confirm the source and propagation of '{name}' on this operation."
                    )
            elif req.metadata.get("method"):
                wrong_method = [
                    client
                    for _, client, _ in _collect_route_candidates(
                        req.metadata["norm_path"], cap, base_urls
                    )[1]
                    if (client.http_method or "").upper() != req.metadata["method"]
                    and hdr in {hint.lower() for hint in client.auth_header_hints}
                ]
                if wrong_method:
                    for client in wrong_method:
                        code_ev.extend(client.evidence)
                    uncertainty.append(
                        f"'{name}' is observed only on a different HTTP method at this path."
                    )
                    next_action = (
                        f"Verify '{name}' on the corrected operation and its documented behavior."
                    )

    elif req.fact_ref.spec_section == "endpoints.responses.schemas":
        method = req.metadata["method"]
        path = req.metadata["norm_path"]
        status_code = req.metadata["status_code"]
        routes, clients = _collect_route_candidates(path, cap, req.metadata["base_urls"])
        for idx, client, _ in clients:
            if client.http_method != method:
                continue
            matched_refs.append(
                MatchedCapabilityRef(
                    capability_id=cap_idx.http_client_ids[idx],
                    capability_section="external_http_clients",
                    symbol_or_path=client.caller_symbol or path,
                    implementation_status=client.implementation_status,
                    confidence=client.confidence,
                    match_signals=["outbound_http_request_target"],
                )
            )
            code_ev.extend(client.evidence)
        if not matched_refs:
            for idx, route, _ in routes:
                if route.method.upper() not in {method, "ANY"}:
                    continue
                matched_refs.append(
                    MatchedCapabilityRef(
                        capability_id=cap_idx.route_ids[idx],
                        capability_section="routes",
                        symbol_or_path=f"{route.method} {route.path}",
                        implementation_status=route.implementation_status,
                        confidence=route.confidence,
                        match_signals=["incoming_route_candidate"],
                    )
                )
                code_ev.extend(route.evidence)
        if matched_refs:
            status, conf, rule_id = "requires_investigation", "inferred", "RULE-ERRBODY-VERIFY"
            explanation = (
                f"HTTP {status_code} error schema documented. PHP body handling unconfirmed."
            )
            risk_impact = "Status handling alone does not establish compatibility with the schema."
            next_action = f"Verify the HTTP {status_code} body against the documented schema."
        else:
            status, conf, explanation, risk_impact, risk_level, next_action, rule_id = (
                _absent_classification(
                    cov,
                    category_label=f"error body handling for {method} {path} (HTTP {status_code})",
                    uncertainty=uncertainty,
                    missing_rule="RULE-ERRBODY-MISSING",
                    missing_action=(
                        f"Implement the documented HTTP {status_code} error body handling."
                    ),
                    risk_level="medium",
                )
            )
    elif req.category == "error_handling":
        expected_codes = {str(c) for c in req.metadata.get("status_codes", [])}
        observed_codes: set[str] = set()
        for idx, re_cap in enumerate(cap.responses_and_errors):
            if expected_codes & set(re_cap.status_codes):
                matched_refs.append(
                    MatchedCapabilityRef(
                        capability_id=cap_idx.response_ids[idx],
                        capability_section="responses_and_errors",
                        symbol_or_path=re_cap.handler_symbol or "error_handler",
                        implementation_status=re_cap.implementation_status,
                        confidence=re_cap.confidence,
                        match_signals=["error_status_code_match"],
                    )
                )
                observed_codes.update(re_cap.status_codes)
                code_ev.extend(re_cap.evidence)
        expected_fields = set(req.metadata.get("fields", []))
        expected_media = str(req.metadata.get("format_type") or "").lower()
        if expected_media in {"json", "json_error"}:
            expected_media = "application/json"
        body_codes = {
            code
            for response in cap.responses_and_errors
            if expected_fields.issubset(response.error_payload_keys)
            and (not expected_media or expected_media in response.content_types)
            for code in response.status_codes
        }
        if matched_refs and expected_codes.issubset(body_codes):
            status, conf, rule_id = "already_implemented", "documented", "RULE-ERR-MATCH"
            explanation = "Error handling covers the documented response body and status codes."
            risk_level = "low"
            risk_impact = "Error handling matches documented codes."
            next_action = "Verify error payload field deserialization matches provider schema."
        elif matched_refs:
            status, conf, rule_id = "partially_implemented", "documented", "RULE-ERR-PARTIAL"
            explanation = (
                f"Observed error codes {sorted(observed_codes)}; "
                f"body structure unverified for {sorted(expected_codes - body_codes)}."
            )
            risk_impact = "Unhandled error responses may cause uncaught client exceptions."
            next_action = "Verify the documented body structure for the remaining status codes."
        else:
            (
                status,
                conf,
                explanation,
                risk_impact,
                risk_level,
                next_action,
                rule_id,
            ) = _absent_classification(
                cov,
                category_label="documented error format handling",
                uncertainty=uncertainty,
                missing_rule="RULE-ERR-MISSING",
                missing_action=(
                    "Implement structured error parsing/handling for documented status codes."
                ),
                risk_level="medium",
            )

    else:
        # Rate limits, pagination, webhooks, operational constraints & persistence prereqs
        for idx, re_cap in enumerate(cap.responses_and_errors):
            if req.category == "rate_limit" and "429" in re_cap.status_codes:
                matched_refs.append(
                    MatchedCapabilityRef(
                        capability_id=cap_idx.response_ids[idx],
                        capability_section="responses_and_errors",
                        symbol_or_path=re_cap.handler_symbol or "rate_limit_429",
                        implementation_status=re_cap.implementation_status,
                        confidence=re_cap.confidence,
                        match_signals=["http_429_handling"],
                    )
                )
                code_ev.extend(re_cap.evidence)
        if req.category == "webhook":
            for idx, am in enumerate(cap.auth_and_middleware):
                if am.kind == "hmac":
                    matched_refs.append(
                        MatchedCapabilityRef(
                            capability_id=cap_idx.auth_ids[idx],
                            capability_section="auth_and_middleware",
                            symbol_or_path=am.name,
                            implementation_status=am.implementation_status,
                            confidence=am.confidence,
                            match_signals=["hmac_webhook_verification"],
                        )
                    )
                    code_ev.extend(am.evidence)
        if req.category == "pagination":
            params = {str(p).lower() for p in req.metadata.get("params", [])}
            for idx, r in enumerate(cap.routes):
                if params & {p.lower() for p in r.request_params}:
                    matched_refs.append(
                        MatchedCapabilityRef(
                            capability_id=cap_idx.route_ids[idx],
                            capability_section="routes",
                            symbol_or_path=f"{r.method} {r.path}",
                            implementation_status=r.implementation_status,
                            confidence=r.confidence,
                            match_signals=["pagination_param_match"],
                        )
                    )
                    code_ev.extend(r.evidence)
        if req.category == "persistence_prereq":
            for idx, p in enumerate(cap.persistence_models):
                if p.operations:
                    matched_refs.append(
                        MatchedCapabilityRef(
                            capability_id=cap_idx.persistence_ids[idx],
                            capability_section="persistence_models",
                            symbol_or_path=p.table_or_collection or p.entity_name,
                            implementation_status=p.implementation_status,
                            confidence=p.confidence,
                            match_signals=["persistence_layer_present"],
                        )
                    )
                    code_ev.extend(p.evidence)

        if matched_refs:
            status, conf, rule_id = "partially_implemented", "inferred", "RULE-OPS-PARTIAL"
            explanation = (
                f"Observed supporting PHP evidence for {req.category}, though full end-to-end "
                "compliance should be verified."
            )
            risk_impact = f"Partial {req.category} support may omit edge-case handling."
            next_action = f"Review and complete {req.category} behavior: {req.fact_ref.summary}."
        else:
            (
                status,
                conf,
                explanation,
                risk_impact,
                risk_level,
                next_action,
                rule_id,
            ) = _absent_classification(
                cov,
                category_label=f"{req.category} requirement '{req.fact_ref.fact_key}'",
                uncertainty=uncertainty,
                missing_rule="RULE-OPS-MISSING",
                missing_action=f"Implement {req.category} support: {req.fact_ref.summary}.",
                risk_level="medium",
            )

    dedup_code, unified_ev = _combine_evidence_refs(req.doc_evidence, code_ev)
    return GapItem(
        requirement_id=req.requirement_id,
        requirement_description=req.requirement_description,
        category=req.category,
        service_spec_fact=req.fact_ref,
        doc_evidence=req.doc_evidence,
        matched_capabilities=matched_refs,
        code_evidence=dedup_code,
        evidence_refs=unified_ev,
        status=status,
        confidence=conf,
        explanation=explanation,
        risk_level=risk_level,
        risk_or_impact=risk_impact,
        recommended_next_action=next_action,
        uncertainty_notes=list(dict.fromkeys(uncertainty)),
        matching_rule_id=rule_id,
    )


def _reserved_host(target: str | None) -> bool:
    try:
        host = (urlsplit(target or "").hostname or "").lower().rstrip(".")
        return host == "invalid" or host.endswith(".invalid")
    except ValueError:
        return False


class GapMatcher:
    """Deterministic comparison engine producing a reproducible GapMatrix."""

    def __init__(
        self,
        *,
        engine_version: str = "gap-engine-1.1",
        rules_version: str = "gap-rules-1.3",
    ) -> None:
        self._engine_version = engine_version
        self._published_rules = rules_version
        # 1.17 applies a final evidence gate over the entire 1.16 rule set.
        self._rules_version = (
            "gap-rules-1.16"
            if rules_version in {"gap-rules-1.17", "gap-rules-1.18",
                "gap-rules-1.19", "gap-rules-1.20", "gap-rules-1.21", "gap-rules-1.22",
                    "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"}
            else rules_version
        )

    def build_gap_matrix(
        self,
        *,
        service_spec_id: str,
        service_spec_version: int,
        doc_bundle_hash: str,
        spec: ServiceSpec,
        capability_map_id: str,
        capability_map_version: int,
        snapshot_hash: str,
        capability_map: CapabilityMap,
        generated_at: datetime | None = None,
    ) -> GapMatrix:
        """Deterministically evaluate every ServiceSpec requirement against CapabilityMap."""
        from app.services.planning.request_evidence import project, scoped

        if self._published_rules in {"gap-rules-1.19", "gap-rules-1.20", "gap-rules-1.21",
            "gap-rules-1.22", "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25",
                "gap-rules-1.26"}:
            spec = scoped(spec)
        full_map = capability_map
        cap_idx = build_capability_index(full_map)
        if self._published_rules in {"gap-rules-1.18",
                "gap-rules-1.19", "gap-rules-1.20", "gap-rules-1.21", "gap-rules-1.22",
                    "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"}:
            from app.services.planning.integration_boundary import production_map
            capability_map, cap_idx = production_map(capability_map, cap_idx)
        from app.services.planning.provider_scope import scope_providers

        current = self._published_rules in {"gap-rules-1.22", "gap-rules-1.23",
            "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"}
        bases = {base.url for base in spec.base_urls if base.url}
        if current and spec.endpoints:
            from app.services.planning.request_evidence import servers

            bases = {url for endpoint in spec.endpoints for url in servers(spec, endpoint)}
        linked_handles = (
            _linked_handles(full_map) if self._published_rules == "gap-rules-1.26" else {}
        )
        capability_map, cap_idx, incomplete = scope_providers(
            capability_map, cap_idx, bases,
            _matches_literal_base_url,
        )
        cov = _build_coverage_profile(capability_map)
        report_unspecified_auth = self._rules_version in {
            "gap-rules-1.10", "gap-rules-1.11", "gap-rules-1.12", "gap-rules-1.13",
            "gap-rules-1.14", "gap-rules-1.15", "gap-rules-1.16"
        }
        requirements = extract_canonical_requirements(
            spec, include_unspecified_auth=not report_unspecified_auth,
            reconcile=self._published_rules in {"gap-rules-1.17",
                "gap-rules-1.18",
                "gap-rules-1.19", "gap-rules-1.20", "gap-rules-1.21", "gap-rules-1.22",
                    "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"},
        )

        items: list[GapItem] = []
        for req in requirements:
            if req.category == "endpoint" and req.fact_ref.spec_section == "endpoints":
                items.append(_eval_endpoint(req, capability_map, cap_idx, cov))
            elif req.category == "authentication":
                items.append(_match_authentication(req, capability_map, cap_idx, cov))
            elif req.fact_ref.spec_section == "endpoints.request":
                items.append(_match_endpoint_request(req, capability_map, cap_idx, cov))
            elif req.fact_ref.spec_section == "endpoints.responses":
                items.append(_match_endpoint_response(
                    req, capability_map, cap_idx, cov, self._rules_version
                ))
            else:
                item = _match_secondary_requirement(req, capability_map, cap_idx, cov)
                items.append(header_wording(item))

        counts = {
            "optional_unselected": 0,
            "already_implemented": 0,
            "partially_implemented": 0,
            "missing": 0,
            "conflicting_implementation": 0,
            "requires_investigation": 0,
            "undetermined": 0,
        }
        clients = dict(zip(
            cap_idx.http_client_ids, capability_map.external_http_clients, strict=True
        ))
        conflicts = {c.fact_key for c in spec.conflicts if c.field_path.endswith(".contract")}
        operations = {(e.method.upper(), normalize_api_path(e.path)[0]) for e in spec.endpoints}
        for req, item in zip(requirements, items, strict=True):
            if self._rules_version in {
                "gap-rules-1.12", "gap-rules-1.13", "gap-rules-1.14", "gap-rules-1.15",
                "gap-rules-1.16"
            }:
                if self._rules_version in {
                    "gap-rules-1.13", "gap-rules-1.14", "gap-rules-1.15", "gap-rules-1.16"
                }:
                    _local_operation(
                        req, item, capability_map, list(cap_idx.http_client_ids), cov,
                        local_guards=self._rules_version == "gap-rules-1.16",
                    )
                if self._rules_version == "gap-rules-1.16":
                    _factory_evidence(req, item, capability_map, clients, cov)
                _review_integrity(req, item, clients, conflicts, cov)
                if self._rules_version == "gap-rules-1.16" and not req.related_conflicts:
                    _receiver_notes(req, item, clients, operations)
            counts[item.status] += 1
            method = req.metadata.get("method")
            path = req.metadata.get("norm_path")
            for ref in item.matched_capabilities:
                client = clients.get(ref.capability_id)
                if not client or not client.call_site_id or len(client.evidence) != 1:
                    continue
                flow = client.outbound_flow
                verified = (
                    not client.callable_reachability
                    and (not client.is_dynamic_target or (
                        path and self._rules_version in {
                            "gap-rules-1.13", "gap-rules-1.14", "gap-rules-1.15", "gap-rules-1.16"
                        }
                        and _segment_call(client, path)
                    ))
                    and client.confidence == "documented"
                    and bool(client.receiver_identity and client.http_method)
                    and (not method or client.http_method == method)
                    and (not path or _matches_operation_target(
                        path, client.target_url_or_expr or "", req.metadata.get("base_urls", ())
                    ))
                )
                item.outbound_operations.append(OutboundOperationEvidence(
                    capability_id=ref.capability_id,
                    call_site_id=client.call_site_id,
                    transport=client.client_library,
                    receiver=client.receiver_identity,
                    http_method=client.http_method,
                    php_method=client.php_method,
                    target=client.target_url_or_expr,
                    mapping="verified" if verified else "unresolved",
                    call_source=client.evidence[0],
                    invocation_sources=client.invocation_evidence,
                    headers=client.auth_header_hints,
                    payload_paths=sorted(set(client.payload_fields) | set(
                        flow.payload_sources if flow else ()
                    )),
                    validation_guards=flow.payload_guards if flow else [],
                ))

        if self._rules_version in {"gap-rules-1.14", "gap-rules-1.15", "gap-rules-1.16"}:
            endpoints = {(e.method.upper(), e.path): e for e in spec.endpoints}
            oauth = {a.name for a in spec.auth_schemes if a.scheme_type.lower() == "oauth2"}
            uncertain = {
                i.service_spec_fact.fact_key for i in items
                if i.service_spec_fact.spec_section == "endpoints"
                and i.status in {"requires_investigation", "undetermined"}
            }
            for req, item in zip(requirements, items, strict=True):
                old = item.status
                path = req.metadata.get("raw_path") or req.metadata.get("path")
                if not req.related_conflicts and not cov.is_incomplete:
                    op_key = (str(req.metadata.get("method")), str(path))
                    _separate_operation(item, endpoints.get(op_key), capability_map)
                if self._rules_version in {"gap-rules-1.15", "gap-rules-1.16"}:
                    _qualify_operation(req, item, oauth, uncertain)
                if (self._rules_version == "gap-rules-1.16" and not cov.is_incomplete
                        and not req.related_conflicts and capability_map.caller_flows
                        and not _has_unverified_outbound(
                            capability_map, str(req.metadata.get("method")),
                            str(req.metadata.get("norm_path")), req.metadata.get("base_urls", ())
                        )):
                    from app.services.planning.lifecycle import qualify

                    qualify(item, endpoints.get(op_key), capability_map, cap_idx,
                            spec.description or "")
                counts[old] -= 1
                counts[item.status] += 1

        if self._published_rules in {"gap-rules-1.17", "gap-rules-1.18",
                "gap-rules-1.19", "gap-rules-1.20", "gap-rules-1.21", "gap-rules-1.22",
                    "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"}:
            for req, item in zip(requirements, items, strict=True):
                conflicting = req.metadata.get("ambiguous_sources")
                simulated = any(_reserved_host(base) for base in req.metadata.get("base_urls", ()))
                simulated |= any(
                    _reserved_host(clients[ref.capability_id].target_url_or_expr)
                    for ref in item.matched_capabilities if ref.capability_id in clients
                )
                if not (simulated or conflicting):
                    continue
                counts[item.status] -= 1
                item.status = "requires_investigation"
                counts[item.status] += 1
                item.confidence = "unknown"
                item.matching_rule_id = ("RULE-SOURCE-DISAGREEMENT" if conflicting
                                         else "RULE-RESERVED-ORIGIN")
                item.explanation = (
                    "Conflicting source facts. Verify the authoritative contract."
                    if conflicting else
                    "A reserved .invalid host cannot demonstrate real provider functionality."
                )
                item.uncertainty_notes.append(item.explanation)
                item.recommended_next_action = "Confirm the contract and real origin before edits."
                item.outbound_operations.clear()
        if self._published_rules in {"gap-rules-1.18",
                "gap-rules-1.19", "gap-rules-1.20", "gap-rules-1.21", "gap-rules-1.22",
                    "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"}:
            from app.services.planning.integration_boundary import qualify_postman_evidence
            qualify_postman_evidence(spec, items)
            if self._published_rules in {"gap-rules-1.19", "gap-rules-1.20",
                "gap-rules-1.21", "gap-rules-1.22", "gap-rules-1.23", "gap-rules-1.24",
                    "gap-rules-1.25", "gap-rules-1.26"} and (
                    current or not incomplete
            ):
                project(spec, capability_map, requirements, items, strict=current,
                        classify=self._published_rules in {"gap-rules-1.20", "gap-rules-1.21",
                            "gap-rules-1.22", "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25",
                                "gap-rules-1.26"})
                if self._published_rules in {"gap-rules-1.20", "gap-rules-1.21", "gap-rules-1.22",
                    "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"}:
                    for item in items:
                        if item.matching_rule_id == "RULE-REQUEST-TRACE":
                            item.code_evidence, item.evidence_refs = _combine_evidence_refs(
                                item.doc_evidence, item.code_evidence
                            )
            for status in counts:
                counts[status] = sum(item.status == status for item in items)
        if current:
            from app.services.planning.observation_review import localize

            if (full_map.coverage.truncated
                    and self._published_rules in {"gap-rules-1.24", "gap-rules-1.25",
                        "gap-rules-1.26"}):
                incomplete = [*incomplete, "Incomplete detailed scan. Review evidence only."]
            localize(
                spec, full_map, items, incomplete,
                resolve_flow=self._published_rules in {"gap-rules-1.23",
                    "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"},
            )
            if self._published_rules in {"gap-rules-1.25", "gap-rules-1.26"}:
                from app.services.planning.bound_requirements import refine

                refine(spec, full_map, items, incomplete)
            if self._published_rules == "gap-rules-1.26":
                from app.services.planning.curl_repairs import promote

                promote(spec, full_map, items, incomplete)
                if not incomplete and not cov.is_incomplete:
                    from app.services.planning.design_scope import ENGINE, optional_headers

                    if self._engine_version in {ENGINE, "gap-engine-1.2"}:
                        optional_headers(spec, items)
            for item in items:
                if item.matching_rule_id == "RULE-EP-NAME-ONLY-GUARD":
                    item.recommended_next_action = (
                        f"Trace {item.service_spec_fact.fact_key} to a production request. "
                        "Compare its receiver and route before deciding whether code is missing."
                    )
                if item.matching_rule_id in {
                    "RULE-REQUEST-OBSERVATION", "RULE-STATIC-DISPATCH",
                    "RULE-STATIC-URL", "RULE-OPTIONAL-URL",
                    "RULE-CURL-QUERY-ENCODING", "RULE-CURL-UNGUARDED-RESULT",
                }:
                    item.code_evidence, item.evidence_refs = _combine_evidence_refs(
                        item.doc_evidence, item.code_evidence
                    )
            for status in counts:
                counts[status] = sum(item.status == status for item in items)
        elif incomplete:
            for item in items:
                counts[item.status] -= 1
                item.status = "undetermined"
                item.confidence = "unknown"
                counts[item.status] += 1
                item.matching_rule_id = "RULE-PROVIDER-INCOMPLETE"
                item.explanation = "Provider analysis budget exhausted. No reliable conclusion."
                item.uncertainty_notes.extend(incomplete)
                item.recommended_next_action = "Check the incomplete trace before proposing edits."
                item.outbound_operations.clear()
        if self._published_rules in {"gap-rules-1.21", "gap-rules-1.22", "gap-rules-1.23",
            "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"}:
            for item in items:
                _scope_warnings(item, full_map, cov.limitations, linked_handles)
        fingerprint = compute_gap_input_fingerprint(
            service_spec_version=service_spec_version,
            doc_bundle_hash=doc_bundle_hash,
            capability_map_version=capability_map_version,
            snapshot_hash=snapshot_hash,
            engine_version=self._engine_version,
            rules_version=self._published_rules,
            spec=spec,
            capability_map=full_map,
        )

        limits = list(cov.limitations)
        if current:
            limits = [
                "Incomplete outbound analysis. Inspect the affected site and traversal limits."
                if x == "Outbound data-flow budget exhausted. See provider diagnostics." else x
                for x in limits
            ]
        return GapMatrix(
            schema_version="1.0",
            engine_version=self._engine_version,
            rules_version=self._published_rules,
            service_spec_id=service_spec_id,
            service_spec_version=service_spec_version,
            doc_bundle_hash=doc_bundle_hash,
            capability_map_id=capability_map_id,
            capability_map_version=capability_map_version,
            snapshot_hash=snapshot_hash,
            primary_framework=capability_map.framework_detection.primary_framework,
            input_fingerprint=fingerprint,
            analysis_status="valid",
            generated_at=generated_at or datetime.now(UTC),
            summary=GapSummaryCounts(
                total_requirements=len(items),
                optional_unselected=counts["optional_unselected"],
                already_implemented=counts["already_implemented"],
                partially_implemented=counts["partially_implemented"],
                missing=counts["missing"],
                conflicting_implementation=counts["conflicting_implementation"],
                requires_investigation=counts["requires_investigation"],
                undetermined=counts["undetermined"],
            ),
            items=items,
            unresolved_doc_conflicts=list(spec.conflicts),
            unknown_spec_fields=list(spec.unknown_fields),
            coverage_limitations=[
                *limits, *incomplete,
                *(_dynamic_notes(full_map, linked_handles)
                  if self._rules_version in {"gap-rules-1.14", "gap-rules-1.15", "gap-rules-1.16"}
                  else []),
                *(capability_map.repository_index.warnings
                  if capability_map.repository_index else []),
                *(
                    ["The API documentation does not specify an authentication scheme."]
                    if report_unspecified_auth and "auth_schemes" in spec.unknown_fields
                    and not spec.auth_schemes
                    else []
                ),
            ],
        )
