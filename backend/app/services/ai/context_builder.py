"""Secure, budgeted, redacting context builder for untrusted doc & PHP source artifacts."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.services.ai.operation_packets import SectionStore
    from app.services.planning.plan_review import PlanFacts

from app.core.logging import redact_string
from app.schemas.ai import DeveloperGuidance, PlanOperationHandoff
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import EndpointSpec, EvidenceRef, ServiceSpec
from app.schemas.planning import GapMatrix, GapStatus
from app.services.ai.base import AIContextOverflowError
from app.services.ai.prompt_data import untrusted_prompt_block
from app.services.analysis.redaction import redact_php_evidence

_UNTRUSTED_CLOSE_TAG_RE = re.compile(r"</?\s*untrusted_source_data\b[^>]*>", re.IGNORECASE)

_STATUS_PRIORITY: dict[GapStatus, int] = {
    "conflicting_implementation": 0,
    "missing": 1,
    "partially_implemented": 2,
    "requires_investigation": 3,
    "undetermined": 4,
    "already_implemented": 5,
}


def _scrub_untrusted_text(raw: str | None, *, max_len: int = 300) -> str:
    """Apply double secret redaction and neutralize delimiter-escape tags."""
    if not raw:
        return ""
    cleaned = redact_string(raw)
    cleaned = redact_php_evidence(cleaned, max_length=max_len * 2) or ""
    cleaned = _UNTRUSTED_CLOSE_TAG_RE.sub("[ESCAPED_DELIMITER]", cleaned)
    cleaned = cleaned.replace("\x00", "").strip()
    if len(cleaned) > max_len:
        return cleaned[: max_len - 3] + "..."
    return cleaned


def _pool_repeated_evidence(brief: dict[str, Any]) -> dict[str, Any]:
    """Intern identical, already-scrubbed lists. Never merge requirement decisions.

    Only server-created fields of known list type can contain a reference.
    Free text, labels, human decisions and security flags remain literal.
    """
    from collections import Counter

    rows: list[dict[str, Any]] = []
    slots: list[tuple[dict[str, Any], str, str]] = []
    for item in brief["gap_items"]:
        row = dict(item)
        rows.append(row)
        if isinstance(row.get("contract_evidence"), list):
            slots.append((row, "contract_evidence", json.dumps(row["contract_evidence"])))
        if isinstance(row.get("implementation_context"), dict):
            guidance = dict(row["implementation_context"])
            row["implementation_context"] = guidance
            slots.extend(
                (guidance, key, json.dumps(values))
                for key, values in guidance.items() if isinstance(values, list)
            )
    counts = Counter(value for _, _, value in slots)
    shared: dict[str, str] = {}
    pool: dict[str, Any] = {}
    for record, key, value in slots:
        if counts[value] < 2 or len(value) < 80:
            continue
        alias = shared.setdefault(value, f"E{len(shared) + 1}")
        pool[alias] = record[key]
        record[key] = {"evidence_ref": alias}
    if not pool:
        return brief
    return {
        **brief,
        "gap_items": rows,
        "shared_evidence": pool,
        "reference_format": (
            "Each evidence_ref in contract_evidence or implementation_context stands for "
            "the complete list at shared_evidence[ref]. References do not imply shared scope."
        ),
    }


def _estimate_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


def _schema_notes(schema: dict[str, Any]) -> dict[str, str]:
    """Carry bounded prose with JSON Pointers relative to the referenced schema."""
    stack = [("", schema)]
    notes: dict[str, str] = {}
    for _ in range(32):
        if not stack or len(notes) == 6:
            break
        pointer, node = stack.pop()
        if isinstance(node.get("description"), str):
            notes[_scrub_untrusted_text(pointer)] = _scrub_untrusted_text(
                node["description"], max_len=180,
            )
        if isinstance(node.get("items"), dict):
            stack.append((f"{pointer}/items", node["items"]))
        properties = node.get("properties")
        if isinstance(properties, dict):
            for name in reversed(sorted(properties)[:16]):
                if isinstance(properties[name], dict):
                    escaped = name.replace("~", "~0").replace("/", "~1")
                    stack.append((f"{pointer}/properties/{escaped}", properties[name]))
    return notes


def _operation_prose(endpoint: EndpointSpec) -> dict[str, Any]:
    request = endpoint.request_body
    return {
        "operation": _scrub_untrusted_text(f"{endpoint.method.upper()} {endpoint.path}"),
        "source_pointers": [_source_pointer(ref) for ref in endpoint.evidence[:2]],
        "source_excerpts": [
            _scrub_untrusted_text(ref.excerpt, max_len=220) for ref in endpoint.evidence[:2]
        ],
        "summary": _scrub_untrusted_text(endpoint.summary),
        "description": _scrub_untrusted_text(endpoint.description),
        "parameters": [
            {
                "name": _scrub_untrusted_text(param.name),
                "in": param.location,
                "description": _scrub_untrusted_text(param.description),
                "schema_notes": _schema_notes(param.schema_def),
                "source_pointers": [_source_pointer(ref) for ref in param.evidence[:2]],
            }
            for param in endpoint.parameters[:12]
        ],
        "request_description": _scrub_untrusted_text(request.description) if request else "",
        "request_schema_notes": {
            _scrub_untrusted_text(media_type): _schema_notes(schema)
            for media_type, schema in sorted(request.schemas_by_content_type.items())[:3]
        } if request else {},
        "responses": [
            {
                "status": _scrub_untrusted_text(response.status_code),
                "description": _scrub_untrusted_text(response.description),
                "schema_notes": {
                    _scrub_untrusted_text(media_type): _schema_notes(schema)
                    for media_type, schema in sorted(response.schemas_by_content_type.items())[:3]
                },
            }
            for response in endpoint.responses[:8]
        ],
    }


def _select_operation_notes(
    endpoints: list[EndpointSpec], prioritized_operations: Iterable[str], limit: int,
) -> list[EndpointSpec]:
    """Retain high-priority consuming operations before unrelated document prose."""
    priority = {key: index for index, key in enumerate(dict.fromkeys(prioritized_operations))}
    return sorted(
        endpoints,
        key=lambda endpoint: priority.get(
            f"{endpoint.method.upper()} {endpoint.path}", len(priority),
        ),
    )[:limit]


def _source_pointer(ref: EvidenceRef) -> list[str | int | None]:
    return [
        _scrub_untrusted_text(ref.source_id), _scrub_untrusted_text(ref.schema_path),
        ref.line_start, ref.page_number,
    ]


def _contract_summary(endpoint: EndpointSpec, *, compact: bool) -> dict[str, Any]:
    """Select documented contract facts for a single method and path."""
    parameter_limit = 8 if compact else 20
    response_limit = 8 if compact else 20
    request = endpoint.request_body
    return {
        "operation": f"{endpoint.method.upper()} {_scrub_untrusted_text(endpoint.path)}",
        "operation_id": _scrub_untrusted_text(endpoint.operation_id),
        "auth": [_scrub_untrusted_text(name) for name in endpoint.auth_scheme_names],
        "parameters": [
            {
                "name": _scrub_untrusted_text(param.name),
                "in": _scrub_untrusted_text(param.location),
                "required": param.required,
                "type": _scrub_untrusted_text(str(param.schema_def.get("type", ""))),
            }
            for param in endpoint.parameters[:parameter_limit]
        ],
        "parameter_count": len(endpoint.parameters),
        "request_body": None if request is None else {
            "required": request.required,
            "media_types": [_scrub_untrusted_text(name) for name in request.content_types],
            "schema_defined": bool(request.schemas_by_content_type),
        },
        "responses": [
            {
                "status": _scrub_untrusted_text(response.status_code),
                "error": response.is_error,
                "media_types": [_scrub_untrusted_text(name) for name in response.content_types],
                "body_defined": bool(response.schemas_by_content_type),
            }
            for response in endpoint.responses[:response_limit]
        ],
        "response_count": len(endpoint.responses),
    }


@dataclass(frozen=True, slots=True)
class BuiltPlanningContext:
    """Redacted, delimiter-framed prompt payload plus deterministic provenance allowlists."""

    user_content: str
    char_count: int
    estimated_input_tokens: int
    truncated: bool
    omitted_fields: tuple[str, ...]
    truncation_reasons: tuple[str, ...]
    valid_requirement_ids: frozenset[str]
    expected_gap_statuses: dict[str, GapStatus]
    valid_doc_source_ids: frozenset[str]
    valid_repo_files: frozenset[str]
    expected_repo_source_id: str
    operation_aware: bool = False
    evidence_manifest: tuple[str, ...] = ()


def build_secure_planning_context(
    *,
    integration_title: str,
    integration_goal: str,
    spec: ServiceSpec,
    capability_map: CapabilityMap,
    gap_matrix: GapMatrix,
    operation_evidence: Mapping[str, PlanOperationHandoff] | None = None,
    developer_guidance: Mapping[str, DeveloperGuidance] | None = None,
    planning_facts: PlanFacts | None = None,
    human_decisions: Mapping[str, Mapping[str, str]] | None = None,
    repo_manifest_files: Iterable[str] = (),
    valid_doc_source_ids: Iterable[str] = (),
    max_context_chars: int = 32_000,
    max_input_tokens: int = 8_000,
    context_version: str = "legacy",
    section_store: SectionStore | None = None,
) -> BuiltPlanningContext:
    """Assemble redacted, untrusted-delimited context respecting strict character & token caps."""
    if max_context_chars < 500 or max_input_tokens < 125:
        raise AIContextOverflowError("Configured context/token budget is too small for planning.")
    if context_version not in {"legacy", "legacy-framed", "review-v2", "review-v3"}:
        raise ValueError("Unknown planning context version.")
    reviewed = context_version in {"review-v2", "review-v3"}
    framed = context_version in {"legacy-framed", "review-v3"}

    resolved_doc_ids = sorted(
        {str(s) for s in valid_doc_source_ids if s}
        | {str(s.get("source_id")) for s in spec.source_summary if s.get("source_id")}
        | {ev.source_id for item in gap_matrix.items for ev in item.doc_evidence}
    )

    resolved_repo_files = sorted(
        {str(f) for f in repo_manifest_files if f}
        | {c.file_path for c in capability_map.controllers if c.file_path}
        | {s.file_path for s in capability_map.services if s.file_path}
        | {r.file_path for item in gap_matrix.items for r in item.code_evidence}
    )

    indexed = capability_map.repository_index
    if indexed:
        sites = {ref.file_path for item in gap_matrix.items for ref in item.code_evidence}
        symbols = {ref.symbol_name for item in gap_matrix.items for ref in item.code_evidence}
        related = {e.path for e in indexed.edges if e.target in symbols}
        tests = {t.file_path for t in capability_map.http_fake_tests}
        resolved_repo_files.sort(
            key=lambda p: 0 if p in sites else 1 if p in related else 2 if p in tests else 3
        )
    ordered_gaps = sorted(
        gap_matrix.items,
        key=lambda item: (_STATUS_PRIORITY.get(item.status, 9), item.requirement_id),
    )
    actionable_gaps = [item for item in ordered_gaps if item.actionable]

    valid_req_ids = frozenset(item.requirement_id for item in ordered_gaps)
    expected_statuses: dict[str, GapStatus] = {
        item.requirement_id: item.status for item in ordered_gaps
    }

    truncated = False
    omitted_fields: list[str] = []
    truncation_reasons: list[str] = []

    def _serialize_brief(
        *,
        max_gaps: int,
        include_excerpts: bool,
        max_endpoints: int,
        max_repo_routes: int,
        compact: bool = False,
    ) -> str:
        gap_payload: list[dict[str, Any]] = []
        visible_gaps = actionable_gaps if compact else ordered_gaps
        operation_keys: set[str] = set()
        for idx, item in enumerate(visible_gaps):
            if idx >= max_gaps:
                break
            entry: dict[str, Any] = {
                "requirement_id": item.requirement_id,
                "category": item.category,
                "status": item.status,
                "confidence": item.confidence,
                "risk_level": item.risk_level,
                "matching_rule_id": item.matching_rule_id,
                "description": _scrub_untrusted_text(item.requirement_description, max_len=240),
                "next_action": _scrub_untrusted_text(item.recommended_next_action, max_len=240),
                "explanation": _scrub_untrusted_text(item.explanation, max_len=260),
                "doc_source_ids": sorted({ev.source_id for ev in item.doc_evidence}),
                "code_files": sorted({ce.file_path for ce in item.code_evidence}),
            }
            if gap_matrix.rules_version in {"gap-rules-1.19", "gap-rules-1.20",
                "gap-rules-1.21", "gap-rules-1.22", "gap-rules-1.23", "gap-rules-1.24",
                    "gap-rules-1.25", "gap-rules-1.26"} and (
                item.matching_rule_id == "RULE-REQUEST-TRACE"
                or item.uncertainty_notes and item.category in {"endpoint", "request_parameter"}
            ):
                source_fact = item.explanation + " " + " ".join(item.uncertainty_notes)
                if len(source_fact) > 4000:
                    raise AIContextOverflowError("Required operation evidence exceeds safe limit.")
                entry["source_fact"] = _scrub_untrusted_text(source_fact, max_len=4000)
            if (
                indexed and reviewed and planning_facts
                and item.requirement_id in planning_facts.actionable
            ):
                from app.services.planning.plan_review import (
                    needs_investigation,
                    validation_assertions,
                )
                rid = item.requirement_id
                anchors = planning_facts.scope_by_requirement.get(rid, ())
                if target := planning_facts.endpoint_targets.get(rid):
                    entry["new_target"] = target.scope.file_path
                    entry["check_targets"] = [f"request:{target.operation}"]
                elif needs_investigation(rid, planning_facts) or len(anchors) != 1:
                    entry["review_only"] = True
                else:
                    op = planning_facts.operation_keys[rid]
                    entry["candidate_file"] = _scrub_untrusted_text(anchors[0].file_path)
                    entry["candidate_symbol"] = _scrub_untrusted_text(anchors[0].symbol)
                    entry["check_targets"] = [
                        _scrub_untrusted_text(rule)
                        for rule in sorted(validation_assertions(item, op))
                    ]
            handoff = operation_evidence.get(item.requirement_id) if operation_evidence else None
            calls = handoff.calls if handoff else item.outbound_operations
            if handoff:
                entry["operation"] = _scrub_untrusted_text(handoff.operation)
                if handoff.operation_id:
                    entry["operation_id"] = _scrub_untrusted_text(handoff.operation_id)
                if handoff.missing_payload_fields:
                    entry["unmapped_payload_fields"] = [
                        _scrub_untrusted_text(path) for path in handoff.missing_payload_fields[:10]
                    ]
                if reviewed:
                    operation_keys.add(handoff.operation)
                    entry["documented_constraints"] = [
                        _scrub_untrusted_text(value)
                        for value in handoff.documented_constraints[:16]
                    ]
                    entry["documented_constraint_count"] = len(handoff.documented_constraints)
                    entry["uncertainty"] = [
                        _scrub_untrusted_text(value) for value in handoff.uncertainty[:6]
                    ]
                    entry["uncertainty_count"] = len(handoff.uncertainty)
            if reviewed:
                guide = developer_guidance.get(item.requirement_id) if developer_guidance else None
                if guide and max_endpoints:
                    entry["implementation_context"] = {
                        key: [_scrub_untrusted_text(value) for value in values[:4]]
                        for key, values in (
                            ("current", guide.current), ("related_read_only", guide.related),
                            ("response_contract", guide.responses), ("tests", guide.testing),
                            ("proposed_mapping", guide.examples),
                            ("existing_php_mappings", guide.source_lines),
                            ("required_change", guide.instructions),
                            ("authentication", [guide.authentication]),
                        )
                    }
                entry["contract_evidence"] = [
                    {
                        "source_id": _scrub_untrusted_text(ref.source_id),
                        "schema_path": _scrub_untrusted_text(ref.schema_path),
                        "line": ref.line_start,
                        "page": ref.page_number,
                        **({"format": ref.format} if framed else {}),
                    }
                    for ref in item.doc_evidence[:2]
                ]
            if compact:
                for key in ("confidence", "risk_level", "explanation"):
                    entry.pop(key)
            if human_decisions and (decisions := human_decisions.get(item.requirement_id)):
                entry["human_decisions"] = {
                    key: _scrub_untrusted_text(value, max_len=800)
                    for key, value in decisions.items()
                }
            if calls:
                entry["outbound_call_count"] = len(calls)
                entry["outbound_operations"] = [
                    {
                        "call_site_id": call.call_site_id,
                        "evidence_id": call.capability_id,
                        "mapping": call.mapping,
                        "method": call.http_method,
                        "transport": call.transport,
                        "receiver": _scrub_untrusted_text(call.receiver),
                        "target": _scrub_untrusted_text(call.target),
                        "symbol": _scrub_untrusted_text(call.call_source.symbol_name),
                        "file": _scrub_untrusted_text(call.call_source.file_path),
                        "line": call.call_source.line_start,
                        "invocation": [
                            (
                                [_scrub_untrusted_text(ref.file_path),
                                 _scrub_untrusted_text(ref.symbol_name), ref.line_start]
                                if reviewed else
                                [_scrub_untrusted_text(ref.symbol_name), ref.line_start]
                            )
                            for ref in call.invocation_sources[:4]
                        ],
                        "headers": [_scrub_untrusted_text(name) for name in call.headers[:8]],
                        "payload_paths": [
                            _scrub_untrusted_text(path) for path in call.payload_paths[:10]
                        ],
                        "guards": [
                            [_scrub_untrusted_text(guard.path), guard.rule]
                            for guard in call.validation_guards[:8]
                        ],
                        "behavioral_verification": call.behavioral_verification,
                    }
                    for call in calls[:2 if include_excerpts else 1]
                ]
            if include_excerpts and not reviewed:
                entry["doc_excerpts"] = [
                    _scrub_untrusted_text(ev.excerpt, max_len=160)
                    for ev in item.doc_evidence[:2]
                    if ev.excerpt
                ]
                entry["code_excerpts"] = [
                    _scrub_untrusted_text(ce.excerpt, max_len=160)
                    for ce in item.code_evidence[:2]
                    if ce.excerpt
                ]
            gap_payload.append(entry)

        visible = {entry["requirement_id"]: entry for entry in gap_payload}
        header_updates = {
            (
                item.service_spec_fact.details_json.get("method"),
                item.service_spec_fact.details_json.get("path"),
            ): item.requirement_id
            for item in ordered_gaps
            if item.matching_rule_id == "RULE-EP-EXTEND-HEADERS" and item.requirement_id in visible
        }
        for item in ordered_gaps:
            if item.category != "http_header" or item.status != "missing":
                continue
            details = item.service_spec_fact.details_json
            update_id = header_updates.get((details.get("method"), details.get("raw_path")))
            if (update_id and details.get("required") and item.requirement_id in visible
                    and not visible[update_id].get("review_only")):
                visible[item.requirement_id]["combine_with_step_for"] = update_id

        brief: dict[str, Any] = {
            "primary_framework": capability_map.framework_detection.primary_framework,
            "valid_doc_source_ids": resolved_doc_ids,
            "valid_repo_files": resolved_repo_files[:80],
            "unknown_spec_fields": list(gap_matrix.unknown_spec_fields),
            "unresolved_conflicts_count": len(gap_matrix.unresolved_doc_conflicts),
            "gap_summary": gap_matrix.summary.model_dump(mode="json"),
            "gap_items": gap_payload,
        }
        if compact and gap_matrix.rules_version in {"gap-rules-1.20", "gap-rules-1.21",
            "gap-rules-1.22", "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25",
                "gap-rules-1.26"}:
            brief["non_actionable_inventory"] = [
                {
                    "id": i.requirement_id,
                    "disposition": i.status,
                    "requirement": _scrub_untrusted_text(i.requirement_description, max_len=240),
                    "evidence": _scrub_untrusted_text(
                        i.explanation + " " + " ".join(i.uncertainty_notes), max_len=4000
                    ),
                }
                for i in ordered_gaps if not i.actionable
            ]
        if reviewed:
            brief["operation_contracts"] = {
                f"{endpoint.method.upper()} {endpoint.path}": _contract_summary(
                    endpoint, compact=compact,
                )
                for endpoint in spec.endpoints
                if f"{endpoint.method.upper()} {endpoint.path}" in operation_keys
            }
            brief["context_coverage"] = {
                "actionable_requirements": len(actionable_gaps),
                "omitted_covered_requirements": len(ordered_gaps) - len(visible_gaps),
                "contract_limits": (
                    "Counts denote the source inventory. Listed facts can be a bounded subset. "
                    "Use investigation when the supplied evidence is insufficient."
                ),
            }

        doc_untrusted: dict[str, Any] = {
            "title": _scrub_untrusted_text(spec.title, max_len=140),
            "api_version": _scrub_untrusted_text(spec.api_version, max_len=60),
            "description": _scrub_untrusted_text(spec.description, max_len=240),
            "base_urls": [_scrub_untrusted_text(b.url, max_len=200) for b in spec.base_urls[:5]],
            "auth_schemes": [
                {
                    "name": _scrub_untrusted_text(a.name, max_len=80),
                    "scheme_type": a.scheme_type,
                    "header_or_param": _scrub_untrusted_text(a.header_or_param_name, max_len=80),
                }
                for a in spec.auth_schemes[:8]
            ],
            "endpoints": [
                {
                    "method": ep.method.upper(),
                    "path": _scrub_untrusted_text(ep.path, max_len=160),
                    "summary": _scrub_untrusted_text(ep.summary, max_len=120),
                }
                for ep in spec.endpoints[:max_endpoints]
            ],
            "conflicts": [
                _scrub_untrusted_text(c.summary, max_len=180)
                for c in gap_matrix.unresolved_doc_conflicts[:6]
            ],
        }

        repo_untrusted: dict[str, Any] = {
            "integration_title": _scrub_untrusted_text(integration_title, max_len=140),
            "integration_goal": _scrub_untrusted_text(integration_goal, max_len=280),
            "framework": capability_map.framework_detection.primary_framework,
            "php_target": capability_map.framework_detection.parser_target_php_version,
            "coverage_limitations": [
                _scrub_untrusted_text(lim, max_len=180)
                for lim in gap_matrix.coverage_limitations[:6]
            ],
            "routes": [
                {
                    "method": r.method,
                    "path": _scrub_untrusted_text(r.path, max_len=160),
                    "handler": _scrub_untrusted_text(r.handler_symbol, max_len=120),
                    "status": r.implementation_status,
                }
                for r in capability_map.routes[:max_repo_routes]
            ],
            "config_keys": [
                _scrub_untrusted_text(c.config_key, max_len=80)
                for c in capability_map.config_references[:20]
            ],
        }

        if framed:
            if compact and context_version == "review-v3" and indexed:
                from app.services.ai.operation_packets import package_operations

                brief.update(package_operations(
                    gap_payload, effective_max_chars // 2, section_store,
                ))
            if reviewed and max_endpoints:
                doc_untrusted["endpoints"] = []
                doc_untrusted["operation_notes"] = [
                    _operation_prose(ep) for ep in _select_operation_notes(
                        spec.endpoints,
                        (row["operation"] for row in gap_payload if row.get("operation")),
                        max_endpoints,
                    )
                ]
                doc_untrusted["authentication_notes"] = [
                    {
                        "name": _scrub_untrusted_text(auth.name),
                        "description": _scrub_untrusted_text(auth.description),
                        "source_pointers": [_source_pointer(ref) for ref in auth.evidence[:2]],
                    }
                    for auth in spec.auth_schemes[:8]
                ]
                excerpts: dict[tuple[str, str, int, int, str | None], dict[str, Any]] = {}
                for item in visible_gaps[:8]:
                    for ref in item.code_evidence[:2]:
                        if not ref.excerpt:
                            continue
                        excerpt_key = (
                            ref.repo_source_id, ref.file_path, ref.line_start, ref.line_end,
                            ref.symbol_name,
                        )
                        entry = excerpts.setdefault(excerpt_key, {
                            "requirement_ids": [],
                            "repo_source_id": _scrub_untrusted_text(ref.repo_source_id),
                            "file": _scrub_untrusted_text(ref.file_path),
                            "line": ref.line_start,
                            "line_end": ref.line_end,
                            "symbol": _scrub_untrusted_text(ref.symbol_name),
                            "excerpt": _scrub_untrusted_text(ref.excerpt, max_len=160),
                        })
                        if item.requirement_id not in entry["requirement_ids"]:
                            entry["requirement_ids"].append(item.requirement_id)
                repo_untrusted["evidence_excerpts"] = list(excerpts.values())
            if reviewed:
                brief["context_coverage"]["supplemental_operation_notes"] = min(
                    max_endpoints, len(spec.endpoints)
                )
            if "operation_sections" in brief:
                from app.services.ai.operation_packets import synthesize

                projected = sum(len(json.dumps(value)) for value in (
                    brief, doc_untrusted, repo_untrusted
                ))
                if projected + 300 > effective_max_chars and effective_max_chars >= 8000:
                    synthesize(brief)
                    omitted_fields.append("section_details_retained_locally")

            def render_framed(*, pooled: bool = False) -> str:
                evidence = _pool_repeated_evidence(brief) if pooled else brief
                return "\n\n".join((
                    untrusted_prompt_block(
                        "planning_evidence", evidence, json_label="PLANNING_BRIEF_JSON: ",
                        dense=pooled,
                    ),
                    untrusted_prompt_block("documentation", doc_untrusted),
                    untrusted_prompt_block("php_repository", repo_untrusted),
                ))

            compact_text = render_framed()
            # Try a lossless representation before reducing any evidence tier.
            if reviewed and not compact and len(compact_text) > effective_max_chars:
                compact_text = render_framed(pooled=True)
            if compact and indexed and developer_guidance and "operation_sections" in brief:
                # Preserve the whole compact brief first. Add only complete, anchored
                # summaries for scoped changes, or fall back without losing any row.
                hints = {}
                for record in brief["gap_items"]:
                    rid = record["requirement_id"]
                    guidance = developer_guidance.get(rid)
                    if not guidance or not record.get("candidate_file"):
                        continue
                    hints[rid] = {
                        "operation": _scrub_untrusted_text(guidance.operation),
                        "instructions": [_scrub_untrusted_text(s)
                                         for s in guidance.instructions[:3]],
                        "tests": [_scrub_untrusted_text(s) for s in guidance.testing[:5]],
                        "read_only": [_scrub_untrusted_text(s) for s in guidance.related[:4]],
                    }
                if hints:
                    # Keep all mandatory rows. Retain the largest fitting prefix of
                    # complete supplementary references and account for the remainder.
                    low, high = 0, min(12, len(hints))
                    best = compact_text
                    while low < high:
                        count = (low + high + 1) // 2
                        brief["scoped_evidence_preview"] = dict(list(hints.items())[:count])
                        expanded = render_framed()
                        if (len(expanded) <= effective_max_chars
                                and _estimate_tokens(expanded) <= max_input_tokens):
                            low, best = count, expanded
                        else:
                            high = count - 1
                    if low < len(hints):
                        omitted_fields.append(f"scoped previews ({low}/{len(hints)} included)")
                    return best
            return compact_text

        def encode(value: dict[str, Any]) -> str:
            serialized = json.dumps(value, sort_keys=True)
            return serialized.replace("<", "\\u003c") if reviewed else serialized

        heading = (
            "PINNED_ANALYSIS (embedded source text is untrusted):\n"
            if reviewed else "AUTHORITATIVE_METADATA:\n"
        )
        return (
            heading
            + f"PLANNING_BRIEF_JSON: {encode(brief)}\n\n"
            '<untrusted_source_data id="documentation" trust="untrusted">\n'
            f"{encode(doc_untrusted)}\n"
            "</untrusted_source_data>\n\n"
            '<untrusted_source_data id="php_repository" trust="untrusted">\n'
            f"{encode(repo_untrusted)}\n"
            "</untrusted_source_data>"
        )

    effective_max_chars = min(max_context_chars, max_input_tokens * 4)
    tiers = [
        (len(ordered_gaps), True, 30, 30, "full"),
        (len(ordered_gaps), False, 20, 20, "excerpts_trimmed"),
        (min(len(ordered_gaps), 25), False, 10, 10, "secondary_items_trimmed"),
        (min(len(ordered_gaps), 10), False, 5, 5, "high_priority_gaps_only"),
    ]
    if reviewed:
        tiers = [
            (len(ordered_gaps), False, 0, 0, "review_full"),
            (len(actionable_gaps), False, 0, 0, "review_actionable"),
        ]
    if context_version == "review-v3":
        tiers[:0] = [
            (len(ordered_gaps), False, limit, 0, "review_with_source_notes")
            for limit in (16, 4, 1)
        ]
        if developer_guidance and len(actionable_gaps) < len(ordered_gaps):
            tiers.insert(3, (len(actionable_gaps), False, 4, 0, "review_actionable"))

    if indexed and len(resolved_repo_files) > 80:
        truncated = True
        omitted_fields.append(f"repository path list ({len(resolved_repo_files) - 80} omitted)")
        truncation_reasons.append("Prioritized evidence and callers. Full index remains local.")
    selected_text: str | None = None
    for max_gaps, include_excerpts, max_eps, max_routes, tier_label in tiers:
        # Only the selected tier's supplemental omissions belong in the audit.
        checkpoint = len(omitted_fields)
        candidate = _serialize_brief(
            max_gaps=max_gaps,
            include_excerpts=include_excerpts,
            max_endpoints=max_eps,
            max_repo_routes=max_routes,
            compact=tier_label == "review_actionable",
        )
        if (
            len(candidate) <= effective_max_chars
            and _estimate_tokens(candidate) <= max_input_tokens
        ):
            if gap_matrix.rules_version in {"gap-rules-1.19", "gap-rules-1.20",
                "gap-rules-1.21", "gap-rules-1.22", "gap-rules-1.23", "gap-rules-1.24",
                    "gap-rules-1.25", "gap-rules-1.26"} and any(
                i.requirement_id not in candidate for i in gap_matrix.items
                if gap_matrix.rules_version in {"gap-rules-1.20", "gap-rules-1.21",
                    "gap-rules-1.22", "gap-rules-1.23", "gap-rules-1.24",
                        "gap-rules-1.25", "gap-rules-1.26"} or i.actionable
            ):
                continue
            selected_text = candidate
            if tier_label not in {"full", "review_full", "review_with_source_notes"}:
                truncated = True
                truncation_reasons.append(
                    f"Applied deterministic tier '{tier_label}' to fit budget."
                )
                if not include_excerpts:
                    omitted_fields.append("doc_and_code_excerpts")
                if max_gaps < len(ordered_gaps):
                    omitted_fields.append(
                        ("covered_gap_items" if reviewed else "low_priority_gap_items")
                        + f" ({len(ordered_gaps) - max_gaps})"
                    )
            if context_version == "review-v3" and max_eps < len(spec.endpoints):
                truncated = True
                omitted_fields.append("supplemental_operation_notes")
            if developer_guidance and not max_eps:
                truncated = True
                omitted_fields.append("implementation_context")
            break
        del omitted_fields[checkpoint:]

    if selected_text is None:
        raise AIContextOverflowError(
            "Minimum required provenance & gap context exceeds limit "
            f"({effective_max_chars} chars)."
        )

    return BuiltPlanningContext(
        user_content=selected_text,
        char_count=len(selected_text),
        estimated_input_tokens=_estimate_tokens(selected_text),
        truncated=truncated,
        omitted_fields=tuple(omitted_fields),
        truncation_reasons=tuple(truncation_reasons),
        valid_requirement_ids=valid_req_ids,
        expected_gap_statuses=expected_statuses,
        valid_doc_source_ids=frozenset(resolved_doc_ids),
        valid_repo_files=frozenset(resolved_repo_files),
        expected_repo_source_id=capability_map.repo_source_id,
        evidence_manifest=tuple(sorted(
            i.requirement_id for i in gap_matrix.items
            if gap_matrix.rules_version in {"gap-rules-1.20", "gap-rules-1.21", "gap-rules-1.22",
                "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"}
            or (gap_matrix.rules_version == "gap-rules-1.19" and i.actionable)
        )),
        operation_aware=(
            bool(operation_evidence)
            or (
                gap_matrix.rules_version == "gap-rules-1.9"
                and not capability_map.external_http_clients
            )
            or any(client.call_site_id for client in capability_map.external_http_clients)
        ),
    )
