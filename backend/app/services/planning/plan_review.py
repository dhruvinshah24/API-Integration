"""Server-side scope, disposition, and dependency checks for new integration plans."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from app.core.errors import ValidationDomainError
from app.core.logging import redact_string
from app.schemas.ai import (
    ApprovedPlanDeferral,
    DeveloperGuidance,
    IntegrationPlanDraft,
    PlanBehaviorCheck,
    PlanOperationHandoff,
    PlanRequirementEdge,
    SupportingTestScope,
)
from app.schemas.capability_map import (
    CapabilityMap,
    OutboundOperationEvidence,
    is_phpunit_test_path,
)
from app.schemas.documentation import ConflictRecord, EndpointSpec, ServiceSpec
from app.schemas.planning import GapItem, GapMatrix
from app.services.execution_patch import safe_php_path, validate_supporting_test_path
from app.services.planning import curl_repairs
from app.services.planning.endpoint_targets import EndpointTarget
from app.services.planning.provenance_validator import build_capability_index
from app.services.planning.requirement_extractor import (
    extract_canonical_requirements,
    normalize_api_path,
)

UNCERTAIN = {"conflicting_implementation", "requires_investigation", "undetermined"}
_SYMBOL = re.compile(r"(?:[A-Za-z_]\w*\\)*[A-Za-z_]\w*(?:::[A-Za-z_]\w*)?", re.ASCII)
_SUPPORTED_SECTIONS = {
    "endpoints",
    "endpoints.auth",
    "endpoints.parameters",
    "endpoints.request",
    "endpoints.responses",
    "endpoints.responses.schemas",
    "required_headers",
}


@dataclass(frozen=True, slots=True)
class ScopeAnchor:
    file_path: str
    symbol: str
    evidence_id: str


@dataclass(frozen=True, slots=True)
class PlanFacts:
    actionable: dict[str, GapItem]
    operation_keys: dict[str, tuple[str, str]]
    scope_by_requirement: dict[str, tuple[ScopeAnchor, ...]]
    provider_client_anchors: tuple[ScopeAnchor, ...]
    prerequisites: tuple[PlanRequirementEdge, ...]
    repository_files: frozenset[str]
    correctable_method_conflicts: frozenset[str] = frozenset()
    body_constraints: dict[str, tuple[str, ...]] = field(default_factory=dict)
    unbound_success_continuations: frozenset[str] = frozenset()
    documented_endpoints: dict[tuple[str, str], EndpointSpec] = field(default_factory=dict)
    wrong_methods: dict[str, str] = field(default_factory=dict)
    operation_evidence: dict[str, PlanOperationHandoff] = field(default_factory=dict)
    human_decisions: dict[str, dict[str, str]] = field(default_factory=dict)
    analysis_notes: tuple[str, ...] = ()
    guidance: dict[str, DeveloperGuidance] = field(default_factory=dict)
    declared_runner: str | None = None
    endpoint_targets: dict[str, EndpointTarget] = field(default_factory=dict)


def needs_investigation(rid: str, facts: PlanFacts) -> bool:
    item = facts.actionable[rid]
    return (
        item.matching_rule_id in {"RULE-EP-EXTEND-HEADERS", "RULE-PROVIDER-CONDITIONAL",
                                  "RULE-REQUEST-OBSERVATION", "RULE-PROVIDER-INCOMPLETE"}
        or rid in facts.unbound_success_continuations
        or (item.status in UNCERTAIN and rid not in facts.correctable_method_conflicts)
        or rid not in facts.operation_keys
    )


def _human_decision(conflict: ConflictRecord) -> str | None:
    """Only incompatible, unresolved source contracts ground a human choice."""
    alternatives = sorted({conflict.primary_value, *conflict.competing_values} - {""})
    sources = sorted({ev.source_id for ev in conflict.evidence if ev.source_id})
    if (
        conflict.resolution_status != "unresolved_conflict"
        or conflict.field_path != "auth_schemes"
        or conflict.fact_key != "auth_scheme_mismatch"
        or len(alternatives) < 2
        or len(sources) < 2
    ):
        return None
    return redact_string(
        "Choose which documented authentication contract is authoritative. "
        "The pinned documents disagree, and PHP inspection cannot decide which contract to adopt. "
        f"Alternatives: {', '.join(alternatives)}. Sources: {', '.join(sources)}."
    )[:1000]


def _body_constraints(
    schema: Any, path: str = "$", depth: int = 0, *, include_enum: bool = False
) -> list[str]:
    if not isinstance(schema, dict) or depth > 10:
        return []
    rules = [
        f"{path} {name} {schema[name]}"
        for name in ("type", "minimum", "maximum", "minItems", "maxItems", "minLength", "maxLength",
                     "format", "pattern", "multipleOf", "exclusiveMinimum", "exclusiveMaximum")
        if type(schema.get(name)) in (str, int, float)
    ]
    choices = schema.get("enum")
    if (include_enum and isinstance(choices, list) and 0 < len(choices) <= 12
        and all(isinstance(value, str) and len(value) <= 40 for value in choices)):
        rules.append(f"{path} allowed values {', '.join(choices)}")
    required = schema.get("required", [])
    for name in required if isinstance(required, list) else []:
        if isinstance(name, str):
            rules.append(f"{path}.{name} required")
    properties = schema.get("properties", {})
    if isinstance(properties, dict):
        for name, child in sorted(properties.items()):
            rules.extend(_body_constraints(
                child, f"{path}.{name}", depth + 1, include_enum=include_enum
            ))
    rules.extend(_body_constraints(
        schema.get("items"), f"{path}[]", depth + 1, include_enum=include_enum
    ))
    return rules


def declared_runner(packages: set[str]) -> str | None:
    if "phpunit/phpunit" in packages and "pestphp/pest" not in packages:
        return "PHPUnit"
    return None


def build_plan_facts(
    spec: ServiceSpec, matrix: GapMatrix, cap: CapabilityMap, repository_files: set[str]
) -> PlanFacts:
    """Derive scope and prerequisite candidates solely from pinned input facts."""
    if matrix.rules_version in {"gap-rules-1.19", "gap-rules-1.20", "gap-rules-1.21",
        "gap-rules-1.22", "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"}:
        from app.services.ai.base import AIProvenanceError
        from app.services.planning.gap_matcher import GapMatcher
        from app.services.planning.request_evidence import scoped

        spec = scoped(spec)
        replay = GapMatcher(
            rules_version=matrix.rules_version, engine_version=matrix.engine_version
        ).build_gap_matrix(
            spec=spec, capability_map=cap, snapshot_hash=cap.snapshot_hash,
            service_spec_id=matrix.service_spec_id,
            service_spec_version=matrix.service_spec_version,
            doc_bundle_hash=matrix.doc_bundle_hash, capability_map_id=matrix.capability_map_id,
            capability_map_version=matrix.capability_map_version, generated_at=matrix.generated_at,
        )
        if replay != matrix:
            raise AIProvenanceError("Gap evidence disagrees with the pinned source or contract.")
    items = {item.requirement_id: item for item in matrix.items}
    enterprise = matrix.rules_version in {
        "gap-rules-1.12", "gap-rules-1.13", "gap-rules-1.14", "gap-rules-1.15",
        "gap-rules-1.16", "gap-rules-1.17", "gap-rules-1.18",
                "gap-rules-1.19", "gap-rules-1.20", "gap-rules-1.21", "gap-rules-1.22",
                "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"
    }
    declared: dict[str, list[tuple[str, int, int]]] = {}
    if enterprise:
        from app.services.ai.base import AIProvenanceError
        expected_rows = extract_canonical_requirements(spec, include_unspecified_auth=False)
        expected_ids = {req.requirement_id for req in expected_rows}
        if len(items) != len(matrix.items) or set(items) != expected_ids:
            raise AIProvenanceError("The gap matrix does not account for the pinned contract.")
        if matrix.summary.total_requirements != len(items) or any(
            getattr(matrix.summary, status) != n
            for status,n in Counter(item.status for item in items.values()).items()
        ):
            raise AIProvenanceError("The gap summary disagrees with its requirement rows.")
        if cap.repository_index:
            if cap.repository_index.snapshot_hash != cap.snapshot_hash:
                raise AIProvenanceError("Repository index does not match the selected snapshot.")
            for sym in cap.repository_index.symbols:
                if sym.kind in {"class","function","method"}:
                    declared.setdefault(sym.name, []).append((sym.path,sym.start,sym.end))
    actionable = {rid: item for rid, item in items.items() if item.actionable}
    # Replay can run today's matcher over a legacy map that has no call-site IDs.
    call_aware = (
        matrix.rules_version in {
            "gap-rules-1.9", "gap-rules-1.10", "gap-rules-1.11", "gap-rules-1.12", "gap-rules-1.13",
            "gap-rules-1.14", "gap-rules-1.15", "gap-rules-1.16", "gap-rules-1.17",
                "gap-rules-1.18",
                "gap-rules-1.19", "gap-rules-1.20", "gap-rules-1.21", "gap-rules-1.22",
                "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"
        }
        and not cap.external_http_clients
    ) or any(client.call_site_id for client in cap.external_http_clients)
    documented_endpoints = {
        (ep.method.upper(), normalize_api_path(ep.path)[0]): ep for ep in spec.endpoints
    }
    operations: dict[str, tuple[str, str]] = {}
    human_decisions: dict[str, dict[str, str]] = {}
    body_constraints: dict[str, tuple[str, ...]] = {}
    for req in extract_canonical_requirements(spec):
        if req.requirement_id in actionable:
            for conflict in req.related_conflicts:
                if (
                    conflict in matrix.unresolved_doc_conflicts
                    and (decision := _human_decision(conflict))
                ):
                    human_decisions.setdefault(req.requirement_id, {})[conflict.fact_key] = decision
        method = req.metadata.get("method")
        path = (
            req.metadata.get("norm_path")
            or req.metadata.get("raw_path")
            or req.metadata.get("path")
        )
        if isinstance(method, str) and isinstance(path, str):
            operations[req.requirement_id] = (method.upper(), normalize_api_path(path)[0])
        schemas = req.metadata.get("body_schemas", [])
        if len(schemas) == 1:
            rules = _body_constraints(
                schemas[0], include_enum=matrix.rules_version in {
                    "gap-rules-1.11", "gap-rules-1.12", "gap-rules-1.13",
            "gap-rules-1.14", "gap-rules-1.15", "gap-rules-1.16", "gap-rules-1.17",
                "gap-rules-1.18",
                "gap-rules-1.19", "gap-rules-1.20", "gap-rules-1.21", "gap-rules-1.22",
                "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"
                }
            )
            if rules and (call_aware or any("[]" in rule or rule.count(".") > 1 for rule in rules)):
                body_constraints[req.requirement_id] = tuple(dict.fromkeys(rules))

    index = build_capability_index(cap)
    by_operation: dict[tuple[str, str], set[ScopeAnchor]] = {}
    client_index = dict(zip(index.http_client_ids, cap.external_http_clients, strict=True))
    inbound_index = dict(zip(index.route_ids, cap.routes, strict=True))
    response_index = dict(zip(index.response_ids, cap.responses_and_errors, strict=True))
    response_scope: dict[str, set[ScopeAnchor]] = {}
    continuation_by_requirement: dict[str, set[str]] = {}
    operation_by_client_symbol: dict[str, set[tuple[str, str]]] = {}
    wrong_methods: dict[str, set[str]] = {}
    outbound_operations: set[tuple[str, str]] = set()
    provider_anchors: set[ScopeAnchor] = set()
    calls_by_operation: dict[tuple[str, str], dict[str, OutboundOperationEvidence]] = {}
    candidates_by_operation: dict[tuple[str, str], dict[str, OutboundOperationEvidence]] = {}
    for rid, known_operation in operations.items():
        if (item := items.get(rid)) is None:
            continue
        inbound = known_operation[1].startswith(("/webhook", "/webhooks"))
        cited_calls = {call.capability_id: call for call in item.outbound_operations}
        if item.service_spec_fact.spec_section == "endpoints":
            candidates_by_operation[known_operation] = {
                call.call_site_id: call for call in cited_calls.values()
                if call.mapping == "unresolved" and call.http_method == known_operation[0]
            }
        for ref in item.matched_capabilities:
            evidence = []
            symbol = ""
            destination = by_operation.setdefault(known_operation, set())
            actual_method = ""
            wrong_method = False
            if not inbound and (client := client_index.get(ref.capability_id)) is not None:
                if client.curl_defect:
                    if item.matching_rule_id not in curl_repairs.RULES or not call_aware:
                        continue
                    destination = response_scope.setdefault(rid, set())
                signals = set(ref.match_signals)
                actual_method = (client.http_method or "").upper()
                wrong_method = (
                    rid in actionable
                    and item.status == "conflicting_implementation"
                    and item.matching_rule_id == "RULE-EP-WRONG-METHOD"
                    and {"outbound_http_target_match", "http_method_mismatch"} <= signals
                    and bool(actual_method)
                    and actual_method != known_operation[0]
                    and client.confidence == "documented"
                    and client.implementation_status == "explicitly_implemented"
                )
                preserves_bearer = (
                    item.matching_rule_id == "RULE-EPAUTH-WRONG-METHOD"
                    and "bearer_on_wrong_method" in signals
                    and actual_method != known_operation[0]
                    and client.bearer_token
                    and client.confidence == "documented"
                    and client.implementation_status == "explicitly_implemented"
                )
                if not (wrong_method or preserves_bearer) and (
                    not signals
                    & {
                        "http_method_exact",
                        "outbound_http_request_target",
                        "outbound_json_decode",
                        "outbound_auth_header_hint",
                        "outbound_header_hint_match",
                    }
                    or actual_method != known_operation[0]
                ):
                    continue
                if client.callable_reachability or (client.is_dynamic_target and not (
                    call_aware and matrix.rules_version in {
                        "gap-rules-1.13", "gap-rules-1.14", "gap-rules-1.15",
                        "gap-rules-1.16", "gap-rules-1.17", "gap-rules-1.18",
                "gap-rules-1.19", "gap-rules-1.20", "gap-rules-1.21", "gap-rules-1.22",
                "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"
                    }
                    and ref.capability_id in cited_calls
                    and cited_calls[ref.capability_id].mapping == "verified"
                )):
                    continue
                if call_aware:
                    call = cited_calls.get(ref.capability_id)
                    if (
                        call is None
                        or call.call_site_id != client.call_site_id
                        or call.call_source not in client.evidence
                        or not call.receiver
                        or (call.mapping != "verified" and not (wrong_method or preserves_bearer))
                    ):
                        continue
                    if call.mapping == "verified":
                        calls_by_operation.setdefault(known_operation, {})[call.call_site_id] = call
                    if wrong_method or preserves_bearer:
                        destination = response_scope.setdefault(rid, set())
                elif (
                    wrong_method
                    or preserves_bearer
                    or client.client_library == "unknown"
                    or client.confidence != "documented"
                    or client.implementation_status != "explicitly_implemented"
                ):
                    # Legacy heuristics and method mismatches cannot authorize a correction.
                    continue
                if not (wrong_method or preserves_bearer):
                    outbound_operations.add(known_operation)
                symbol = (client.caller_symbol or "").lstrip("\\")
                if item.service_spec_fact.spec_section == "endpoints":
                    operation_by_client_symbol.setdefault(symbol.casefold(), set()).add(
                        known_operation
                    )
                evidence = client.evidence
            elif (
                (response_cap := response_index.get(ref.capability_id)) is not None
                and response_cap.upstream_client_symbol
                and {"upstream_status_comparison", "upstream_status_proxy"} & set(ref.match_signals)
            ):
                destination = response_scope.setdefault(rid, set())
                symbol = (response_cap.handler_symbol or "").lstrip("\\")
                evidence = response_cap.evidence
            elif inbound and (route := inbound_index.get(ref.capability_id)) is not None:
                if "http_method_exact" not in ref.match_signals or route.is_dynamic_path:
                    continue
                symbol = (route.handler_symbol or "").lstrip("\\")
                evidence = route.evidence
            if not _SYMBOL.fullmatch(symbol):
                continue
            for ev in evidence:
                if (
                    ev.file_path in repository_files
                    and safe_php_path(ev.file_path)
                    and not is_phpunit_test_path(ev.file_path)
                    and (ev.symbol_name or "").lstrip("\\") == symbol
                ):
                    if enterprise and cap.repository_index:
                        matches = declared.get(symbol, [])
                        if len(matches)!=1 or matches[0][0]!=ev.file_path or not (
                            matches[0][1] <= ev.line_start <= ev.line_end <= matches[0][2]
                        ):
                            continue
                    anchor = ScopeAnchor(ev.file_path, symbol, ref.capability_id)
                    destination.add(anchor)
                    linked_response = response_index.get(ref.capability_id)
                    if linked_response and linked_response.continuation_client_symbol:
                        expected = set(item.service_spec_fact.details_json.get("status_codes", []))
                        if any(
                            code.startswith("2") and code not in expected
                            for code in linked_response.status_codes
                        ):
                            continuation_by_requirement.setdefault(rid, set()).add(
                                linked_response.continuation_client_symbol.lstrip("\\").casefold()
                            )
                    if wrong_method:
                        wrong_methods.setdefault(rid, set()).add(actual_method)
                    if not inbound and ref.capability_id in client_index:
                        provider_anchors.add(anchor)

    roots = {
        operations[rid]: rid
        for rid, item in actionable.items()
        if item.service_spec_fact.spec_section == "endpoints" and rid in operations
    }
    responses = {
        operations[rid]: rid
        for rid, item in actionable.items()
        if item.service_spec_fact.spec_section == "endpoints.responses" and rid in operations
    }
    scopes: dict[str, tuple[ScopeAnchor, ...]] = {}
    prerequisites: list[PlanRequirementEdge] = []
    unbound_continuations: set[str] = set()
    outbound_symbols = {
        (client.caller_symbol or "").lstrip("\\").casefold() for client in client_index.values()
    }

    def anchor_sort(anchor: ScopeAnchor) -> tuple[str, str, str]:
        return anchor.file_path, anchor.symbol, anchor.evidence_id

    for rid, item in actionable.items():
        op = operations.get(rid)
        section = item.service_spec_fact.spec_section
        if op is None or section not in _SUPPORTED_SECTIONS:
            continue
        exact = response_scope.get(rid) or by_operation.get(op, set())
        if item.matching_rule_id.startswith("RULE-FLOW-"):
            exact = response_scope.get(rid, set())
        anchors_for_row = tuple(sorted(exact, key=anchor_sort))
        if (item.matching_rule_id == "RULE-RESP-TYPED-GUARDS"
                and len({(a.file_path, a.symbol) for a in anchors_for_row}) == 1
                and rid in response_scope):
            # One edit location, multiple guards. Keep every citation on the matrix row.
            anchors_for_row = anchors_for_row[:1]
        scopes[rid] = anchors_for_row
        if section != "endpoints" and op not in outbound_operations and (root := roots.get(op)):
            prerequisites.append(
                PlanRequirementEdge(
                    requirement_id=rid, prerequisite_id=root, basis="outbound_operation"
                )
            )
        if section == "endpoints.responses.schemas" and (response := responses.get(op)):
            prerequisites.append(
                PlanRequirementEdge(
                    requirement_id=rid, prerequisite_id=response, basis="response_status"
                )
            )
        downstream = set()
        for symbol in continuation_by_requirement.get(rid, set()) & outbound_symbols:
            linked = operation_by_client_symbol.get(symbol, set()) - {op}
            if not linked:
                unbound_continuations.add(rid)
            downstream.update(linked)
        prerequisites.extend(
            PlanRequirementEdge(
                requirement_id=rid, prerequisite_id=other, basis="success_continuation"
            )
            for other in sorted(actionable)
            if other != rid and operations.get(other) in downstream
        )

    handoffs = {}
    if operations:
        for rid, op in sorted(operations.items()):
            if (item := items.get(rid)) is None:
                continue
            inherited = calls_by_operation.get(op, {})
            calls = {
                **candidates_by_operation.get(op, {}),
                **inherited,
                **{call.call_site_id: call for call in item.outbound_operations},
            }
            details = item.service_spec_fact.details_json
            fields = {str(f) for f in details.get("required_fields", [])}
            fields.update(
                rule.removeprefix("$.").removesuffix(" required")
                for rule in body_constraints.get(rid, ())
                if rule.startswith("$.") and rule.endswith(" required")
            )
            if enterprise:
                # A required child of an optional parent is not unconditionally required.
                from app.services.planning.gap_matcher import _nested_required_payload_paths
                fields = set(details.get("required_fields", []))
                doc_ep = documented_endpoints.get(op)
                if (
                    item.service_spec_fact.spec_section == "endpoints.request"
                    and doc_ep and doc_ep.request_body
                ):
                    shapes = list(doc_ep.request_body.schemas_by_content_type.values())
                    if len(shapes)==1:
                        fields.update(_nested_required_payload_paths(shapes[0]))
                if item.matching_rule_id == "RULE-EVIDENCE-INCOMPLETE":
                    fields.clear()
            verified_paths = [set(call.payload_paths) for call in inherited.values()]
            mapped = set.intersection(*verified_paths) if verified_paths else set()
            payload_sources = {}
            for call in calls.values():
                client = client_index.get(call.capability_id)
                flow = (
                    client.outbound_flow
                    if client and client.call_site_id == call.call_site_id else None
                )
                if flow and flow.payload_sources:
                    payload_sources[call.call_site_id] = flow.payload_sources
            endpoint = documented_endpoints.get(op)
            handoffs[rid] = PlanOperationHandoff(
                operation=f"{op[0]} {endpoint.path if endpoint else op[1]}",
                operation_id=endpoint.operation_id if endpoint else None,
                gap_status=item.status,
                calls=[
                    call.model_copy(update={
                        "call_source": call.call_source.model_copy(update={"excerpt": None}),
                        "invocation_sources": [
                            source.model_copy(update={"excerpt": None})
                            for source in call.invocation_sources
                        ],
                    })
                    for _, call in sorted(calls.items())
                ],
                missing_payload_fields=sorted(fields - mapped),
                payload_sources=payload_sources,
                documented_constraints=list(body_constraints.get(rid, ())),
                uncertainty=[redact_string(note) for note in item.uncertainty_notes],
            )
    packages = {p.name.casefold() for p in cap.framework_detection.composer_packages}
    return PlanFacts(
        actionable,
        operations,
        scopes,
        tuple(sorted(provider_anchors, key=anchor_sort)),
        tuple(prerequisites),
        frozenset(repository_files),
        frozenset(rid for rid, methods in wrong_methods.items() if len(methods) == 1),
        body_constraints,
        frozenset(unbound_continuations),
        documented_endpoints,
        {rid: next(iter(methods)) for rid, methods in wrong_methods.items() if len(methods) == 1},
        handoffs,
        human_decisions,
        declared_runner=declared_runner(packages),
    )


def validation_assertions(item: GapItem, operation: tuple[str, str]) -> set[str]:
    method, path = operation
    fact = item.service_spec_fact
    d: dict[str, Any] = fact.details_json
    checks = {f"request:{method} {path}"}
    if fact.spec_section == "endpoints.request":
        checks.update(
            f"field:{field}" for field in (d.get("required_fields") or d.get("all_fields", []))
        )
    elif fact.spec_section == "endpoints.auth":
        checks.update(f"auth:{name}" for name in d.get("auth_scheme_names", []))
        checks.add("auth:required")
    elif fact.spec_section == "endpoints.responses":
        checks.update(f"status:{status}" for status in d.get("status_codes", []))
    elif fact.spec_section == "endpoints.responses.schemas":
        checks.update((f"status:{d['status_code']}", f"schema:{d['media_type']}"))
    elif fact.spec_section == "required_headers":
        checks.add(f"header:{d['header_name']}")
    elif fact.spec_section == "endpoints.parameters":
        checks.add(f"parameter:{d['location']}:{d['name']}")
    return checks


def behavior_check(
    item: GapItem, operation: tuple[str, str], body_constraints: tuple[str, ...] = ()
) -> PlanBehaviorCheck:
    method, path = operation
    assertions = sorted(validation_assertions(item, operation))
    if item.matching_rule_id.startswith("RULE-FLOW-"):
        return PlanBehaviorCheck(
            requirement_id=item.requirement_id, assertions=assertions,
            scenario=f"Fake valid, null, incomplete and malformed JSON for {method} {path}.",
            expected_result=item.recommended_next_action + " Assert " + ", ".join(assertions) + ".",
        )
    if body_constraints:
        return PlanBehaviorCheck(
            requirement_id=item.requirement_id,
            assertions=assertions,
            scenario=f"Capture valid and invalid requests separately for {method} {path}.",
            expected_result=(
                "Valid input is sent with its documented structure. Missing required values, "
                "wrong types and out-of-range values are rejected before any outbound call. "
                f"Verify {', '.join(body_constraints)}. Assert {', '.join(assertions)}."
            ),
        )
    if item.matching_rule_id == "RULE-EPAUTH-WRONG-METHOD":
        return PlanBehaviorCheck(
            requirement_id=item.requirement_id,
            assertions=assertions,
            scenario=f"Capture the corrected {method} {path} request with a fake HTTP transport.",
            expected_result=(
                "The corrected request retains the existing configured Bearer token. "
                f"Assert {', '.join(assertions)}."
            ),
        )
    if item.service_spec_fact.spec_section == "endpoints.responses" and any(
        "upstream_status_proxy" in ref.match_signals for ref in item.matched_capabilities
    ):
        return PlanBehaviorCheck(
            requirement_id=item.requirement_id,
            assertions=assertions,
            scenario=f"Stub each documented response for {method} {path} at the HTTP boundary.",
            expected_result=(
                "Each provider status reaches the application response. Verify the documented "
                "success body and each documented error schema separately, preserving the "
                f"existing application response shape. Assert {', '.join(assertions)}."
            ),
        )
    if item.service_spec_fact.spec_section == "endpoints.responses" and any(
        "upstream_status_comparison" in ref.match_signals for ref in item.matched_capabilities
    ):
        statuses = item.service_spec_fact.details_json.get("status_codes", [])
        successes = ", ".join(str(code) for code in statuses if str(code).startswith("2"))
        errors = ", ".join(str(code) for code in statuses if str(code).startswith(("4", "5")))
        if successes and errors:
            success_body = (
                "Do not parse a body for HTTP 204."
                if successes == "204" else "Validate the documented response where specified."
            )
            return PlanBehaviorCheck(
                requirement_id=item.requirement_id,
                assertions=assertions,
                scenario=f"Stub each documented response separately for {method} {path}.",
                expected_result=(
                    f"HTTP {successes} takes the success branch. "
                     f"{success_body} "
                    f"HTTP {errors} stays on the failure path and does not advance as success."
                    f" Assert {', '.join(assertions)}."
                ),
            )
    return PlanBehaviorCheck(
        requirement_id=item.requirement_id,
        assertions=assertions,
        scenario=(f"Exercise {method} {path} offline using a fake transport or route harness."),
        expected_result="The test asserts "
        + ", ".join(assertions)
        + " against the documented contract.",
    )


def operation_label(rid: str, facts: PlanFacts) -> str | None:
    operation = facts.operation_keys.get(rid)
    if operation is None:
        return None
    endpoint = facts.documented_endpoints.get(operation)
    return f"{operation[0]} {endpoint.path if endpoint else operation[1]}"


def planned_behavior_check(rid: str, facts: PlanFacts) -> PlanBehaviorCheck:
    item = facts.actionable[rid]
    operation = facts.operation_keys[rid]
    handoff = facts.operation_evidence.get(rid)
    if target := facts.endpoint_targets.get(rid):
        return PlanBehaviorCheck(
            requirement_id=rid, assertions=sorted(validation_assertions(item, operation)),
            scenario=f"Call {target.scope.symbol} without any network or configuration.",
            expected_result=f"Return only the fixed {target.operation} target. Send zero requests.",
        )
    if item.matching_rule_id in curl_repairs.RULES:
        return curl_repairs.check(
            item, operation_label(rid, facts) or " ".join(operation),
            sorted(validation_assertions(item, operation)),
        )
    constraints = facts.body_constraints.get(rid, ())
    modern = handoff is not None and bool(handoff.calls)
    check = behavior_check(item, operation, () if modern else constraints)
    if (
        handoff and modern
        and item.service_spec_fact.spec_section == "endpoints.request" and constraints
    ):
        shown = ", ".join(constraints)
        details = shown if len(shown) <= 650 else "see the requirement's complete constraint list"
        missing = ", ".join(handoff.missing_payload_fields)
        missing_note = f" Verify fields {missing}." if missing and len(missing) <= 125 else ""
        return check.model_copy(update={
            "scenario": f"Capture the outbound body for {handoff.operation} with a fake transport.",
            "expected_result": (
                f"The request body meets these documented constraints: {details}. "
                "Verify any input guards separately before the consuming call." + missing_note
            ),
        })
    if handoff and modern and item.service_spec_fact.spec_section == "required_headers":
        header = item.service_spec_fact.details_json.get("header_name")
        guide = facts.guidance.get(rid)
        if (header == "Idempotency-Key" and guide
                and "'Idempotency-Key' => $reference," in guide.examples):
            return check.model_copy(update={
                "scenario": f"Capture a retry and a different booking for {handoff.operation}.",
                "expected_result": (
                    "Idempotency-Key equals $reference. Both attempts reuse the same key. "
                    "Never generate another random key on retry. A different booking has "
                    "a different reference and key. No key is logged "
                    "or exposed in diagnostics."
                ),
            })
        if str(header).lower() == "idempotency-key":
            return check.model_copy(update={
                "scenario": f"Fake a retry and a distinct operation on {handoff.operation}.",
                "expected_result": (
                    "Verify the documented Idempotency-Key source. Reuse the key across retries "
                    "of one logical operation, use a distinct key for another and never log it. "
                    "Check duplicate side effects and preserve unrelated headers."
                ),
            })
        return check.model_copy(update={
            "scenario": f"Capture the request for {handoff.operation} with a fake transport.",
            "expected_result": (
                f"The consuming request sends {header} on {handoff.operation} "
                "using the documented value source or a test value."
            ),
        })
    if rid not in facts.wrong_methods:
        return check
    endpoint = facts.documented_endpoints.get(operation)
    label = operation_label(rid, facts)
    wrong = facts.wrong_methods[rid]
    media = endpoint.request_body.content_types if endpoint and endpoint.request_body else []
    # This transport check does not disposition the documented payload fields or response statuses.
    json_check = (
        " Assert Content-Type application/json and decode the outbound body as a JSON object."
        if "application/json" in media
        else ""
    )
    return PlanBehaviorCheck(
        requirement_id=rid,
        assertions=check.assertions,
        scenario=f"Use a fake HTTP transport to capture one call for {label}.",
        expected_result=redact_string(
            f"The existing call sends {label} at the same documented path. "
            f"No {wrong} request is sent to that path.{json_check} "
            f"Assert {', '.join(check.assertions)}."
        ),
    )


def _new_file_supported(
    path: str, symbol: str, evidence_id: str, rid: str, facts: PlanFacts
) -> bool:
    item = facts.actionable[rid]
    if (
        is_phpunit_test_path(path)
        or rid in facts.operation_evidence
        or facts.scope_by_requirement.get(rid)
        or item.service_spec_fact.spec_section != "endpoints"
        or item.status != "missing"
        or not item.doc_evidence
        or "::" in symbol
    ):
        return False
    dest = PurePosixPath(path)
    if symbol.rsplit("\\", 1)[-1] != dest.stem:
        return False
    namespace = symbol.rpartition("\\")[0]
    if not namespace:
        return False
    return any(
        anchor.evidence_id == evidence_id
        and PurePosixPath(anchor.file_path).parent == dest.parent
        and anchor.symbol.split("::", 1)[0].rpartition("\\")[0] == namespace
        for anchor in facts.provider_client_anchors
    )


def implementation_summary(steps: int, investigations: int) -> str:
    return (
        f"{steps} implementation step{'s' if steps != 1 else ''} and "
        f"{investigations} investigation{'s' if investigations != 1 else ''}. "
        "See the review record for exact scope and any human deferrals."
    )


def validate_plan_review(
    draft: IntegrationPlanDraft,
    facts: PlanFacts,
    *,
    trusted_deferrals: tuple[ApprovedPlanDeferral, ...] = (),
    supporting_tests: tuple[SupportingTestScope, ...] | None = None,
) -> None:
    """Validate the server-owned record without changing approval or patch policy."""
    from app.services.ai.base import AIProvenanceError

    review = draft.plan_review
    if review is None:
        raise AIProvenanceError("New plans require a deterministic review record.")
    if tuple(review.analysis_notes) != facts.analysis_notes:
        raise AIProvenanceError("Analysis scope differs from the pinned repository index.")
    if review.operation_evidence != facts.operation_evidence:
        raise AIProvenanceError("Plan operation evidence differs from the pinned GapMatrix.")
    saved_tests = [test for step in review.steps for test in step.supporting_tests]
    if supporting_tests is not None and sorted(
        saved_tests, key=lambda test: test.file_path
    ) != sorted(supporting_tests, key=lambda test: test.file_path):
        raise AIProvenanceError("Supporting tests must match the explicit generation request.")
    if len({t.file_path.casefold() for t in saved_tests}) != len(saved_tests):
        raise AIProvenanceError("Supporting test paths must be unique across the plan.")
    production_paths = {s.file_path.casefold() for step in review.steps for s in step.scope}
    for test in saved_tests:
        if test.file_path.casefold() in production_paths:
            raise AIProvenanceError("Supporting test scope cannot also authorize production scope.")
        try:
            validate_supporting_test_path(
                test,
                set(facts.repository_files) | {
                    peer.file_path for peer in saved_tests if peer is not test
                },
            )
        except ValidationDomainError as exc:
            raise AIProvenanceError(str(exc)) from exc
    counts = Counter(row.requirement_id for row in review.dispositions)
    if counts != Counter(facts.actionable.keys()):
        missing = sorted(set(facts.actionable) - counts.keys())
        unknown = sorted(counts.keys() - facts.actionable.keys())
        duplicates = sorted(rid for rid, count in counts.items() if count > 1)
        raise AIProvenanceError(
            f"Expected exactly one disposition per actionable requirement. "
            f"Missing={missing}; unexpected={unknown}; duplicates={duplicates}."
        )
    if review.prerequisites != list(facts.prerequisites):
        raise AIProvenanceError(
            "Plan prerequisite records differ from the documented relationships."
        )

    if (
        tuple(review.approved_deferrals) != trusted_deferrals
        or len({row.requirement_id for row in trusted_deferrals}) != len(trusted_deferrals)
        or {row.requirement_id for row in trusted_deferrals}
        != {row.requirement_id for row in review.dispositions if row.kind == "deferred"}
    ):
        raise AIProvenanceError("A human-approved deferral needs an authenticated scope decision.")

    dispositions = {row.requirement_id: row for row in review.dispositions}
    if any(dispositions[row.requirement_id].reason != row.reason for row in trusted_deferrals):
        raise AIProvenanceError("The recorded deferral reason differs from the human decision.")
    steps = {step.step_id: step for step in draft.api_integration_steps}
    if facts.guidance and draft.executive_summary != implementation_summary(
        len(steps), sum(row.kind == "investigation" for row in review.dispositions)
    ):
        raise AIProvenanceError("Plan summary differs from the verified dispositions.")
    reviews = {step.step_id: step for step in review.steps}
    if (
        len(steps) != len(draft.api_integration_steps)
        or len({step.step_order for step in steps.values()}) != len(steps)
        or len(reviews) != len(review.steps)
        or reviews.keys() != steps.keys()
    ):
        raise AIProvenanceError(
            "Each patchable implementation step needs exactly one review record."
        )
    implementation: dict[str, str] = {}
    for rid, row in dispositions.items():
        if (
            row.kind == "deferral_proposed"
            and row.reason not in facts.human_decisions.get(rid, {}).values()
        ):
            raise AIProvenanceError(f"Deferral for {rid} lacks a pinned human decision.")
        if row.kind != "implementation":
            if row.step_id is not None:
                raise AIProvenanceError(
                    f"Non-implementation requirement {rid} cannot authorize a patch."
                )
        elif row.step_id is None or row.step_id not in steps or needs_investigation(rid, facts):
            raise AIProvenanceError(
                f"Requirement {rid} needs an investigation or a valid implementation step."
            )
        else:
            implementation[rid] = row.step_id

    proposed = {(p.file_path, p.action): p for p in draft.proposed_file_changes}
    if len(proposed) != len(draft.proposed_file_changes):
        raise AIProvenanceError("Duplicate proposed file changes cannot authorize execution.")
    used: set[tuple[str, str]] = set()
    occupied = {path.casefold() for path in facts.repository_files}
    create_paths = [p.casefold() for p, action in proposed if action == "create"]

    for sid, step in steps.items():
        rec = reviews[sid]
        target_ids = {rid for rid, step_id in implementation.items() if step_id == sid}
        if not target_ids or Counter(step.target_requirement_ids) != Counter(target_ids):
            raise AIProvenanceError(
                f"Step {sid} targets a requirement without its implementation disposition."
            )
        if any(test.requirement_id not in target_ids for test in rec.supporting_tests):
            raise AIProvenanceError("Supporting tests require an implementation in the same step.")
        if sum(len(test.test_methods) for test in rec.supporting_tests) > 50:
            raise AIProvenanceError("A step can name at most 50 supporting test methods.")
        if any(
            criterion not in step.acceptance_criteria
            for test in rec.supporting_tests for criterion in test.acceptance_by_method.values()
        ):
            raise AIProvenanceError("Each supporting test needs a recorded acceptance criterion.")
        if any(
            dep not in steps or steps[dep].step_order >= step.step_order for dep in step.depends_on
        ):
            raise AIProvenanceError(f"Step {sid} contains a reversed or unknown dependency.")
        if not step.acceptance_criteria or any(
            not value.strip() for value in step.acceptance_criteria
        ):
            raise AIProvenanceError(f"Step {sid} has incomplete acceptance criteria.")
        if Counter(check.requirement_id for check in rec.checks) != Counter(target_ids):
            raise AIProvenanceError(f"Step {sid} needs exactly one behavior check per requirement.")
        for check in rec.checks:
            rid = check.requirement_id
            expected = validation_assertions(facts.actionable[rid], facts.operation_keys[rid])
            required_check = planned_behavior_check(rid, facts)
            requires_exact_check = (
                rid in facts.operation_evidence
                or rid in facts.body_constraints
                or rid in facts.wrong_methods
                or facts.actionable[rid].matching_rule_id == "RULE-EPAUTH-WRONG-METHOD"
                or any(
                    {"upstream_status_comparison", "upstream_status_proxy"} & set(ref.match_signals)
                    for ref in facts.actionable[rid].matched_capabilities
                )
            )
            if (
                set(check.assertions) != expected
                or (requires_exact_check and check != required_check)
                or check.scenario == check.expected_result
                or not any(
                    check.expected_result in criterion for criterion in step.acceptance_criteria
                )
            ):
                raise AIProvenanceError(
                    f"Step {sid} has incomplete requirement-specific acceptance criteria for {rid}."
                )

        expected_guidance = {
            rid: facts.guidance[rid] for rid in target_ids if rid in facts.guidance
        }
        if rec.guidance != expected_guidance:
            raise AIProvenanceError(f"Step {sid} guidance differs from pinned evidence.")
        if expected_guidance:
            source_ids = {
                ref.source_id for rid in target_ids for ref in facts.actionable[rid].doc_evidence
            }
            if set(step.doc_source_ids) != source_ids:
                raise AIProvenanceError(f"Step {sid} cites unrelated documentation.")
        if Counter(scope.requirement_id for scope in rec.scope) != Counter(target_ids):
            raise AIProvenanceError(
                f"Step {sid} needs relevant file and symbol scope for each requirement."
            )
        if set(step.affected_files) != {scope.file_path for scope in rec.scope}:
            raise AIProvenanceError(f"Step {sid} has an affected file outside its verified scope.")
        for scope in rec.scope:
            path, symbol, rid = scope.file_path, scope.symbol, scope.requirement_id
            if not safe_php_path(path) or not _SYMBOL.fullmatch(symbol):
                raise AIProvenanceError(f"Unsafe PHP file or symbol in step {sid}.")
            target = facts.endpoint_targets.get(rid)
            if target and (
                scope != target.scope or rec.supporting_tests != [target.test]
                or target_ids != {rid} or proposed.get((path, "create")) != target.proposal
                or step.title != target.title or step.description != target.description
                or step.depends_on or step.acceptance_criteria != [
                    planned_behavior_check(rid, facts).expected_result,
                    *target.test.acceptance_by_method.values(),
                ]
                or step.doc_source_ids != sorted(
                    {e.source_id for e in facts.actionable[rid].doc_evidence}
                )
                or facts.operation_evidence[rid].calls or facts.scope_by_requirement.get(rid)
                or facts.actionable[rid].status != "missing"
            ):
                raise AIProvenanceError("Offline endpoint target differs from its pinned scope.")
            if scope.action == "modify":
                anchors = facts.scope_by_requirement.get(rid, ())
                if (
                    ScopeAnchor(path, symbol, scope.evidence_id) not in anchors
                    or (rid in facts.operation_evidence and len(anchors) != 1)
                ):
                    raise AIProvenanceError(
                        f"Irrelevant or unknown PHP file/symbol for {rid}: {path} {symbol}."
                    )
                if (path, "modify") in proposed:
                    used.add((path, "modify"))
            else:
                change = proposed.get((path, scope.action))
                folded = path.casefold()
                peers = occupied | set(create_paths)
                if (
                    change is None
                    or rid not in change.requirement_ids
                    or set(change.requirement_ids) - target_ids
                    or not change.summary.strip()
                    or create_paths.count(folded) != 1
                    or folded in occupied
                    or any(
                        other.startswith(folded + "/") or folded.startswith(other + "/")
                        for other in peers
                    )
                    or (target is None and not _new_file_supported(
                        path, symbol, scope.evidence_id, rid, facts
                    ))
                ):
                    raise AIProvenanceError(f"Unjustified new PHP file for {rid}: {path}.")
                used.add((path, "create"))
        for key, change in proposed.items():
            # Requirement-scoped file proposals can also authorize execution.
            if set(change.requirement_ids).issubset(target_ids) and any(
                not any(
                    (scope.file_path, scope.action) == key and scope.requirement_id == rid
                    for scope in rec.scope
                )
                for rid in change.requirement_ids
            ):
                raise AIProvenanceError(
                    f"Step {sid} has a file proposal outside its verified scope."
                )

    if used != proposed.keys():
        raise AIProvenanceError("Unbound file proposals cannot authorize execution.")

    def ancestors(sid: str) -> set[str]:
        found: set[str] = set()
        pending = list(steps[sid].depends_on)
        while pending:
            dep = pending.pop()
            if dep not in found:
                found.add(dep)
                pending.extend(steps[dep].depends_on)
        return found

    for edge in facts.prerequisites:
        if (dependent := implementation.get(edge.requirement_id)) is None:
            continue
        parent = implementation.get(edge.prerequisite_id)
        if parent != dependent and parent not in ancestors(dependent):
            raise AIProvenanceError(
                f"Step {dependent} lacks the required prerequisite {edge.prerequisite_id}."
            )
