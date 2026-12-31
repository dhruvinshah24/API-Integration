"""Advisory decisions for a verified new-operation design. Never grant edits."""

from __future__ import annotations

import re
from collections import defaultdict
from urllib.parse import urlsplit

from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapItem, GapMatrix
from app.services.planning.laravel_design import (
    LaravelDesign,
    SuggestedComponent,
    _clean,
    _new_operation,
)
from app.services.planning.report_quality import operations
from app.services.planning.request_evidence import condition

ENGINE = "gap-engine-1.3"


def optional_headers(spec: ServiceSpec, items: list[GapItem]) -> None:
    """Only absent, explicitly scoped, unconditional non-security parameters qualify."""
    security = {"authorization", "proxy-authorization", "cookie", "idempotency-key"}
    security.update((a.header_or_param_name or "").lower() for a in spec.auth_schemes)
    security.update(h.name.lower() for h in spec.required_headers if h.required)
    for row in items:
        md = row.service_spec_fact.details_json
        if (
            row.category != "http_header"
            or row.status != "missing"
            or row.matching_rule_id != "RULE-HDR-MISSING"
            or md.get("required") is not False
            or md.get("location") != "header"
            or not row.doc_evidence
            or row.matched_capabilities
            or row.code_evidence
            or row.outbound_operations
            or row.uncertainty_notes
        ):
            continue
        name = str(md.get("header_name") or "").lower()
        if (
            not name
            or name in security
            or re.search("auth|token|api[-_]?key|signature|secret|idempotenc", name)
        ):
            continue
        matches = [
            ep
            for ep in spec.endpoints
            if ep.method.upper() == md.get("method") and ep.path == md.get("raw_path")
        ]
        if len(matches) != 1:
            continue
        params = [
            p for p in matches[0].parameters if p.location == "header" and p.name.lower() == name
        ]
        if len(params) != 1 or params[0].required or params[0].confidence != "documented":
            continue
        param = params[0]
        wording = f"{param.description or ''} {param.schema_def.get('description', '')}"
        if (
            condition(wording)
            or re.search(r"\b(required|if|when|unless|except)\b", wording, re.I)
            or param.schema_def.get("required")
            or any(name in c.fact_key.lower() for c in spec.conflicts)
        ):
            continue
        row.status = "optional_unselected"
        row.matching_rule_id = "RULE-OPTIONAL-HEADER"
        row.explanation = (
            f"{md['method']} {md['raw_path']} does not mark {name} as mandatory. "
            "No explicit binding was observed. The HTTP library may supply a default."
        )
        row.risk_level = "low"
        row.risk_or_impact = "Omission alone does not demonstrate a defect."
        row.recommended_next_action = (
            "Inspect the serialized request and content negotiation before overriding defaults."
        )


def design_scope(matrix: GapMatrix, design: LaravelDesign) -> dict[str, str]:
    """Plan only new boundaries supported by a checked component, test and operation.

    Request mappings and response semantics require separate evidence. Keeping
    these open prevents a new transport proposal from deciding the contract.
    """
    if (
        matrix.engine_version not in {ENGINE, "gap-engine-1.2"}
        or design.version != "evidence-design-v10"
    ):
        return {}
    sections = {rid: s for s in design.sections for rid in s.requirements}
    roles: dict[str, set[str]] = defaultdict(set)
    for proposal in design.proposals:
        if isinstance(proposal, SuggestedComponent) and proposal.checks:
            for rid in proposal.requirements:
                roles[rid].add(proposal.role)
    groups = operations(matrix)
    fresh = {i.requirement_id for group in groups.values() if _new_operation(group) for i in group}
    scope = {}
    for row in matrix.items:
        rid = row.requirement_id
        if row.status == "optional_unselected":
            scope[rid] = "optional"
            continue
        section = sections.get(rid)
        if (
            not section
            or not fresh
            or row.status != "missing"
            or not row.doc_evidence
            or row.code_evidence
            or row.outbound_operations
            or row.matched_capabilities
            or any(
                not n.startswith("Declared servers for this operation: ")
                for n in row.uncertainty_notes
            )
            or not {"client", "test"} <= roles[rid]
            or not any(c.startswith(rid + " · ") for c in section.checks)
            or section.title.startswith("Investigate")
        ):
            continue
        # Limit the proposal to a contract-defined boundary, never an inferred
        # login scheme, inferred payload, or example-only response.
        if rid in fresh and row.matching_rule_id in {"RULE-EP-MISSING", "RULE-EPAUTH-MISSING"}:
            scope[rid] = "proposed work"
        elif row.matching_rule_id == "RULE-CFG-MISSING":
            from app.services.planning.gap_matcher import _reserved_host

            base = row.service_spec_fact.fact_key
            try:
                url = urlsplit(base)
                if (
                    url.scheme == "https"
                    and url.hostname
                    and not url.username
                    and not url.password
                    and not _reserved_host(base)
                ):
                    scope[rid] = "proposed work"
            except ValueError:
                continue
    return scope


def implementation_outline(
    matrix: GapMatrix, design: LaravelDesign,
) -> list[dict[str, str]]:
    """Build reviewable units of work. Only the existing plan compiler grants edit scope."""
    if matrix.engine_version != ENGINE or design.version != "evidence-design-v10":
        return []
    scope = design_scope(matrix, design)
    parts = {p.role: p for p in design.proposals}
    rows = {item.requirement_id: item for item in matrix.items}
    steps: list[dict[str, str]] = []
    decisions = {
        "RULE-CFG-MISSING": (
            "Pin the documented HTTPS origin in server configuration. "
            "Reject user-supplied hosts and disable redirects.",
            "Substitute a second host and a redirect. Assert zero credential-bearing "
            "requests to either destination.",
        ),
        "RULE-EP-MISSING": (
            "Define a fixed client operation for this method and path. Keep it disconnected "
            "from application routes until the request, authentication and response are verified.",
            "Use HTTP fakes with stray requests disabled. Assert one exact request for valid "
            "synthetic input and zero sends for unresolved mandatory input.",
        ),
        "RULE-EPAUTH-MISSING": (
            "Bind the documented authentication scheme only to this operation. "
            "Verify its credential source independently and redact it from diagnostics.",
            "Capture the documented credential placement with a dummy value. Assert zero "
            "sends without credentials and no credential in logs.",
        ),
    }
    for section in design.sections:
        for rid in section.requirements:
            if scope.get(rid) != "proposed work":
                continue
            item = rows[rid]
            change, check = decisions[item.matching_rule_id]
            op = item.service_spec_fact.fact_key
            # Keep all gates explicit. A section dependency is not an approved plan edge.
            steps.append({
                "id": rid,
                "operation": _clean(op),
                "target": f"{parts['client'].path} · {parts['client'].symbol}",
                "test": f"{parts['test'].path} · {parts['test'].symbol}",
                "change": change,
                "check": check,
                "after": " | ".join(section.after) or "Confirm component ownership and paths",
                "gates": ", ".join(
                    other for other in section.requirements
                    if scope.get(other, "investigation") == "investigation"
                ) or "Review the contract and proposed files",
            })
    return steps


def work_lines(matrix: GapMatrix, design: LaravelDesign) -> tuple[str, ...]:
    """One review task per supported boundary, ordered by the sealed design sections."""
    if matrix.engine_version == ENGINE:
        return tuple(
            f"Proposal {s['id']} · Work item {n:02} · {s['operation']}\n"
            f"Proposed target · {s['target']}\n"
            f"Change · {s['change']}\n"
            f"Work item prerequisites · {s['after']}\n"
            f"Open in this section · {s['gates']}\n"
            f"Proposed test · {s['test']}\n"
            f"Acceptance · {s['check']}"
            for n, s in enumerate(implementation_outline(matrix, design), 1)
        )
    scope = design_scope(matrix, design)
    rows = {item.requirement_id: item for item in matrix.items}
    parts = {p.role: p for p in design.proposals}
    tasks = []
    for section in design.sections:
        for rid in section.requirements:
            if scope.get(rid) != "proposed work":
                continue
            item = rows[rid]
            acceptance = {
                "RULE-CFG-MISSING": "Configure the documented origin on the server. "
                "Reject untrusted destinations and redirects before sending credentials.",
                "RULE-EP-MISSING": "Define the operation boundary. Capture its method and "
                "path with a fake. An unresolved required mapping must block dispatch.",
                "RULE-EPAUTH-MISSING": "Scope authentication to this operation. Verify "
                "credential placement with a dummy value and zero sends if it is absent.",
            }[item.matching_rule_id]
            tasks.append(
                _clean(
                    f"Proposal {rid} · {item.service_spec_fact.fact_key} · "
                    f"{parts['client'].symbol} → {parts['test'].symbol}. "
                    f"{acceptance} See {section.title} for prerequisites."
                )
            )
    return tuple(tasks)
