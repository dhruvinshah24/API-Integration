"""Canonical requirement enumeration and deterministic fingerprinting over ServiceSpec."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import (
    ConflictRecord,
    EndpointSpec,
    EvidenceRef,
    FactConfidence,
    ServiceSpec,
)
from app.schemas.planning import RequirementCategory, ServiceSpecFactRef

_BRACE_PARAM_RE = re.compile(r"\{[^}]+\}")
_COLON_PARAM_RE = re.compile(r":([A-Za-z_][A-Za-z0-9_]*)")
_URL_SCHEME_HOST_RE = re.compile(r"^https?://[^/]+", re.IGNORECASE)


def canonical_sha256(payload: object) -> str:
    """Compute a stable SHA-256 hex digest over canonically serialized JSON data."""
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def normalize_api_path(raw_path: str) -> tuple[str, list[str]]:
    """Normalize URL/path into structural lowercase template and extracted parameter names."""
    stripped = raw_path.strip()
    if not stripped:
        return "/", []
    stripped = _URL_SCHEME_HOST_RE.sub("", stripped)
    path_only = stripped.split("?", 1)[0].strip()
    if not path_only.startswith("/"):
        path_only = "/" + path_only
    if len(path_only) > 1:
        path_only = path_only.rstrip("/")

    param_names: list[str] = []
    for match in re.finditer(r"\{([^}]+)\}|:([A-Za-z_][A-Za-z0-9_]*)", path_only):
        name = (match.group(1) or match.group(2) or "").strip()
        if name:
            param_names.append(name.lower())

    structural = _BRACE_PARAM_RE.sub("{*}", path_only)
    structural = _COLON_PARAM_RE.sub("{*}", structural)
    return structural.lower(), param_names


def _req_id(prefix: str, canonical_key: object) -> str:
    digest = canonical_sha256(canonical_key)[:10].upper()
    return f"{prefix}-{digest}"


def compute_gap_input_fingerprint(
    *,
    service_spec_version: int,
    doc_bundle_hash: str,
    capability_map_version: int,
    snapshot_hash: str,
    engine_version: str,
    rules_version: str,
    spec: ServiceSpec,
    capability_map: CapabilityMap,
) -> str:
    """Compute a deterministic input fingerprint independent of timestamps or dict order."""
    canonical_spec = {
        "title": spec.title,
        "api_version": spec.api_version,
        "base_urls": [b.url for b in spec.base_urls],
        "auth_schemes": [
            (a.name, a.scheme_type, a.location, a.header_or_param_name, a.scheme)
            for a in spec.auth_schemes
        ],
        "endpoints": [
            {
                "method": ep.method.upper(),
                "path": ep.path,
                "auth_scheme_names": sorted(ep.auth_scheme_names),
                "params": sorted((p.name, p.location, p.required) for p in ep.parameters),
                "req_body_ct": sorted(ep.request_body.content_types) if ep.request_body else [],
                "responses": [
                    {
                        "status_code": r.status_code,
                        "content_types": sorted(r.content_types),
                        "schemas": r.schemas_by_content_type,
                    }
                    for r in sorted(ep.responses, key=lambda response: response.status_code)
                ],
                "error_codes": sorted(ep.error_codes),
            }
            for ep in spec.endpoints
        ],
        "required_headers": sorted((h.name, h.location, h.required) for h in spec.required_headers),
        "rate_limits": [
            (rl.scope, rl.requests, rl.window, rl.limit_header) for rl in spec.rate_limits
        ],
        "pagination": [
            (pg.style, pg.page_param, pg.limit_param, pg.cursor_param) for pg in spec.pagination
        ],
        "error_formats": [
            (sorted(ef.status_codes), ef.format_type, sorted(ef.fields))
            for ef in spec.error_formats
        ],
        "constraints": [(c.category, c.summary) for c in spec.constraints],
        "webhooks": spec.webhooks,
        "conflicts": [(c.field_path, c.fact_key, c.resolution_status) for c in spec.conflicts],
        "unknown_fields": sorted(spec.unknown_fields),
    }
    canonical_cap: dict[str, Any] = {
        "framework": capability_map.framework_detection.primary_framework,
        "coverage": {
            "analyzed": capability_map.coverage.analyzed_php_files,
            "truncated": capability_map.coverage.truncated,
            "syntax_errors": [e.file_path for e in capability_map.coverage.syntax_error_files],
            "unresolved": [
                (u.file_path, u.line, u.kind)
                for u in capability_map.coverage.unresolved_dynamic_constructs
            ],
        },
        "routes": sorted(
            (r.method.upper(), r.path, r.handler_symbol or "", r.implementation_status)
            for r in capability_map.routes
        ),
        "http_clients": sorted(
            (
                h.client_library,
                h.http_method or "",
                h.target_url_or_expr or "",
                h.target_config_key or "",
                h.caller_symbol or "",
                h.implementation_status,
                tuple(sorted(h.auth_header_hints)),
                h.bearer_token,
                tuple(sorted(h.payload_fields)),
                bool(h.json_response_evidence),
            )
            for h in capability_map.external_http_clients
        ),
        "auth": sorted(
            (a.kind, a.name, a.header_or_mechanism or "", a.implementation_status)
            for a in capability_map.auth_and_middleware
        ),
        "validation": sorted(
            (v.target_symbol or "", tuple(sorted(v.rules_by_field.keys())), v.implementation_status)
            for v in capability_map.validation_rules
        ),
        "responses": sorted(
            (r.handler_symbol or "", tuple(sorted(r.status_codes)), r.implementation_status)
            for r in capability_map.responses_and_errors
        ),
        "config_keys": sorted(
            (
                c.config_key,
                c.access_pattern,
                c.declared_url_default or "",
                c.environment_override or "",
            )
            for c in capability_map.config_references
        ),
    }
    if rules_version in {
        "gap-rules-1.12", "gap-rules-1.13", "gap-rules-1.14", "gap-rules-1.15",
        "gap-rules-1.16", "gap-rules-1.17", "gap-rules-1.18", "gap-rules-1.19", "gap-rules-1.20",
                "gap-rules-1.21", "gap-rules-1.22",
                "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"
    }:
        canonical_spec["operation_contracts"] = [
            ep.model_dump(mode="json", exclude={"evidence"}) for ep in spec.endpoints
        ]
        canonical_cap["indexed_snapshot"] = (
            capability_map.repository_index.model_dump(mode="json")
            if capability_map.repository_index else None
        )
        canonical_cap["flow"] = [h.model_dump(mode="json") for h in
                                 capability_map.external_http_clients]
    return canonical_sha256(
        {
            "service_spec_version": service_spec_version,
            "doc_bundle_hash": doc_bundle_hash,
            "capability_map_version": capability_map_version,
            "snapshot_hash": snapshot_hash,
            "engine_version": engine_version,
            "rules_version": rules_version,
            "spec": canonical_spec,
            "capability_map": canonical_cap,
        }
    )


@dataclass(frozen=True, slots=True)
class CanonicalRequirement:
    """Normalized deterministic requirement ready for GapMatcher evaluation."""

    requirement_id: str
    category: RequirementCategory
    requirement_description: str
    fact_ref: ServiceSpecFactRef
    doc_evidence: list[EvidenceRef] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    related_conflicts: list[ConflictRecord] = field(default_factory=list)
    confidence: FactConfidence = "documented"


def _conflicts_for_endpoint(spec: ServiceSpec, ep: EndpointSpec) -> list[ConflictRecord]:
    method_u = ep.method.upper()
    path_u = ep.path.upper()
    matched: list[ConflictRecord] = []
    for conflict in spec.conflicts:
        hay = f"{conflict.field_path} {conflict.fact_key} {conflict.summary}".upper()
        if method_u in hay and path_u in hay:
            matched.append(conflict)
    return matched


def _schema_field_names(schema_def: dict[str, Any]) -> tuple[list[str], list[str]]:
    target = schema_def
    if schema_def.get("type") == "array" and isinstance(schema_def.get("items"), dict):
        target = schema_def["items"]
    props = target.get("properties")
    all_fields = sorted(props.keys()) if isinstance(props, dict) else []
    raw_req = target.get("required")
    req_fields = sorted(str(f) for f in raw_req) if isinstance(raw_req, list) else []
    return all_fields, req_fields


def _postman_inputs(schemas: list[dict[str, Any]]) -> dict[str, Any]:
    """Carry table and template facts without flattening children into top-level keys."""
    paths: dict[str, dict[str, Any]] = {}

    def walk(node: dict[str, Any], path: str) -> None:
        if path and "properties" not in node:
            paths[path] = {
                k: v for k, v in node.items() if k == "type" or k.startswith("x-postman-")
            }
        props = node.get("properties")
        if isinstance(props, dict):
            for name, prop in props.items():
                if isinstance(prop, dict):
                    walk(prop, f"{path}.{name}" if path else name)
        if node.get("items") and isinstance(node["items"], dict):
            walk(node["items"], path + "[]")

    for schema in schemas:
        walk(schema, "")
    if any(key.startswith("x-postman-") for row in paths.values() for key in row):
        return {"postman_input_paths": paths}
    return {}


def extract_canonical_requirements(
    spec: ServiceSpec, *, include_unspecified_auth: bool = True, reconcile: bool = False
) -> list[CanonicalRequirement]:
    """Deterministically enumerate canonical verifiable requirements from ServiceSpec."""
    requirements: list[CanonicalRequirement] = []
    seen_ids: dict[str, CanonicalRequirement] = {}
    scoped_urls: tuple[str, ...] = ()
    base_urls = tuple(base.url for base in spec.base_urls)
    endpoint_paths = [(ep.method.upper(), normalize_api_path(ep.path)[0]) for ep in spec.endpoints]

    def _add(req: CanonicalRequirement) -> None:
        if req.requirement_id not in seen_ids:
            req.metadata["base_urls"] = scoped_urls or base_urls
            seen_ids[req.requirement_id] = req
            requirements.append(req)
        elif reconcile:
            # One canonical ID can have multiple source locations or incompatible contracts.
            prior = seen_ids[req.requirement_id]
            req.metadata["base_urls"] = scoped_urls or base_urls
            for evidence in req.doc_evidence:
                if evidence not in prior.doc_evidence:
                    prior.doc_evidence.append(evidence)
            if (prior.fact_ref != req.fact_ref or prior.metadata != req.metadata
                    or prior.confidence != req.confidence):
                prior.metadata["ambiguous_sources"] = True

    # 1. Authentication schemes
    auth_conflicts = [
        c for c in spec.conflicts if "auth" in c.field_path.lower() or "auth" in c.fact_key.lower()
    ]
    for auth in spec.auth_schemes:
        key = {
            "kind": "auth_scheme",
            "name": auth.name.strip().lower(),
            "type": auth.scheme_type.strip().lower(),
            "header": (auth.header_or_param_name or "").strip().lower(),
        }
        loc_suffix = (
            f" via {auth.location or 'header'} '{auth.header_or_param_name}'"
            if auth.header_or_param_name
            else ""
        )
        _add(
            CanonicalRequirement(
                requirement_id=_req_id("REQ-AUTH", key),
                category="authentication",
                requirement_description=(
                    f"Implement {auth.scheme_type} authentication '{auth.name}'" + loc_suffix
                ),
                fact_ref=ServiceSpecFactRef(
                    spec_section="auth_schemes",
                    fact_key=auth.name,
                    summary=(
                        f"{auth.scheme_type} "
                        f"({auth.scheme or auth.header_or_param_name or auth.name})"
                    ),
                    details_json={
                        "scheme_type": auth.scheme_type,
                        "location": auth.location,
                        "header_or_param_name": auth.header_or_param_name,
                        "scheme": auth.scheme,
                    },
                    confidence=auth.confidence,
                ),
                doc_evidence=list(auth.evidence),
                metadata={
                    "name": auth.name,
                    "scheme_type": auth.scheme_type.lower(),
                    "location": (auth.location or "").lower(),
                    "header_or_param_name": auth.header_or_param_name or "",
                    "scheme": (auth.scheme or "").lower(),
                },
                related_conflicts=auth_conflicts,
                confidence=auth.confidence,
            )
        )

    # 2. Global required headers
    scoped_headers = {
        p.name.lower()
        for ep in spec.endpoints
        for p in ep.parameters
        if p.location == "header" and p.required
    }
    for hdr in spec.required_headers:
        if hdr.name.lower() in scoped_headers:
            continue
        key = {"kind": "required_header", "name": hdr.name.lower(), "loc": hdr.location.lower()}
        _add(
            CanonicalRequirement(
                requirement_id=_req_id("REQ-HDR", key),
                category="http_header",
                requirement_description=(
                    f"Supply and validate required {hdr.location} header '{hdr.name}'."
                ),
                fact_ref=ServiceSpecFactRef(
                    spec_section="required_headers",
                    fact_key=hdr.name,
                    summary=f"Required {hdr.location}: {hdr.name}",
                    details_json={
                        "name": hdr.name,
                        "location": hdr.location,
                        "required": hdr.required,
                    },
                    confidence=hdr.confidence,
                ),
                doc_evidence=list(hdr.evidence),
                metadata={
                    "header_name": hdr.name,
                    "required": hdr.required,
                    "endpoint_paths": endpoint_paths,
                },
                confidence=hdr.confidence,
            )
        )

    # 3. Configuration prerequisites from concrete base URLs
    base_url_conflicts = [c for c in spec.conflicts if "base_url" in c.field_path.lower()]
    for bu in spec.base_urls:
        key = {"kind": "base_url", "url": bu.url.rstrip("/").lower()}
        _add(
            CanonicalRequirement(
                requirement_id=_req_id("REQ-CFG-BASEURL", key),
                category="configuration",
                requirement_description=f"Configure external API base URL '{bu.url}'.",
                fact_ref=ServiceSpecFactRef(
                    spec_section="base_urls",
                    fact_key=bu.url,
                    summary=bu.description or f"Base URL: {bu.url}",
                    details_json={"url": bu.url},
                    confidence=bu.confidence,
                ),
                doc_evidence=list(bu.evidence),
                metadata={
                    "url": bu.url,
                    "endpoint_paths": endpoint_paths,
                },
                related_conflicts=base_url_conflicts,
                confidence=bu.confidence,
            )
        )

    # 4. API endpoints split into route, request payload, response, and endpoint auth requirements
    for ep in spec.endpoints:
        scoped_urls = tuple(ep.server_urls)
        method_u = ep.method.upper()
        norm_path, path_params = normalize_api_path(ep.path)
        ep_conflicts = _conflicts_for_endpoint(spec, ep)
        ep_key = {"kind": "endpoint", "method": method_u, "norm_path": norm_path}
        _add(
            CanonicalRequirement(
                requirement_id=_req_id("REQ-EP", ep_key),
                category="endpoint",
                requirement_description=(
                    f"Support API endpoint {method_u} {ep.path}"
                    + (f" ({ep.summary})" if ep.summary else "")
                ),
                fact_ref=ServiceSpecFactRef(
                    spec_section="endpoints",
                    fact_key=f"{method_u} {ep.path}",
                    summary=ep.summary or f"{method_u} {ep.path}",
                    details_json={
                        "method": method_u,
                        "path": ep.path,
                        "operation_id": ep.operation_id,
                    },
                    confidence=ep.confidence,
                ),
                doc_evidence=list(ep.evidence),
                metadata={
                    "method": method_u,
                    "raw_path": ep.path,
                    "norm_path": norm_path,
                    "path_params": path_params,
                    "operation_id": ep.operation_id or "",
                    "documented_methods": [
                        e.method.upper() for e in spec.endpoints if e.path == ep.path
                    ],
                    "headers": [
                        p.name for p in ep.parameters if p.location == "header" and p.required
                    ],
                },
                related_conflicts=ep_conflicts,
                confidence=ep.confidence,
            )
        )

        # 4b. Request payload & parameters when present
        all_fields: list[str] = []
        req_fields: list[str] = []
        content_types: list[str] = []
        for param in ep.parameters:
            is_header = param.location == "header"
            key = {**ep_key, "name": param.name, "location": param.location}
            qualifier = "Required" if param.required else "Optional"
            description = f"{qualifier} {param.location} {param.name} on {method_u} {ep.path}"
            details = {
                "method": method_u,
                "raw_path": ep.path,
                "norm_path": norm_path,
                "header_name": param.name,
                "name": param.name,
                "location": param.location,
                "required": param.required,
            }
            _add(
                CanonicalRequirement(
                    requirement_id=_req_id("REQ-PARAM", key),
                    category="http_header" if is_header else "request_parameter",
                    requirement_description=description,
                    fact_ref=ServiceSpecFactRef(
                        spec_section="required_headers" if is_header else "endpoints.parameters",
                        fact_key=f"{method_u} {ep.path} {param.name}",
                        summary=description,
                        details_json=details,
                        confidence=param.confidence,
                    ),
                    doc_evidence=list(param.evidence or ep.evidence),
                    metadata=details,
                    confidence=param.confidence,
                )
            )
        if ep.request_body is not None:
            content_types = sorted(ep.request_body.content_types)
            for schema_def in ep.request_body.schemas_by_content_type.values():
                f_all, f_req = _schema_field_names(schema_def)
                all_fields.extend(f_all)
                req_fields.extend(f_req)
        all_req_inputs = sorted(set(all_fields))
        mandatory_inputs = sorted(set(req_fields))
        if all_req_inputs or ep.request_body is not None:
            schemas = (
                list(ep.request_body.schemas_by_content_type.values()) if ep.request_body else []
            )
            req_key = {"kind": "endpoint_request", "method": method_u, "norm_path": norm_path}
            _add(
                CanonicalRequirement(
                    requirement_id=_req_id("REQ-REQ", req_key),
                    category="request_payload",
                    requirement_description=(
                        f"Validate and map request inputs for {method_u} {ep.path}: "
                        f"{', '.join(all_req_inputs) or 'structured request body'}"
                    ),
                    fact_ref=ServiceSpecFactRef(
                        spec_section="endpoints.request",
                        fact_key=f"{method_u} {ep.path} request",
                        summary=(
                            "Inputs: "
                            + (", ".join(all_req_inputs) or ", ".join(content_types) or "body")
                        ),
                        details_json={
                            "required_fields": mandatory_inputs,
                            "all_fields": all_req_inputs,
                            "content_types": content_types,
                            **(
                                _postman_inputs(schemas)
                                if ep.evidence and ep.evidence[0].format == "postman_collection"
                                else {}
                            ),
                        },
                        confidence=ep.confidence,
                    ),
                    doc_evidence=list(ep.evidence),
                    metadata={
                        "method": method_u,
                        "raw_path": ep.path,
                        "norm_path": norm_path,
                        "all_fields": all_req_inputs,
                        "required_fields": mandatory_inputs,
                        "content_types": content_types,
                        "body_schemas": schemas,
                    },
                    confidence=ep.confidence,
                )
            )

        # 4c. Status handling and explicitly documented body schemas
        expected_statuses = sorted({r.status_code for r in ep.responses} | set(ep.error_codes))
        if expected_statuses:
            resp_fields: list[str] = []
            resp_cts: list[str] = []
            unspecified_bodies: list[str] = []
            unspecified_schemas: list[str] = []
            for r in ep.responses:
                resp_cts.extend(r.content_types)
                if r.is_error:
                    if not r.content_types:
                        unspecified_bodies.append(r.status_code)
                    elif not any(r.schemas_by_content_type.values()):
                        unspecified_schemas.append(r.status_code)
                for media_type, schema_def in sorted(r.schemas_by_content_type.items()):
                    f_all, _ = _schema_field_names(schema_def)
                    resp_fields.extend(f_all)
                    if not r.is_error or not schema_def:
                        continue
                    schema_key = {
                        "method": method_u,
                        "norm_path": norm_path,
                        "status_code": r.status_code,
                        "media_type": media_type,
                    }
                    description = (
                        f"Handle the documented {media_type} error body for "
                        f"{method_u} {ep.path} (HTTP {r.status_code})"
                    )
                    _add(
                        CanonicalRequirement(
                            requirement_id=_req_id("REQ-ERRBODY", schema_key),
                            category="error_handling",
                            requirement_description=description,
                            fact_ref=ServiceSpecFactRef(
                                spec_section="endpoints.responses.schemas",
                                fact_key=f"{method_u} {ep.path} {r.status_code} {media_type}",
                                summary=description,
                                details_json={**schema_key, "fields": f_all, "schema": schema_def},
                                confidence=r.confidence,
                            ),
                            doc_evidence=list(ep.evidence),
                            metadata={**schema_key, "raw_path": ep.path},
                            confidence=r.confidence,
                        )
                    )
            resp_key = {"kind": "endpoint_response", "method": method_u, "norm_path": norm_path}
            _add(
                CanonicalRequirement(
                    requirement_id=_req_id("REQ-RESP", resp_key),
                    category="response_handling",
                    requirement_description=(
                        f"Handle HTTP responses ({', '.join(expected_statuses)}) "
                        f"for {method_u} {ep.path}"
                    ),
                    fact_ref=ServiceSpecFactRef(
                        spec_section="endpoints.responses",
                        fact_key=f"{method_u} {ep.path} responses",
                        summary=(
                            f"Statuses: {', '.join(expected_statuses)}"
                            + (
                                f". Response body format unspecified for "
                                f"{', '.join(sorted(unspecified_bodies))}."
                                if unspecified_bodies
                                else ""
                            )
                            + (
                                f". Error body schema unspecified for "
                                f"{', '.join(sorted(unspecified_schemas))}."
                                if unspecified_schemas
                                else ""
                            )
                        ),
                        details_json={
                            "status_codes": expected_statuses,
                            "content_types": sorted(set(resp_cts)),
                            "response_fields": sorted(set(resp_fields)),
                            "unspecified_body_statuses": sorted(unspecified_bodies),
                            "unspecified_error_schema_statuses": sorted(unspecified_schemas),
                        },
                        confidence=ep.confidence,
                    ),
                    doc_evidence=list(ep.evidence),
                    metadata={
                        "method": method_u,
                        "raw_path": ep.path,
                        "norm_path": norm_path,
                        "status_codes": expected_statuses,
                        "unspecified_bodies": sorted(unspecified_bodies),
                        "unspecified_schemas": sorted(unspecified_schemas),
                        "response_fields": sorted(set(resp_fields)),
                    },
                    confidence=ep.confidence,
                )
            )

        # 4d. Endpoint-level auth requirement when present
        if ep.auth_scheme_names:
            ep_auth_key = {"kind": "endpoint_auth", "method": method_u, "norm_path": norm_path}
            ep_auth_conflicts = [
                c
                for c in ep_conflicts
                if "auth" in c.field_path.lower() or "auth" in c.fact_key.lower()
            ]
            _add(
                CanonicalRequirement(
                    requirement_id=_req_id("REQ-EPAUTH", ep_auth_key),
                    category="authentication",
                    requirement_description=(
                        f"Enforce auth scheme(s) [{', '.join(sorted(ep.auth_scheme_names))}] "
                        f"on {method_u} {ep.path}"
                    ),
                    fact_ref=ServiceSpecFactRef(
                        spec_section="endpoints.auth",
                        fact_key=f"{method_u} {ep.path} auth",
                        summary=f"Required auth: {', '.join(sorted(ep.auth_scheme_names))}",
                        details_json={"auth_scheme_names": sorted(ep.auth_scheme_names)},
                        confidence=ep.confidence,
                    ),
                    doc_evidence=list(ep.evidence),
                    metadata={
                        "method": method_u,
                        "raw_path": ep.path,
                        "norm_path": norm_path,
                        "auth_scheme_names": sorted(ep.auth_scheme_names),
                        "requires_bearer": all(
                            any(
                                a.name == name and (a.scheme or "").lower() == "bearer"
                                for a in spec.auth_schemes
                            )
                            for name in ep.auth_scheme_names
                        ),
                    },
                    related_conflicts=ep_auth_conflicts,
                    confidence=ep.confidence,
                )
            )

    scoped_urls = ()
    # 5. Error formats
    for ef in spec.error_formats:
        # Older saved ServiceSpecs synthesized a JSON format from status codes alone.
        if not ef.fields and (ef.description or "").startswith("OpenAPI error responses for "):
            continue
        if not ef.format_type and not ef.fields:
            continue
        ef_key = {
            "kind": "error_format",
            "codes": sorted(ef.status_codes),
            "format_type": ef.format_type,
            "fields": sorted(ef.fields),
        }
        _add(
            CanonicalRequirement(
                requirement_id=_req_id("REQ-ERR", ef_key),
                category="error_handling",
                requirement_description=(
                    f"Handle documented error body structure "
                    f"({ef.format_type or 'media type unspecified'}) "
                    f"for statuses {', '.join(ef.status_codes) or 'errors'}"
                ),
                fact_ref=ServiceSpecFactRef(
                    spec_section="error_formats",
                    fact_key=ef.format_type or ",".join(ef.status_codes) or "error_format",
                    summary=ef.description or f"Error format fields: {', '.join(ef.fields)}",
                    details_json={
                        "status_codes": sorted(ef.status_codes),
                        "fields": sorted(ef.fields),
                        "format_type": ef.format_type,
                    },
                    confidence=ef.confidence,
                ),
                doc_evidence=list(ef.evidence),
                metadata={
                    "status_codes": sorted(ef.status_codes),
                    "fields": sorted(ef.fields),
                    "format_type": ef.format_type or "",
                },
                confidence=ef.confidence,
            )
        )

    # 6. Rate limits
    rl_conflicts = [c for c in spec.conflicts if "rate_limit" in c.field_path.lower()]
    for rl in spec.rate_limits:
        rl_key = {
            "kind": "rate_limit",
            "scope": rl.scope.lower(),
            "requests": rl.requests,
            "window": rl.window,
        }
        _add(
            CanonicalRequirement(
                requirement_id=_req_id("REQ-RL", rl_key),
                category="rate_limit",
                requirement_description=f"Respect API rate limit ({rl.scope}): {rl.description}",
                fact_ref=ServiceSpecFactRef(
                    spec_section="rate_limits",
                    fact_key=f"{rl.scope}:{rl.requests}/{rl.window}",
                    summary=rl.description,
                    details_json={
                        "scope": rl.scope,
                        "requests": rl.requests,
                        "window": rl.window,
                        "limit_header": rl.limit_header,
                        "retry_after_header": rl.retry_after_header,
                    },
                    confidence=rl.confidence,
                ),
                doc_evidence=list(rl.evidence),
                metadata={
                    "limit_header": rl.limit_header or "",
                    "retry_after_header": rl.retry_after_header or "",
                },
                related_conflicts=rl_conflicts,
                confidence=rl.confidence,
            )
        )

    # 7. Pagination
    pg_conflicts = [c for c in spec.conflicts if "pagination" in c.field_path.lower()]
    for pg in spec.pagination:
        pg_key = {
            "kind": "pagination",
            "style": pg.style.lower(),
            "page_param": pg.page_param,
            "limit_param": pg.limit_param,
            "cursor_param": pg.cursor_param,
        }
        _add(
            CanonicalRequirement(
                requirement_id=_req_id("REQ-PAG", pg_key),
                category="pagination",
                requirement_description=f"Support {pg.style} pagination: {pg.description}",
                fact_ref=ServiceSpecFactRef(
                    spec_section="pagination",
                    fact_key=pg.style,
                    summary=pg.description,
                    details_json={
                        "style": pg.style,
                        "page_param": pg.page_param,
                        "limit_param": pg.limit_param,
                        "cursor_param": pg.cursor_param,
                        "next_field": pg.next_field,
                    },
                    confidence=pg.confidence,
                ),
                doc_evidence=list(pg.evidence),
                metadata={
                    "params": [
                        p
                        for p in (pg.page_param, pg.limit_param, pg.cursor_param, pg.next_field)
                        if p
                    ]
                },
                related_conflicts=pg_conflicts,
                confidence=pg.confidence,
            )
        )

    # 8. Webhooks
    for idx, wh in enumerate(spec.webhooks):
        event_name = str(wh.get("event") or wh.get("name") or f"webhook_{idx}")
        wh_key = {"kind": "webhook", "event": event_name, "payload": wh}
        _add(
            CanonicalRequirement(
                requirement_id=_req_id("REQ-WH", wh_key),
                category="webhook",
                requirement_description=f"Handle inbound webhook '{event_name}'.",
                fact_ref=ServiceSpecFactRef(
                    spec_section="webhooks",
                    fact_key=event_name,
                    summary=f"Webhook: {event_name}",
                    details_json=dict(wh),
                    confidence="documented",
                ),
                doc_evidence=list(spec.documentation_references[:2]),
                metadata={"event": event_name, "path": str(wh.get("path") or "")},
                confidence="documented",
            )
        )

    # 9. Operational constraints & persistence/configuration prerequisites
    for con in spec.constraints:
        cat_low = con.category.lower()
        category: RequirementCategory = "operational_constraint"
        if any(tok in cat_low for tok in ("idempoten", "persist", "storage", "database", "audit")):
            category = "persistence_prereq"
        elif any(tok in cat_low for tok in ("tls", "secret", "config", "version", "timeout")):
            category = "configuration"
        key = {"kind": "constraint", "category": cat_low, "summary": con.summary.strip()}
        _add(
            CanonicalRequirement(
                requirement_id=_req_id("REQ-CON", key),
                category=category,
                requirement_description=f"[{con.category}] {con.summary}",
                fact_ref=ServiceSpecFactRef(
                    spec_section="constraints",
                    fact_key=con.category,
                    summary=con.summary,
                    details_json={"category": con.category, "summary": con.summary},
                    confidence=con.confidence,
                ),
                doc_evidence=list(con.evidence),
                metadata={"category": cat_low, "summary": con.summary},
                confidence=con.confidence,
            )
        )

    # New rules report unspecified authentication as a documentation limitation.
    core_fields = {"endpoints", "base_urls"}
    if include_unspecified_auth:
        core_fields.add("auth_schemes")
    core_unknowns = [field for field in spec.unknown_fields if field in core_fields]
    for field_name in core_unknowns:
        cat_map: dict[str, RequirementCategory] = {
            "endpoints": "endpoint",
            "auth_schemes": "authentication",
            "base_urls": "configuration",
        }
        _add(
            CanonicalRequirement(
                requirement_id=_req_id("REQ-UNK", {"field": field_name}),
                category=cat_map.get(field_name, "operational_constraint"),
                requirement_description=(
                    f"Clarify undocumented '{field_name}' specification missing from ServiceSpec."
                ),
                fact_ref=ServiceSpecFactRef(
                    spec_section="unknown_fields",
                    fact_key=field_name,
                    summary=f"ServiceSpec lists '{field_name}' in unknown_fields.",
                    details_json={"unknown_field": field_name},
                    confidence="unknown",
                ),
                doc_evidence=list(spec.documentation_references[:2]),
                metadata={"unknown_field": field_name},
                confidence="unknown",
            )
        )

    return requirements
