"""Review-only decisions shared by every current design projection."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import replace

from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapMatrix
from app.services.planning.analysis_graph import Candidate, Graph
from app.services.planning.laravel_design import LaravelDesign, _clean
from app.services.planning.report_quality import operations, require
from app.services.planning.workflow_guidance import _leaves

COVERAGE = "Snapshot coverage · "
GATE = "Investigation required · "
MAPPING = "Proposed mapping · "
HOLD = "unresolved · proposed only · dispatch blocked"
ABSENCE = "NOT OBSERVED in this snapshot. Application-wide absence is unproven."
ATTEMPT = (
    "Keep a separate immutable attempt per dispatch with unique attempt UUID and non-null "
    "claim FK. Append dispatch, outcome and reviewer events without updating or deleting "
    "history. Recheck the immutable approved snapshot digest before every send. "
    "Succeeded and rejected claims are terminal. Never reopen them for retry."
)


def coverage(cap: CapabilityMap) -> str:
    c = cap.coverage
    idx = cap.repository_index
    states = Counter(f.state for f in idx.files) if idx else Counter()
    return (
        f"{COVERAGE}discovered {c.total_files_in_archive}, PHP analyzed {c.analyzed_php_files}, "
        f"excluded {c.excluded_files_count}, syntax errors {len(c.syntax_error_files)}, "
        f"version mismatches {len(c.version_mismatch_files)}, dynamic constructs "
        f"{len(c.unresolved_dynamic_constructs)}, truncated {c.truncated}. "
        + (
            "Index states " + ", ".join(f"{k} {v}" for k, v in sorted(states.items()))
            if states
            else "Index unavailable"
        )
        + ". Counts overlap. Non-PHP metadata is not PHP analysis."
    )


def gates(spec: ServiceSpec, matrix: GapMatrix) -> tuple[str, ...]:
    result = []
    groups = operations(matrix)
    for ep in spec.endpoints:
        op = f"{ep.method.upper()} {ep.path}"
        prefix = GATE + op + " · "

        def add(reason: str, start: str = prefix) -> None:
            result.append(start + _clean(reason) + " Block the affected decision until confirmed.")

        if any(i.matching_rule_id == "RULE-TOKEN-BOOTSTRAP" for i in groups.get(op, ())):
            add(
                "Inherited authentication conflicts with token issuance. Obtain the "
                "provider's initial credential and header contract apart from reviewer access."
            )
        unauthorized = any(
            str(r.status_code) == "401" and r.confidence == "documented" for r in ep.responses
        )
        for r in ep.responses:
            if (
                unauthorized
                and r.confidence == "inferred"
                and str(r.status_code) != "401"
                and re.search(r"invalid[- ]credentials", r.description or "", re.I)
            ):
                add(
                    f"Invalid credentials example HTTP {r.status_code} versus documented "
                    "HTTP 401. Obtain the authoritative status and error schema."
                )
            if str(r.status_code).startswith("2"):
                for schema in r.schemas_by_content_type.values():
                    props = schema.get("properties")
                    if isinstance(props, dict):
                        ids = [k for k in props if re.fullmatch(r"(?:\w+_)?id", k, re.I)]
                        if len(ids) > 1:
                            add(
                                "Confirm identifier ownership and which value to persist "
                                "or use for lookup. Do not interchange "
                                + ", ".join(sorted(ids))
                                + "."
                            )
        if not ep.request_body:
            continue
        for schema in ep.request_body.schemas_by_content_type.values():
            leaves = _leaves(schema)
            for field, child in leaves.items():
                names = {part.removesuffix("[]") for part in field.split(".")}
                for word in re.findall(r"Table field (\w+) optional", ep.description or ""):
                    if any(
                        word != name
                        and word.replace("_", "").lower() == name.replace("_", "").lower()
                        for name in names
                    ):
                        add(
                            f"Confirm the accepted wire spelling for {word} versus {field} "
                            "with an authoritative schema. Do not send either by inference."
                        )
                cond = child.get("x-postman-condition", "")
                if isinstance(cond, str) and cond.startswith("mandatory if "):
                    siblings = [
                        k
                        for k, v in leaves.items()
                        if k != field
                        and (
                            v.get("enum")
                            or str(v.get("x-postman-condition", "")).startswith("one of ")
                        )
                    ]
                    add(
                        f"{field} is {cond}. Confirm the discriminator and source in the "
                        "provider schema. Other enums cannot establish it. "
                        + ", ".join(siblings[:6])
                    )
    return tuple(dict.fromkeys(result))


def mapping_line(mapping: Candidate, graph: Graph, matrix: GapMatrix) -> str:
    ids = {
        i.requirement_id
        for i in matrix.items
        if i.service_spec_fact.spec_section == "endpoints.request"
    }
    rows = [d for d in graph.decisions if d.operation == mapping.operation and d.id in ids]
    require(
        len(rows) == 1 and mapping.status == "unresolved",
        "Mapping requires one unresolved request binding.",
    )
    row = rows[0]
    return (
        f"{row.id} · {mapping.operation} · {mapping.source} → {mapping.target} · {HOLD}. "
        f"Evidence {row.documentation}. Inferred source candidate. "
        f"Contract type {mapping.contract_type}, {mapping.requiredness}, nullable "
        f"{mapping.nullable}, "
        f"condition {mapping.condition}. Rationale to verify · {mapping.transformation}. "
        "Confirm type, business meaning, preconditions and transformation before approval."
    )


def attach(
    design: LaravelDesign, spec: ServiceSpec, cap: CapabilityMap, matrix: GapMatrix
) -> LaravelDesign:
    summary = coverage(cap)
    questions = gates(spec, matrix)
    notes = [
        *(
            f"{d.file_path}:{d.line} · {d.kind} · {d.reason}"
            for d in cap.coverage.unresolved_dynamic_constructs
        ),
        *(
            q.removeprefix("Source limit · ")
            for q in design.questions
            if q.startswith("Source limit · ")
        ),
        *cap.coverage.limitations,
        *(cap.repository_index.warnings if cap.repository_index else ()),
    ]
    for skipped in (*cap.coverage.syntax_error_files, *cap.coverage.version_mismatch_files):
        notes.append(f"{skipped.file_path} · {skipped.reason}")
    if cap.repository_index:
        notes.extend(
            f"{f.path} · {f.state} · {f.reason or 'inspect source'}"
            for f in cap.repository_index.files
            if f.state not in {"metadata", "parsed"}
        )
    warnings = tuple(dict.fromkeys("Source limit · " + _clean(x) for x in notes))
    entry = (
        "No safe component proposal. Resolve source or scope blockers first. This does "
        "not establish that the feature is absent."
    )
    sections = []
    for i, s in enumerate(design.sections):
        actions: list[str] = []
        if not i:
            actions.extend((summary, *questions))
            if not design.proposals:
                actions.append(entry)
        for a in s.actions:
            if a.startswith(MAPPING):
                left, arrow, right = a.partition(" → ")
                target, _, reason = right.partition(" · ")
                a = (
                    left
                    + arrow
                    + target
                    + " · "
                    + HOLD
                    + ". Verify candidate rationale · "
                    + reason
                )
            if a.startswith("Only a recorded authorized decision"):
                a = a.replace(
                    "unknown or rejected to retry_authorized", "unknown to retry_authorized"
                )
            actions.append(a)
        if any("UNIQUE (provider_id" in a for a in actions):
            actions.append(ATTEMPT)
        sections.append(replace(s, actions=tuple(actions)))
    return replace(
        design,
        sections=tuple(sections),
        questions=tuple(dict.fromkeys((*design.questions, *questions))),
        evidence=(*design.evidence, summary, *warnings),
    )


def review_lines(
    matrix: GapMatrix, design: LaravelDesign, graph: Graph, version: int
) -> tuple[str, ...]:
    if design.version != "evidence-design-v10":
        return ()
    scope: tuple[str, ...] = ()
    if matrix.engine_version in {"gap-engine-1.2", "gap-engine-1.3"}:
        from app.services.planning.design_scope import work_lines

        counts = Counter(d.disposition for d in graph.decisions)
        scope = (
            f"Design scope · {counts['proposed work']} proposed work items · "
            f"{counts['investigation']} investigations · {counts['optional']} optional · "
            f"{counts['preserve']} preserve. No implementation permission.",
            "Proposals cover design boundaries only. Resolve contract gates before any dispatch. "
            "The execution compiler requires verified targets and separate approval.",
            *(line for task in work_lines(matrix, design) for line in task.splitlines()),
            *(x for x in design.evidence if x.startswith("Static job path · ")),
        )
    return (
        *scope,
        f"Gap Analysis v{version} · Engine {design.version} · Design {design.digest()}",
        *(x for x in design.evidence if x.startswith((COVERAGE, "Source limit · "))),
        *(x for x in design.questions if x.startswith(GATE)),
        *(mapping_line(c, graph, matrix) for c in graph.candidates),
    )


def verify_bound_review(
    design: LaravelDesign, matrix: GapMatrix, cap: CapabilityMap, spec: ServiceSpec, graph: Graph
) -> None:
    expected = gates(spec, matrix)
    require(
        coverage(cap) in design.evidence
        and all(q in design.questions and q in design.sections[0].actions for q in expected),
        "Incomplete coverage or contract gates.",
    )
    for candidate in graph.candidates:
        mapping_line(candidate, graph, matrix)
    for section in design.sections:
        if any("UNIQUE (provider_id" in a for a in section.actions):
            require(ATTEMPT in section.actions, "Missing attempt history.")
        for action in section.actions:
            require(
                "unknown or rejected to retry_authorized" not in action,
                "Terminal outcome reopened.",
            )
            if action.startswith(MAPPING):
                require(HOLD in action, "Unlabelled proposed mapping.")
