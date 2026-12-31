"""Versioned, advisory first draft derived from pinned facts, never execution authority."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, replace

from app.core.config import Settings
from app.core.errors import ValidationDomainError
from app.schemas.ai import IntegrationPlanDraft
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapItem, GapMatrix
from app.services.ai.base import AIProvenanceError
from app.services.planning.design_package import enrich_design
from app.services.planning.developer_guide import read_planning_sources
from app.services.planning.gap_matcher import _reserved_host
from app.services.planning.laravel_design import (
    DesignSection,
    LaravelDesign,
    SuggestedComponent,
    _clean,
    _fields,
    _new_operation,
    build_design,
)
from app.services.planning.laravel_layout import _available, _suggest
from app.services.planning.plan_review import PlanFacts
from app.services.planning.report_quality import check_draft, operations, require
from app.services.planning.source_layout import Location, complete, discover

LEGACY_VERSION = "evidence-design-v4"
PREVIOUS_VERSION = "evidence-design-v5"
V6 = "evidence-design-v6"
V7 = "evidence-design-v7"
V8 = "evidence-design-v8"
V9 = "evidence-design-v9"
VERSION = "evidence-design-v10"


@dataclass(frozen=True)
class MappedProposal(SuggestedComponent):
    root_folder: str
    namespace_root: str


def advisory_only(matrix: GapMatrix, draft: IntegrationPlanDraft) -> bool:
    review = draft.plan_review
    if (
        not review
        or draft.api_integration_steps
        or draft.proposed_file_changes
        or draft.deferral_proposals
        or review.approved_deferrals
        or review.steps
        or not review.dispositions
        or any(r.kind != "investigation" for r in review.dispositions)
    ):
        return False
    check_draft(matrix, draft)
    return any(_new_operation(rows) for rows in operations(matrix).values())


def _check(item: GapItem) -> str:
    fact = item.service_spec_fact
    if item.matching_rule_id == "RULE-TOKEN-BOOTSTRAP":
        action = (
            "Confirm bootstrap auth. Test that initial login never requires its own result "
            "and missing tokens block dependent calls."
        )
    elif item.status == "already_implemented":
        action = "Capture a passing baseline and compare the same operation after the change."
    elif item.status != "missing":
        action = "Trace the actual caller and capture both branches before changing behavior."
    elif item.category == "authentication":
        action = "Verify credential placement and isolation. Denied access must not dispatch."
    elif item.category == "request_payload":
        action = (
            "Compare serialized keys, nesting and types. Invalid required fields send no request."
        )
    elif item.category == "response_handling":
        action = (
            "Replay documented responses and malformed bodies. Assert the exact state transition."
        )
    elif item.category == "error_handling":
        action = (
            "Inject this error. Assert no success transition, sensitive output or blind replay."
        )
    elif item.category in ("http_header", "parameter", "query_parameter", "path_parameter"):
        action = (
            "Assert the required value and its location. Exercise omission."
            if fact.details_json.get("required") is True
            else "Check omission and explicit values separately. Verify requiredness first."
        )
    elif item.category == "configuration":
        action = "Verify the effective origin in each environment without printing secrets."
    else:
        action = (
            "Capture the exact operation offline. Reject wrong destinations and unexpected calls."
        )
    return f"{item.requirement_id} · {_clean(fact.fact_key)} · {action}"


def _snapshot(cap: CapabilityMap) -> list[str]:
    c = cap.coverage
    framework = cap.framework_detection
    lines = [
        f"Snapshot only · {framework.primary_framework} · declared PHP "
        f"{framework.php_version_constraint or 'unknown'} · parser target "
        f"{framework.parser_target_php_version or 'unknown'}.",
        f"Archive {c.total_files_in_archive} files · analyzed PHP {c.analyzed_php_files} · "
        f"excluded {c.excluded_files_count} · syntax errors {len(c.syntax_error_files)} · "
        f"version mismatches {len(c.version_mismatch_files)} · dynamic references "
        f"{len(c.unresolved_dynamic_constructs)} · truncated {c.truncated}.",
        "Not observed means absent from the available evidence. Full application coverage "
        "and runtime behavior have not been established.",
    ]
    index = cap.repository_index
    if index:
        counts = Counter(f.role for f in index.files if f.state == "parsed")
        lines.append(
            "Parsed file roles · " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))
        )
        lines.extend(_clean(w) for w in index.warnings)
        for role in sorted(counts):
            peer = next((f for f in index.files if f.role == role and f.state == "parsed"), None)
            if peer:
                lines.append(_clean(f"Observed {role} file · {peer.path}"))
    lines.extend(_clean(s) for s in c.limitations)
    for call in cap.external_http_clients:
        if _reserved_host(call.target_url_or_expr) and call.evidence:
            ev = call.evidence[0]
            lines.append(
                _clean(
                    f"{ev.file_path}:{ev.line_start} · Reserved .invalid target. "
                    "Never use as live provider evidence."
                )
            )
    return lines


def _neutral(matrix: GapMatrix, goal: str) -> LaravelDesign:
    groups = operations(matrix)
    scope = {i.requirement_id for rows in groups.values() for i in rows}
    shared = tuple(
        i.requirement_id
        for i in matrix.items
        if i.requirement_id not in scope and i.actionable
    )
    entry = DesignSection(
        "Verify integration boundary",
        ("Identify the entry point, owner and configured HTTP transport before proposing edits.",),
        ("Deny unauthorized access and block all external traffic in tests.",),
        shared,
    )
    sections = [entry]
    for op, rows in groups.items():
        ids = tuple(i.requirement_id for i in rows if i.actionable)
        if ids:
            sections.append(
                DesignSection(
                    ("Implement" if _new_operation(rows) else "Investigate") + " · " + op,
                    ("Locate an authorized caller. Preserve existing transport and validation.",),
                    ("Record the method, origin, path and outcome with an offline transport.",),
                    ids,
                    (entry.title,),
                )
            )
    return LaravelDesign(
        (),
        (),
        tuple(sections),
        (),
        matrix.snapshot_hash,
        matrix.doc_bundle_hash,
        matrix.input_fingerprint,
        _clean(goal),
        VERSION,
    )


def _contract_limits(spec: ServiceSpec) -> list[str]:
    notes = []
    for title, values in (
        ("Webhook", spec.webhooks),
        ("Rate limit", spec.rate_limits),
        ("Pagination", spec.pagination),
        ("Constraint", spec.constraints),
    ):
        if values:
            notes.append(
                f"{title} evidence · {len(values)} records. Verify operation scope and "
                "test the documented boundaries before implementation."
            )
    notes.extend(_clean(f"Extraction warning · {w}") for w in spec.extraction_warnings)
    notes.extend(_clean(f"Unspecified · {w}") for w in spec.unknown_fields)
    return notes


def planning_notes(facts: PlanFacts, spec: ServiceSpec, cap: CapabilityMap) -> PlanFacts:
    """Bind limits and open contract risks to the normal reviewed plan as well."""
    notes = [*facts.analysis_notes, *_snapshot(cap)[:3], *_contract_limits(spec)]
    for ep in spec.endpoints:
        op = f"{ep.method} {ep.path}"
        if ep.request_body and ep.request_body.confidence != "documented":
            notes.append(_clean(f"{op} · Verify inferred request fields before requiring them."))
        for response in ep.responses:
            if response.is_error and not response.schemas_by_content_type:
                notes.append(
                    _clean(
                        f"{op} · HTTP {response.status_code} body schema unspecified. "
                        "Do not assume a JSON envelope."
                    )
                )
    return replace(facts, analysis_notes=tuple(dict.fromkeys(notes)))


def _contract(spec: ServiceSpec, design: LaravelDesign) -> LaravelDesign:
    questions = list(design.questions)
    if not spec.base_urls and not all(e.server_urls for e in spec.endpoints):
        questions.append("Confirm the provider origin for operations without a documented server.")
    for conflict in spec.conflicts:
        if conflict.resolution_status == "unresolved_conflict":
            questions.append(
                _clean(
                    f"{conflict.fact_key} · {conflict.summary} "
                    f"Compare {conflict.primary_value} against "
                    f"{', '.join(conflict.competing_values)}. "
                    "Obtain the authoritative contract before mapping this value."
                )
            )
    sections = []
    endpoints = {f"{e.method.upper()} {e.path}": e for e in spec.endpoints}
    for section in design.sections:
        ep = endpoints.get(section.title.partition(" · ")[2])
        if not ep:
            sections.append(section)
            continue
        op = section.title.partition(" · ")[2]
        actions = list(section.actions)
        checks = list(section.checks)
        if section.title.startswith("Implement") and not any(
            line.startswith("Contract source") for line in actions
        ):
            actions.extend(
                _clean(f"Contract source · {e.filename} {e.schema_path or ''}") for e in ep.evidence
            )
            if ep.auth_scheme_names:
                actions.append(_clean("Operation security · " + ", ".join(ep.auth_scheme_names)))
        if ep.server_urls or spec.base_urls:
            for target in ep.server_urls or [b.url for b in spec.base_urls]:
                if _reserved_host(target):
                    questions.append(
                        _clean(
                            f"{op} · Reserved origin. Verify the actual host before implementation."
                        )
                    )
        if not ep.auth_scheme_names and not section.title.startswith("Authentication prerequisite"):
            questions.append(
                _clean(
                    f"{op} · No named security scheme. Confirm whether access "
                    "is public or inherited before adding credentials."
                )
            )
        for parameter in ep.parameters:
            if parameter.confidence != "documented":
                prefix = f"{parameter.location} · {parameter.name} · "
                actions = [a for a in actions if not a.startswith(prefix)]
                questions.append(
                    _clean(
                        f"{op} · Confirm if {parameter.location} {parameter.name} is required. "
                        "An example alone does not establish mandatory input."
                    )
                )
            mode = (
                "required"
                if parameter.required and parameter.confidence == "documented"
                else "requiredness unconfirmed"
                if parameter.confidence != "documented"
                else "not marked required"
            )
            checks.append(
                _clean(
                    f"{op} · {parameter.location} {parameter.name} ({mode}). "
                    "Compare an omitted value with an explicit valid value."
                )
            )
        if ep.request_body:
            for mime, schema in ep.request_body.schemas_by_content_type.items():
                if section.title.startswith("Implement"):
                    actions.extend(_fields(schema))
                if _conditional(schema):
                    questions.append(
                        _clean(
                            f"{op} · Resolve alternatives or references in {mime} "
                            "before choosing a payload shape."
                        )
                    )
                if ep.request_body.confidence != "documented":
                    questions.append(
                        _clean(
                            f"{op} · Request shape includes inferred evidence. "
                            "Verify required fields against an authoritative schema."
                        )
                    )
        for response in ep.responses:
            source = "documented" if response.confidence == "documented" else "example or inference"
            actions.append(
                _clean(
                    f"{op} · HTTP {response.status_code} · {source} · "
                    + (", ".join(response.schemas_by_content_type) or "body schema unspecified")
                )
            )
            if response.is_error and not response.schemas_by_content_type:
                questions.append(
                    _clean(
                        f"{op} · HTTP {response.status_code} lacks a body schema. "
                        "Confirm the media type and fields before parsing."
                    )
                )
        if not ep.responses and not any(op in q and "accepted statuses" in q for q in questions):
            questions.append(_clean(f"{op} · Supply accepted statuses and response evidence."))
        sections.append(
            replace(section, actions=tuple(dict.fromkeys(actions)), checks=tuple(checks))
        )
    return replace(design, sections=tuple(sections), questions=tuple(dict.fromkeys(questions)))


def _conditional(schema: object, depth: int = 0) -> bool:
    if depth > 12:
        return True
    if not isinstance(schema, dict):
        return False
    properties = schema.get("properties")
    return (
        any(k in schema for k in ("oneOf", "anyOf", "allOf", "$ref", "if", "discriminator"))
        or _conditional(schema.get("items"), depth + 1)
        or (
            isinstance(properties, dict)
            and any(_conditional(child, depth + 1) for child in properties.values())
        )
    )


def verify_design(design: LaravelDesign, matrix: GapMatrix, files: set[str], root: str) -> None:
    items = {i.requirement_id: i for i in matrix.items}
    counts: Counter[str] = Counter(i.status for i in matrix.items)
    require(
        len(items) == len(matrix.items) == matrix.summary.total_requirements
        and all(
            counts[k] == v
            for k, v in matrix.summary.model_dump(exclude={"total_requirements"}).items()
        ),
        "Inconsistent requirement totals.",
    )
    expected = {r for r, i in items.items() if i.actionable}
    refs = [r for s in design.sections for r in s.requirements]
    require(set(refs) == expected and len(refs) == len(expected), "Non-unique design dispositions.")
    done: set[str] = set()
    for s in design.sections:
        require(
            s.title not in done and set(s.after) <= done and s.checks and s.actions,
            "Incomplete or reversed design section.",
        )
        done.add(s.title)
    if design.version in (VERSION, V9, V8, V7, V6, PREVIOUS_VERSION):
        groups = operations(matrix)
        components = {p.role: p for p in design.proposals if isinstance(p, MappedProposal)}
        for op, rows in groups.items():
            if not _new_operation(rows):
                continue
            linked = [s for s in design.sections if s.title.partition(" · ")[2] == op]
            required = {r.requirement_id for r in rows if r.actionable}
            require(
                len(linked) == 1 and set(linked[0].requirements) == required,
                f"Missing or misplaced design requirements for {op}.",
            )
            if not components:
                continue
            section = linked[0]
            require(
                section.title.startswith(("Implement · ", "Authentication prerequisite · ")),
                f"Missing design for {op}.",
            )
            require("client" in components, f"Missing transport for {op}.")
            if matrix.primary_framework == "laravel":
                require(
                    "test" in components or any("test path" in q for q in design.questions),
                    f"Missing test scope or test location blocker for {op}.",
                )
            for role in ("client", "service", "test"):
                if role in components:
                    require(
                        required <= set(components[role].requirements),
                        f"Incomplete {role} coverage for {op}.",
                    )
            if section.title.startswith("Authentication prerequisite"):
                require(
                    any(section.title in s.after for s in design.sections),
                    f"Unlinked authentication prerequisite for {op}.",
                )
            else:
                require(op in components["client"].purpose, f"Missing business transport for {op}.")
    classes: set[str] = set()
    used = set(files)
    for p in design.proposals:
        require(isinstance(p, MappedProposal), "No Composer basis.")
        if not isinstance(p, MappedProposal):
            continue
        symbol = p.symbol.partition("::")[0]
        require(
            p.path.startswith(p.root_folder)
            and _available(root + p.path, used)
            and symbol == p.namespace_root + p.path[len(p.root_folder) : -4].replace("/", "\\")
            and symbol.casefold() not in classes
            and p.basis
            and p.rationale
            and p.purpose
            and p.checks
            and p.requirements
            and set(p.requirements) <= expected
            and all(d.casefold() in classes for d in p.dependencies),
            f"Unsafe proposal or unavailable dependency for {p.role}.",
        )
        used.add(root + p.path)
        classes.add(symbol.casefold())
    require(
        all(
            _check(i) in s.checks
            for s in design.sections
            for i in matrix.items
            if i.requirement_id in s.requirements
        ),
        "Missing requirement acceptance checks.",
    )


def _architecture(
    design: LaravelDesign,
    cap: CapabilityMap,
    spec: ServiceSpec,
    files: set[str],
    composer: str,
    locations: dict[str, Location],
) -> LaravelDesign:
    idx = cap.repository_index
    if not idx or not locations:
        return design
    name = next(
        (
            w
            for w in re.findall(r"[A-Za-z][A-Za-z0-9]*", _clean(spec.title or ""))
            if w.lower() not in {"the", "api", "service"}
        ),
        "External",
    )
    name = name[0].upper() + name[1:32]
    roles = {f.path: f.role for f in idx.files if f.state == "parsed"}
    # A bodyless lookup alone does not justify a request validator.
    input_operations = {
        f"{e.method.upper()} {e.path}"
        for e in spec.endpoints
        if e.request_body or any(p.location in ("query", "path") for p in e.parameters)
    }
    has_inputs = any(
        section.title.startswith("Implement · ")
        and section.title.partition(" · ")[2] in input_operations
        for section in design.sections
    )
    if not has_inputs:
        locations = {k: v for k, v in locations.items() if k != "request"}
        design = replace(
            design,
            sections=tuple(
                replace(
                    section,
                    actions=tuple(
                        action.replace("request rules validate input, ", "")
                        for action in section.actions
                    ),
                )
                for section in design.sections
            ),
        )
    suggested = _suggest(
        design,
        idx,
        roles,
        files | {f.path for f in idx.files},
        composer.removesuffix("composer.json"),
        False,
        name,
        design.evidence,
        locations,
        needs_request=has_inputs,
    )
    proposals = []
    for p in suggested.proposals:
        if not isinstance(p, SuggestedComponent):
            continue
        loc = locations[p.role]
        proposals.append(
            MappedProposal(
                p.role,
                p.path,
                p.symbol,
                p.purpose,
                p.basis,
                p.rationale,
                p.dependencies,
                p.checks,
                p.requirements,
                loc.root,
                loc.prefix,
            )
        )
    return replace(design, proposals=tuple(proposals))


def first_pass(
    matrix: GapMatrix,
    spec: ServiceSpec,
    cap: CapabilityMap,
    files: set[str],
    goal: str,
    composer: str = "",
    content: str = "",
    *,
    sources: dict[str, str] | None = None,
    version: str = VERSION,
) -> LaravelDesign:
    require(
        matrix.snapshot_hash == cap.snapshot_hash
        and matrix.doc_bundle_hash == spec.doc_bundle_hash
        and matrix.primary_framework == cap.framework_detection.primary_framework,
        "Mismatched analysis evidence.",
    )
    if version in (VERSION, V9):
        # JSONB may reorder mapping keys. Keep arrays ordered and historical digests intact.
        spec = ServiceSpec.model_validate_json(
            json.dumps(spec.model_dump(mode="json"), sort_keys=True)
        )
    framework = matrix.primary_framework
    groups = operations(matrix)
    reasons = []
    if version == VERSION and cap.repository_index and any(
        f.state in {"not_scanned","parse_error","partial_scan","version_mismatch"}
        for f in cap.repository_index.files
    ):
        reasons.append("Incomplete PHP index. Resolve skipped or failed source before design.")
    if not complete(cap):
        reasons.append("Incomplete PHP index or parser coverage. Resolve skipped files and limits.")
    for dynamic in cap.coverage.unresolved_dynamic_constructs:
        reasons.append(
            _clean(
                f"{dynamic.file_path}:{dynamic.line} · Trace dynamic {dynamic.kind} "
                f"before proposing a new integration. {dynamic.reason}"
            )
        )
    if not cap.repository_index:
        reasons.append("No repository index. Verify class declarations and paths.")
    if framework not in ("laravel", "generic_php"):
        reasons.append(f"Framework {framework} has no verified layout adapter.")
    keys = [f"{e.method.upper()} {e.path}" for e in spec.endpoints]
    if set(keys) != set(groups) or len(set(keys)) != len(keys):
        reasons.append("Ambiguous operation inventory. Reconcile duplicate or missing operations.")
    if not any(_new_operation(rows) for rows in groups.values()):
        reasons.append("Trace existing or dynamic callers. No unambiguous new operation.")
    for item in matrix.items:
        if not item.doc_evidence:
            reasons.append(f"{item.requirement_id} · Confirm missing documentation evidence.")
        if item.status == "already_implemented" and (
            not item.code_evidence
            or any(_reserved_host(op.target) for op in item.outbound_operations)
        ):
            reasons.append(f"{item.requirement_id} · Verify coverage against real source evidence.")
    if framework == "laravel" and not reasons:
        base = enrich_design(
            build_design(
                matrix, spec, cap, files, goal, historical=version not in (VERSION, V9, V8, V7, V6)
            )
        )
    else:
        base = _neutral(matrix, goal)
    base = replace(base, version=version, proposals=())
    base = _contract(spec, base)
    by_id = {i.requirement_id: i for i in matrix.items}
    sections = tuple(
        replace(s, checks=s.checks + tuple(_check(by_id[r]) for r in s.requirements))
        for s in base.sections
    )
    base = replace(base, sections=sections)
    layout = (
        discover(cap, files, composer, content, prefer_features=version != LEGACY_VERSION)
        if not reasons
        else {}
    )
    if not layout and not reasons:
        reasons.append("No unique verified Composer root with matching classes and entry points.")
    if framework == "generic_php":
        layout = {k: v for k, v in layout.items() if k in ("client", "service")}
    architecture_spec = spec
    if version in (VERSION, V9, V8, V7):
        from app.services.planning.submission_design import provider_label

        architecture_spec = spec.model_copy(update={"title": provider_label(spec)})
    design = _architecture(base, cap, architecture_spec, files, composer, layout)
    if not design.proposals and not reasons:
        reasons.append("No collision-free component convention or complete dependency chain.")
    total = matrix.summary
    summary = " · ".join(f"{k} {n}" for k, n in total.model_dump().items() if n)
    evidence = [*_snapshot(cap), summary, *_contract_limits(spec), *design.evidence]
    if reasons:
        evidence.insert(0, "Incomplete draft · Resolve the listed evidence blockers before design.")
    design = replace(
        design,
        evidence=tuple(dict.fromkeys(evidence)),
        questions=tuple(dict.fromkeys([*reasons, *design.questions])),
    )
    if version != LEGACY_VERSION:
        from app.services.planning.workflow_guidance import ground

        design = ground(
            design, cap, spec, sources or {}, goal,
            historical=version not in (VERSION, V9, V8, V7, V6)
        )
        if design.proposals and not any(p.role == "test" for p in design.proposals):
            design = replace(
                design,
                questions=(
                    *design.questions,
                    "Confirm the feature suite and bootstrap before choosing a test path.",
                ),
            )
    if version in (VERSION, V9, V8, V7) and framework == "laravel":
        from app.services.planning.submission_design import strengthen

        design = strengthen(design, spec, cap, files, goal, durable=version in (VERSION, V9, V8))
    if version in (VERSION, V9, V8) and framework == "laravel":
        from app.services.planning.claim_design import add_claim_components

        design = add_claim_components(design, cap, files, composer)
    verify_design(design, matrix, files, composer.removesuffix("composer.json"))
    if version in (VERSION, V9):
        from app.services.planning.analysis_graph import certify

        return certify(design, matrix, spec, cap, files, composer, sources or {})
    return design


def from_archive(
    matrix: GapMatrix,
    spec: ServiceSpec,
    cap: CapabilityMap,
    goal: str,
    settings: Settings,
    archive_path: str,
    manifest: dict[str, str],
    *,
    version: str = VERSION,
) -> LaravelDesign:
    composers = [p for p in manifest if p.split("/")[-1] == "composer.json"]
    path = composers[0] if len(composers) == 1 else ""
    selected = {path}
    if version != LEGACY_VERSION and cap.repository_index:
        selected.update(
            sorted(
                f.path
                for f in cap.repository_index.files
                if f.role
                in {"model", "controller", "service", "request", "test", "migration", "frontend"}
                and f.state == "parsed"
            )[:None if version in (VERSION, V9) else 160]
        )
    if (
        version == VERSION
        and matrix.engine_version in {"gap-engine-1.2", "gap-engine-1.3"} and cap.repository_index
    ):
        selected.update(f.path for f in cap.repository_index.files
                        if f.role == "job" and f.state == "parsed")
    try:
        source = (
            read_planning_sources(settings, archive_path, cap, manifest, only=selected)
            if path
            else {}
        )
    except AIProvenanceError as exc:
        raise ValidationDomainError("Planning snapshot verification failed.") from exc
    return first_pass(
        matrix,
        spec,
        cap,
        set(manifest),
        goal,
        path,
        source.get(path, ""),
        sources=source,
        version=version,
    )
