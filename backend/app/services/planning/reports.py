"""Render version-bound integration reports entirely in memory."""

import io
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from docx import Document
from docx.document import Document as WordDocument
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

from app.schemas.ai import IntegrationPlanDraft, IntegrationPlanResponse
from app.schemas.documentation import EvidenceRef
from app.schemas.planning import GapItem, GapMatrix
from app.services.planning.evidence_review import reviewed_matrix
from app.services.planning.laravel_design import LaravelDesign, SuggestedComponent
from app.services.planning.report_quality import check_export
from app.services.planning.report_quality import operations as group_operations

DOCX_MEDIA = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_LABELS = {
    "optional_unselected": "Optional / no binding established",
    "already_implemented": "Already covered",
    "partially_implemented": "Needs improvement",
    "conflicting_implementation": "Needs correction",
    "missing": "New work",
    "requires_investigation": "Needs checking",
    "undetermined": "Not enough information",
}


def _text(value: str) -> str:
    return re.sub(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", value)


@dataclass(frozen=True)
class ReportContext:
    project: str
    goal: str
    api: str | None
    repository: str
    review_notes: tuple[str, ...] = ()


def _document(
    title: str, context: ReportContext, version: int, date: datetime, status: str
) -> WordDocument:
    doc = Document()
    doc.core_properties.title = title
    doc.core_properties.author = "Integration Automation Platform"
    doc.core_properties.created = date
    section = doc.sections[0]
    section.header.paragraphs[0].text = "Integration Automation Platform"
    footer = section.footer.paragraphs[0]
    footer.add_run(f"{title}   /   Version {version}   /   ")
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    footer._p.append(field)
    base = doc.styles["Normal"]
    base.font.name = "Calibri"
    base.font.size = Pt(11)
    for label, size in (("Title", 22), ("Heading 1", 16), ("Heading 2", 12)):
        style = doc.styles[label]
        style.font.name = "Calibri"
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor.from_string("204B66")
    doc.add_heading(title, 0)
    doc.add_paragraph(_text(context.project), "Subtitle")
    doc.add_paragraph(f"Version {version}  ·  {status}  ·  Analysis dated {date:%d %b %Y}")
    if context.api:
        doc.add_paragraph(_text(f"External API  {context.api}"))
    doc.add_paragraph(_text(f"Target application  {context.repository}"))
    return doc


def _bytes(doc: WordDocument) -> bytes:
    stream = io.BytesIO()
    doc.save(stream)
    return stream.getvalue()


def _doc_source(evidence: EvidenceRef) -> str:
    location: str | None
    if evidence.page_number is not None:
        location = f"page {evidence.page_number}"
    elif evidence.line_start is not None:
        location = f"line {evidence.line_start}"
    else:
        location = evidence.schema_path or evidence.anchor
    return f"{evidence.filename}, {location}" if location else evidence.filename


def _findings(context: ReportContext, matrix: GapMatrix) -> str:
    operations = [r.service_spec_fact.fact_key for r in matrix.items
                  if r.service_spec_fact.spec_section == "endpoints"]
    confirmed = sum(r.matching_rule_id == "RULE-EP-TRANSPORT" for r in matrix.items)
    if matrix.rules_version in {"gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25",
        "gap-rules-1.26"}:
        confirmed = sum(
            r.category == "endpoint" and r.status == "already_implemented"
            for r in matrix.items
        )
    topics = list(dict.fromkeys(
        r.service_spec_fact.spec_section.replace("endpoints.", "").replace(
            "responses.schemas", "PHP error-body handling"
        ).replace("_", " ")
        for r in matrix.items if r.status == "requires_investigation"
    ))
    changes = [f"{row.service_spec_fact.fact_key} · {row.recommended_next_action}"
               for row in matrix.items
               if row.status in {"partially_implemented", "missing", "conflicting_implementation"}]
    parts = [f"{context.project} reviewed against {context.api or 'the documented API'}. "
             f"{len(matrix.items)} requirements across {len(operations)} operations.",
             " · ".join(operations) + "." if operations else ""]
    if matrix.rules_version in {"gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25",
        "gap-rules-1.26"}:
        noun = "operation" if len(operations) == 1 else "operations"
        parts[0] = (
            f"{context.project} / {context.api or 'Documented API'}. "
            f"{len(matrix.items)} requirements across {len(operations)} {noun}."
        )
        topics = ["deployment configuration" if t == "base urls" else t for t in topics]
    observations = sum(
        row.category == "endpoint" and row.matching_rule_id == "RULE-REQUEST-OBSERVATION"
        for row in matrix.items
    )
    if observations:
        parts.append(
            f"Found candidate outbound code for {observations} of {len(operations)} operations. "
            "Trace the cited calls before adding any client. They remain unverified."
        )
    if confirmed:
        if matrix.rules_version in {"gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25",
            "gap-rules-1.26"}:
            parts.append(
                f"Static dispatch evidence for {confirmed} of {len(operations)}. "
                "Runtime behavior still needs testing."
            )
        else:
            parts.append(f"{confirmed} outbound routes confirmed by method and path shape.")
    elif operations and all(i.status == "missing" for i in matrix.items
                            if i.service_spec_fact.spec_section == "endpoints"):
        parts.append("No matching operation was found in the supplied snapshot. Confirm "
                     "repository completeness before creating new files.")
    if any(r.category == "authentication" and r.status == "already_implemented"
           for r in matrix.items):
        parts.append("Existing authentication evidence should be preserved.")
    if matrix.rules_version in {"gap-rules-1.25", "gap-rules-1.26"}:
        partial=sum(i.status=="partially_implemented" and
                    i.matching_rule_id=="RULE-REQUEST-OBSERVATION" for i in matrix.items)
        if partial:
            parts.append(f"{partial} partial findings have evidence but require verification "
                         "before edits.")
            changes=[f"{row.service_spec_fact.fact_key} · {row.recommended_next_action}"
                     for row in matrix.items if row.matching_rule_id!="RULE-REQUEST-OBSERVATION"
                     and row.status in {"partially_implemented","missing",
                                        "conflicting_implementation"}]
    if changes:
        parts.append(f"{len(changes)} change candidates before planning. "
                     + " ".join(changes[:4]))
    if topics:
        parts.append("Verify " + ", ".join(topics) + " before expanding scope.")
    return " ".join(parts)


def _limits(matrix: GapMatrix) -> list[tuple[str, list[str]]]:
    sections: list[tuple[str, list[str]]] = []
    if matrix.coverage_limitations:
        notes = list(dict.fromkeys(matrix.coverage_limitations))
        if matrix.rules_version in {"gap-rules-1.22", "gap-rules-1.23", "gap-rules-1.24",
            "gap-rules-1.25", "gap-rules-1.26"}:
            # The flow diagnostic already identifies the exact site and cause.
            # Keep work counters but avoid attributing the same site twice.
            sites = {x.partition(" · ")[0] for x in notes if "flow_budget_exhausted" in x}
            for i, note in enumerate(notes):
                if " calls inspected, " not in note or "Incomplete flow at " not in note:
                    continue
                prefix, _, rest = note.partition("Incomplete flow at ")
                site = rest.removesuffix(". Verify affected operations manually.")
                if site in sites:
                    notes[i] = prefix + "See the incomplete flow diagnostic below."
        sections.append(("Analysis limits", notes))
    if matrix.rules_version in {"gap-rules-1.21", "gap-rules-1.22", "gap-rules-1.23",
        "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"}:
        servers = list(dict.fromkeys(
            f"{item.service_spec_fact.fact_key} · {note}"
            for item in matrix.items for note in item.uncertainty_notes
            if note.startswith("Declared servers")
        ))
        if servers:
            sections.append(("Deployment uncertainty", [
                *servers, "Verify the active host, configuration overrides and any access "
                "conditions in the target environment. Static evidence cannot prove runtime use."
            ]))
    return sections


def gap_report(
    context: ReportContext, version: int, status: str, matrix: GapMatrix,
    *, design_note: str | None = None, decisions: tuple[str, ...] = (),
) -> bytes:
    matrix = reviewed_matrix(matrix)
    doc = _document("Gap Analysis Report", context, version, matrix.generated_at, status)
    if len(matrix.items) >= 25:
        doc.add_paragraph("Contents", "Subtitle")
        for title in ["Executive summary", *[v for k,v in _LABELS.items()
                       if any(i.status == k for i in matrix.items)],
                       *(["Analysis limits"] if matrix.coverage_limitations else []),
                       "Review checklist"]:
            doc.add_paragraph(title, "List Bullet")
        doc.add_paragraph().paragraph_format.page_break_before = True
    doc.add_heading("Executive summary", 1)
    if design_note:
        doc.add_paragraph(design_note)
    if decisions:
        doc.add_heading("Shared decision index", 1)
        for decision in decisions:
            doc.add_paragraph(_text(decision))
    for note in context.review_notes:
        doc.add_paragraph(_text(note))
    doc.add_paragraph(_provenance(matrix), "Caption")
    for block in _dimensions(matrix):
        if block.kind == "sub":
            doc.add_heading(_text(block.text), 2)
        else:
            doc.add_paragraph(_text(block.text))
    doc.add_paragraph(_text(_findings(context, matrix)))
    counts = matrix.summary
    doc.add_paragraph(
        f"Of {counts.total_requirements} requirements, {counts.already_implemented} are covered, "
        f"{counts.partially_implemented} need improvement and {counts.missing} are classified "
        "as new work in this snapshot. "
        f"{counts.conflicting_implementation} need correction and "
        f"{counts.requires_investigation + counts.undetermined} need checking."
        + (f" {counts.optional_unselected} optional inputs need no work by default."
           if counts.optional_unselected else "")
    )
    doc.add_paragraph(
        f"API requirements v{matrix.service_spec_version} / "
        f"Application analysis v{matrix.capability_map_version}"
    )
    for key, label in _LABELS.items():
        items = [item for item in matrix.items if item.status == key]
        if not items:
            continue
        doc.add_heading(label, 1)
        for item in items:
            doc.add_heading(_text(item.requirement_description), 2)
            if decisions and "Engine evidence-design-v10" in decisions[0] and key=="missing":
                from app.services.planning.review_facts import ABSENCE
                doc.add_paragraph(ABSENCE)
            doc.add_paragraph(_text(f"{item.requirement_id} · {item.confidence}"), "Caption")
            doc.add_paragraph(_text(item.explanation))
            paths = item.service_spec_fact.details_json.get("postman_input_paths")
            if isinstance(paths, dict):
                for path, field in sorted(paths.items()):
                    if isinstance(field, dict):
                        labels = [str(field[k]) for k in (
                            "type", "x-postman-requirement", "x-postman-condition",
                            "x-postman-placeholder", "x-postman-data-uri-prefix",
                        ) if k in field]
                        doc.add_paragraph(_text(f"{path} · {', '.join(labels)}"), "List Bullet")
            doc.add_paragraph(_text(item.recommended_next_action), "List Bullet")
            doc.add_paragraph(_text(f"{item.risk_level.capitalize()} risk. {item.risk_or_impact}"))
            for note in item.uncertainty_notes:
                if matrix.rules_version in {"gap-rules-1.21",
                    "gap-rules-1.22", "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25",
                        "gap-rules-1.26"
                } and note.startswith("Declared servers"):
                    continue
                doc.add_paragraph(_text(note), "List Bullet")
            sources = [_doc_source(ev) for ev in item.doc_evidence]
            sources.extend(
                f"{ev.file_path}, lines {ev.line_start}–{ev.line_end} · {ev.symbol_name or 'file'}"
                for ev in item.code_evidence
            )
            if sources:
                doc.add_paragraph(
                    _text("Evidence · " + " / ".join(dict.fromkeys(sources))), "Caption"
                )
    for title, notes in _limits(matrix):
        doc.add_heading(title, 1)
        for note in notes:
            doc.add_paragraph(_text(note), "List Bullet")
    doc.add_heading("Review checklist", 1)
    for item in sorted(
        (i for i in matrix.items if i.actionable),
        key=lambda i: ["critical", "high", "medium", "low"].index(i.risk_level),
    ):
        doc.add_paragraph(_text(item.recommended_next_action), "List Bullet")
    return _bytes(doc)


@dataclass
class _Block:
    kind: str
    text: str = ""
    rows: tuple[tuple[str, ...], ...] = ()


def _provenance(matrix: GapMatrix) -> str:
    return (f"Matcher {matrix.rules_version} · Spec v{matrix.service_spec_version} · "
            f"Code Map v{matrix.capability_map_version}\n"
            f"Repository SHA-256 · {matrix.snapshot_hash}\n"
            f"Documentation bundle · {matrix.doc_bundle_hash}")


def _dimensions(matrix: GapMatrix) -> list[_Block]:
    blocks = [_Block("sub", "Operation coverage"),
              _Block("text", "An outbound match confirms transport only. Evaluate the method, "
                     "route, inputs, response and tests separately. Static evidence does not "
                     "establish runtime compliance.")]
    for op, group in group_operations(matrix).items():
        endpoint = next(i for i in group if i.service_spec_fact.spec_section == "endpoints")
        confirmed = endpoint.matching_rule_id == "RULE-EP-TRANSPORT"

        def status(*sections: str, group: list[GapItem] = group) -> str:
            return ", ".join(dict.fromkeys(
                _LABELS[i.status] for i in group if i.service_spec_fact.spec_section in sections
            )) or "No separate finding"

        blocks.append(_Block("sub", op))
        blocks.append(_Block("text", (
            "Transport present · method confirmed · route shape confirmed. "
            "Check actual ID substitution separately." if confirmed else endpoint.explanation
        )))
        blocks.append(_Block("text",
            f"Auth · {status('endpoints.auth')} / Headers · {status('required_headers')} / "
            f"Parameters · {status('endpoints.parameters')} / Body · {status('endpoints.request')}"
        ))
        blocks.append(_Block("text",
            f"Responses · {status('endpoints.responses')} / "
            f"Error bodies · {status('endpoints.responses.schemas')} / "
            "Behavioral tests · execution unverified"
        ))
    return blocks


def _work_item(item: GapItem) -> str:
    fact = item.service_spec_fact
    if fact.spec_section == "endpoints.responses.schemas":
        return ("Error parsing · Compare a conforming and malformed error with a fake. "
                "Record what reaches the caller and reload the record. Close when parsing "
                "and the persisted failure outcome are established.")
    if fact.spec_section == "endpoints.parameters":
        return ("Dynamic parameter · Inspect the value source and capture the actual URL "
                "with valid, empty and reserved-character inputs. Confirm encoding and guards.")
    if fact.spec_section == "endpoints.responses":
        return ("Runtime behavior · Capture each documented result, exception and before/after "
                "state. Close when no failure is persisted as success.")
    if fact.spec_section == "endpoints.request":
        return ("Test coverage · Compare the validator and captured body with each schema "
                "constraint, including invalid input. Record any paths bypassing validation.")
    return "Static evidence · Trace the cited source and confirm the result with a focused test."


def _status(plan: IntegrationPlanResponse) -> str:
    if plan.is_stale:
        return "Outdated"
    label = ("Submitted for review" if plan.status == "awaiting_approval"
             else plan.status.replace("_", " ").capitalize())
    return label if plan.is_current else label + " · Historical"


def _plan_blocks(
    context: ReportContext, plan: IntegrationPlanResponse, matrix: GapMatrix
) -> list[_Block]:
    check_export(matrix, plan)
    groups = group_operations(matrix)
    draft = plan.plan_json
    review = draft.plan_review
    steps = sorted(plan.steps, key=lambda step: step.step_order)
    reviews = {step.step_id: step for step in review.steps} if review else {}
    dispositions = {row.requirement_id: row for row in review.dispositions} if review else {}
    items = {item.requirement_id: item for item in matrix.items}
    guides = {rid: guide for rec in reviews.values() for rid, guide in rec.guidance.items()}
    blocks: list[_Block] = []

    def add(kind: str, text: str) -> None:
        blocks.append(_Block(kind, _text(text)))

    def section(title: str, entries: list[str]) -> None:
        add("heading", title)
        for entry in dict.fromkeys(entries):
            add("bullet", entry)

    add("heading", "Executive summary")
    offline_ops = {
        review.operation_evidence[s.requirement_id].operation
        for rec in reviews.values() for s in rec.scope
        if review and s.evidence_id.startswith("target-v1:")
    }
    if offline_ops:
        add("text", f"{context.project} / {context.api}. {len(items)} requirements. "
            "Only fixed, offline request targets and their unit tests are scoped for "
            + ", ".join(sorted(offline_ops)) + ". Provider dispatch is still missing.")
    else:
        add("text", _findings(context, matrix))
    add("text", draft.executive_summary)
    add("text", f"Based on Gap Analysis v{plan.gap_matrix_version}.")
    add("caption", _provenance(matrix))
    if plan.is_stale:
        add("text", "The source inputs changed after this plan was generated.")
    estimate = draft.complexity_estimate
    add("text", f"Effort estimate · {estimate.estimated_person_days_range or 'Not estimated'}. "
        f"{estimate.estimate_disclaimer}")
    blocks.extend(_dimensions(matrix))
    add("heading", "Application and technology")
    add("text", f"PHP · {plan.primary_framework} · Code Map v{plan.capability_map_version}")

    if review:
        for note in dict.fromkeys(review.analysis_notes):
            if not any(note.startswith(op + " · ") for op in groups):
                add("bullet", note)
    add("heading", "External API integration")
    add("text", f"{context.api or 'API specification'} · Spec v{plan.service_spec_version}")
    # A verified or investigation-only operation has no implementation step.
    endpoints = {i.service_spec_fact.fact_key: i for i in items.values()
                 if i.service_spec_fact.spec_section == "endpoints"}
    operations = dict.fromkeys(endpoints)
    if review:
        for evidence_row in review.operation_evidence.values():
            operations[evidence_row.operation] = None
    if operations:
        add("text", " · ".join(operations))
    remaining = [op for op in endpoints if not any(g.operation == op for g in guides.values())]
    notes = review.analysis_notes if review else []

    def facts_for(op: str, section_name: str) -> list[str]:
        return [f"{i.requirement_description} · {i.explanation}" for i in items.values()
                if i.service_spec_fact.spec_section == section_name
                and i.service_spec_fact.fact_key.startswith(op + " ")]
    add("heading", "Existing implementation")
    add("text", draft.current_capabilities_summary)
    for op, endpoint in endpoints.items():
        add("bullet", f"{op} · {endpoint.explanation}")
    for entry in dict.fromkeys(line for guide in guides.values() for line in guide.current):
        add("bullet", entry)
    shown: set[tuple[str, tuple[str, ...]]] = set()
    for guide in guides.values():
        mapping = (guide.operation, tuple(guide.source_lines))
        if guide.source_lines and mapping not in shown:
            shown.add(mapping)
            add("caption", f"{guide.operation} · Existing PHP mappings from the snapshot")
            add("code", "\n".join(guide.source_lines))
    add("heading", "Requirement traceability")
    rows = [("Requirement", "Contract", "Finding", "Disposition")]
    for rid, item in items.items():
        row = dispositions.get(rid)
        action = ("Preserve" if item.status == "already_implemented" else "See saved plan")
        if item.status == "optional_unselected":
            action = "Omit unless requested"
        if row:
            action = row.step_id or row.kind.replace("_", " ").capitalize()
        rows.append((rid, item.service_spec_fact.fact_key, _LABELS[item.status], action))
    blocks.append(_Block("table", rows=tuple(rows)))
    section("Architecture and call flow", [
        f"{guide.operation} · {line}" for guide in guides.values() for line in guide.related
        if not line.startswith(("Same method only", "Further callers", "Test reference"))
    ] + [
        line for op in remaining for line in (
            [n for n in notes if n.startswith(op + " · Static call")]
            or [f"{op} · {endpoints[op].explanation} Caller chain unconfirmed."]
        )
    ] or ["Caller evidence is unavailable in this version. Verify the entry point manually."])
    add("heading", "File-by-file changes")
    for rec in reviews.values():
        for scope in rec.scope:
            add("sub", f"{rec.step_id} · {scope.action.capitalize()} {scope.file_path}")
            add("code", scope.symbol)
            if scope.evidence_id.startswith("target-v1:"):
                add("caption", f"{scope.requirement_id} - "
                    + dispositions[scope.requirement_id].reason)
            else:
                add("caption", f"{scope.requirement_id} · Evidence {scope.evidence_id}")
        for test in rec.supporting_tests:
            add("bullet", f"{test.action.capitalize()} {test.file_path} · {test.test_class}")
    if not reviews:
        for step in steps:
            paths = ", ".join(step.affected_files_json) or "Scope unavailable"
            add("text", f"{step.step_id} · {paths}")
    add("heading", "Ordered implementation steps")
    if not steps:
        add("text", "No implementation step is authorized by this plan.")
    for step in steps:
        add("sub", f"{step.step_id} · {step.title}")
        if step.step_id in reviews and any(
            s.evidence_id.startswith("target-v1:") for s in reviews[step.step_id].scope
        ):
            intro, _, template = step.description.partition("<?php")
            add("text", intro)
            add("code", "<?php" + template)
        else:
            add("text", step.description)
        add("caption", "Depends on · " + (", ".join(step.depends_on_json) or "No prerequisites"))
        for rid in step.target_requirement_ids_json:
            if rid not in items:
                add("caption", f"{rid} · No supporting evidence in this version.")
                continue
            item = items[rid]
            add("text", f"{rid} · {item.risk_level} risk · {item.explanation}")
            add("caption", f"See {rid} in Gap Analysis for source locations.")
            if not item.code_evidence and not item.doc_evidence:
                for ev in item.evidence_refs:
                    add("caption", f"{ev.symbol_or_path or ''} {ev.location}")
            if rid in guides:
                guide = guides[rid]
                for line in guide.instructions:
                    if line not in step.description:
                        add("bullet", line)
                if guide.examples:
                    add("caption", "Proposed mapping · verify the input source before editing")
                    for line in guide.examples:
                        add("code", line)
        add("text", "Acceptance criteria")
        for criterion in step.acceptance_criteria_json:
            add("bullet", criterion)
    add("heading", "Request and response examples")
    shown_responses: set[tuple[str, str]] = set()
    for rid, guide in guides.items():
        add("sub", f"{rid} · {guide.operation}")
        if review and (evidence := review.operation_evidence.get(rid)):
            constraints = ", ".join(evidence.documented_constraints)
            if constraints and not any(
                constraints in check.expected_result
                for rec in reviews.values() for check in rec.checks if check.requirement_id == rid
            ):
                add("text", "Request constraints · " + constraints)
            if evidence.missing_payload_fields:
                add("text", "Missing fields · " + ", ".join(evidence.missing_payload_fields))
        if guide.request_examples:
            add("caption", "Proposed JSON fragments for separate requests. Keep existing fields.")
            for fragment in guide.request_examples:
                add("code", fragment)
        for example in guide.responses:
            if (guide.operation, example) not in shown_responses:
                shown_responses.add((guide.operation, example))
                add("bullet", example)
    for op in remaining:
        add("sub", op)
        for detail in facts_for(op, "endpoints.request"):
            add("text", f"Request · {detail}")
        for req in groups[op]:
            if req.service_spec_fact.spec_section == "endpoints.parameters":
                add("text", req.explanation)
        for finding in items.values():
            fact = finding.service_spec_fact
            if fact.spec_section == "endpoints.responses" and fact.fact_key == op + " responses":
                add("text", finding.explanation + " " + finding.recommended_next_action)
    for op, group in groups.items():
        errors = [i for i in group if i.service_spec_fact.spec_section
                  == "endpoints.responses.schemas"]
        if errors:
            add("bullet", op + " · Documented error bodies · " + " / ".join(
                str(i.service_spec_fact.details_json.get("status_code")) + " → " +
                ", ".join(i.service_spec_fact.details_json.get("fields") or ["see schema"])
                for i in errors
            ) + ". See investigations for PHP parsing evidence.")
    if not guides and not remaining:
        add("text", "No operation examples were saved for this version.")
    section("Authentication and security", [
        f"{guide.operation} · {guide.authentication}" for guide in guides.values()
    ] + [
        f"{op} · {line}" for op in remaining
        for line in ((facts_for(op, "endpoints.auth") or ["Verify authentication applicability."])
                     + facts_for(op, "required_headers"))
    ] or [entry.implementation_notes for entry in draft.auth_and_security_requirements]
        or ["Verify authentication against the pinned specification before changing credentials."])
    add("heading", "Testing strategy")
    add("text", f"Test runner · {draft.testing_strategy.framework_test_runner}")
    if draft.existing_files_to_reference:
        add("caption", "Reference files · " + ", ".join(dict.fromkeys(
            ref.file_path for ref in draft.existing_files_to_reference
        )))
    references: dict[str, list[str]] = {}
    for rec in reviews.values():
        for rid, advice in rec.guidance.items():
            for line in advice.testing:
                if " · test" in line and ".php" in line:
                    if ("preserve rejection" in line and
                            items[rid].service_spec_fact.spec_section != "endpoints.responses"):
                        continue
                    references.setdefault(line, []).append(f"{rec.step_id} / {rid}")
    for line, ids in references.items():
        add("bullet", f"Existing · {', '.join(ids)} · {line}")
    add("caption", "Keep existing regressions. Proposed cases below are not test run results.")
    seen_checks: set[str] = set()
    for op in endpoints:
        add("sub", op)
        if op in offline_ops:
            add("bullet", "Compare the exact verb and path. Assert zero network calls and "
                "no credentials. Response and persistence tests belong to future work.")
            continue
        for finding in items.values():
            if (finding.service_spec_fact.spec_section == "endpoints.responses"
                    and finding.service_spec_fact.fact_key == op + " responses"):
                codes = finding.service_spec_fact.details_json.get("status_codes", [])
                add("bullet", finding.recommended_next_action)
                if finding.matching_rule_id == "RULE-RESP-VERIFY-GUARD":
                    failures = ", ".join(str(c) for c in codes if str(c).startswith(("4", "5")))
                    if failures:
                        add("bullet", f"Proposed negative cases · {failures}. Assert failure "
                            "propagates and no successful state is written.")
                if "204" in codes:
                    add("bullet", "On an empty HTTP 204, assert no JSON decoding. Preserve the "
                        "success transition. On a documented conflict assert the error reaches "
                        "the caller and no success transition occurs.")
        response_ids = [i.requirement_id for i in groups[op]
                        if i.service_spec_fact.spec_section == "endpoints.responses"]
        for note in notes:
            if note.startswith(op + " · HTTP "):
                add("bullet", note)
            if op in remaining and note.startswith(op + " · Retain existing regression"):
                add("bullet", ", ".join(response_ids) + " · " + note)
        auth_checks = [i.service_spec_fact.fact_key[len(op):].strip() for i in groups[op]
                       if i.service_spec_fact.spec_section == "required_headers"]
        if auth_checks:
            add("bullet", "Assert " + ", ".join(auth_checks)
                + " on this request. Check authentication independently with dummy credentials.")
        if any("::handle" in note and note.startswith(op + " · Static call") for note in notes):
            add("bullet", "Exercise the controller and job separately. Fake success and each "
                "documented failure. Reload the intended record. Verify failure leaves it "
                "unchanged and confirm the job failure policy separately.")
    for rec in reviews.values():
        add("sub", rec.step_id)
        for check in rec.checks:
            add("text", f"{check.requirement_id} · {check.scenario}")
        for test in rec.supporting_tests:
            add("text", test.reason)
            for method in test.test_methods:
                add("code", f"{test.file_path} · {test.test_class}::{method}")
                add("bullet", test.acceptance_by_method[method])
        for guide in rec.guidance.values():
            for line in guide.testing:
                if (not line.startswith(("Modify ", "Create ", "HTTP "))
                        and " · test" not in line and line not in seen_checks):
                    add("bullet", line)
                    seen_checks.add(line)
    if guides:
        for check_text in draft.testing_strategy.contract_checks:
            add("bullet", check_text)
    else:
        tests = draft.testing_strategy
        for task in (
            tests.unit_tests + tests.mock_integration_tests
            + tests.contract_checks + tests.regression_scope
        ):
            if "auth_schemes" in matrix.unknown_spec_fields and task == (
                "Validate client DTO mapping and authentication headers offline."
            ):
                task = "Validate the documented request mapping with an HTTP fake."
            add("bullet", task)
    section("Configuration and database", [
        f"{db.change_type} · {db.target} · {db.reason}" for db in draft.database_changes
        if db.change_type != "none_required"
    ] or ["No database change is scoped. Confirm existing configuration before editing."])
    section("Dependencies and risks", [
        f"{edge.requirement_id} depends on {edge.prerequisite_id} · {edge.basis.replace('_', ' ')}"
        for edge in (review.prerequisites if review else [])
    ] + [f"{risk.risk} {risk.mitigation}" for risk in draft.risks_and_dependencies]
        + [f"{rid} · {items[rid].risk_or_impact}" for rid in guides]
        or ["Review unresolved requirements before starting dependent work."])
    section("Manual developer checklist", [
        f"{step.step_id} · {step.title} · {', '.join(step.affected_files_json)}" for step in steps
    ] or ["Resolve the open questions and regenerate scope before editing."])
    section("Final verification checklist", [
        "Compare the final diff with the approved files and methods.",
        ("Check the returned target arrays and verify zero dispatch." if offline_ops else
         "Capture requests offline and check each step's acceptance criteria."),
        "Run the affected tests and regression suite. Record failures and untested outcomes.",
        "Verify the delivery commit matches the sandbox receipt before accepting.",
    ])
    for op, group in groups.items():
        ids = [x.requirement_id for x in group if x.actionable]
        links = sorted({d.step_id for k, d in dispositions.items() if k in ids and d.step_id})
        actions = ", ".join(links) or "Preserve behavior and verify evidence"
        tasks = {
            "Dependencies and risks": f"{op} · {len(ids)} open findings. Check shared callers.",
            "Manual developer checklist": f"{op} · {actions}.",
            "Final verification checklist": (
                f"{op} - Assert the exact method and path and no writes."
                if op in offline_ops else f"{op} · Capture request and persisted result."
            ),
        }
        for title, line in tasks.items():
            pos = next(n for n,b in enumerate(blocks) if b.kind == "heading" and b.text == title)
            blocks.insert(pos+1, _Block("bullet", line))
    add("heading", "Investigations, deferrals and out-of-scope requirements")
    if outstanding_count := sum(d.kind == "investigation" for d in dispositions.values()):
        add("text", f"{outstanding_count} investigations. Source and offline tests can establish "
            "client behavior. Only a provider sandbox or documented clarification can confirm "
            "live outcomes. Do not infer retry permission from a successful fake.")
    outstanding = [(rid, row) for rid, row in dispositions.items() if row.kind != "implementation"]
    for rid, decision in outstanding:
        issue = items[rid]
        add("sub", f"{rid} · {decision.kind.replace('_', ' ')}")
        add("text", issue.service_spec_fact.fact_key + " · " + issue.explanation)
        if decision.reason not in issue.explanation:
            add("text", decision.reason)
        if decision.kind == "investigation":
            for question in draft.open_questions:
                if (question.related_requirement_id == rid
                        and issue.service_spec_fact.spec_section == "endpoints.responses.schemas"):
                    add("text", question.question)
            add("text", _work_item(issue))
            blocked = [d.step_id for d in dispositions.values() if d.step_id and review
                       and any(e.prerequisite_id == rid and e.requirement_id == d.requirement_id
                               for e in review.prerequisites)]
            add("caption", ("Declared prerequisite for " + ", ".join(blocked)) if blocked else
                "No direct step prerequisite. Fakes can check local behavior only. "
                "Confirm unresolved contract decisions with the provider.")
        locations = dict.fromkeys(
            f"{ev.file_path}:{ev.line_start} {ev.symbol_name or ''}" for ev in issue.code_evidence
            if ev.symbol_name and "::" in ev.symbol_name
        )
        add("caption", "Inspect · " + (" / ".join(locations)
            or "See the matching Gap Analysis evidence or ask the provider."))
    for question in draft.open_questions:
        if question.related_requirement_id not in dict(outstanding):
            add("text", f"{question.question} {question.why_needed}")
    if not outstanding and not draft.open_questions:
        add("text", "No outstanding decisions recorded.")
    if len(steps) >= 5 or len(items) >= 25:
        blocks.insert(0, _Block("contents"))
    if matrix.rules_version in {"gap-rules-1.21", "gap-rules-1.22", "gap-rules-1.23",
        "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"}:
        for title, notes in _limits(matrix):
            add("heading", title)
            for note in notes:
                add("bullet", note)
    _check_sections(blocks, matrix)
    return blocks


def _check_sections(blocks: list[_Block], matrix: GapMatrix) -> None:
    from app.services.planning.report_quality import require

    sections: dict[str, list[str]] = {}
    target: list[str] = []
    for block in blocks:
        if block.kind == "heading":
            target = sections.setdefault(block.text, [])
        target.append(block.text)
        target.extend(cell for row in block.rows for cell in row)
    for title in ("Executive summary", "External API integration", "Existing implementation",
                  "Architecture and call flow", "Requirement traceability",
                  "Request and response examples", "Authentication and security",
                  "Testing strategy", "Dependencies and risks", "Manual developer checklist",
                  "Final verification checklist"):
        body = " ".join(sections.get(title, []))
        for op in group_operations(matrix):
            require(re.search(re.escape(op) + r"(?=\s|$|[.,])", body),
                    f"Missing {op} in {title}.")


def verify_publication(
    draft: IntegrationPlanDraft, matrix: GapMatrix, context: ReportContext,
) -> None:
    """Run the same layout and content checks before changing current plan state."""
    from types import SimpleNamespace
    from typing import cast

    steps = [
        SimpleNamespace(**step.model_dump(), **{
            key + "_json": getattr(step, key)
            for key in ("affected_files", "target_requirement_ids", "acceptance_criteria",
                        "depends_on")
        }) for step in draft.api_integration_steps
    ]
    preview = SimpleNamespace(
        plan_json=draft, steps=steps, status="ready_for_review", is_current=True,
        is_stale=False, primary_framework=matrix.primary_framework,
        service_spec_version=matrix.service_spec_version, gap_matrix_version="pending",
        capability_map_version=matrix.capability_map_version, snapshot_hash=matrix.snapshot_hash,
    )
    from app.services.planning.report_quality import require

    blocks = _plan_blocks(context, cast(IntegrationPlanResponse, preview), matrix)
    if not draft.plan_review:
        return
    # Independently read the actual trace table, not merely the source block count.
    word = Document(io.BytesIO(_render_word(Document(), blocks)))
    markdown = _render_markdown("Plan", context, blocks).decode()
    gap = Document(io.BytesIO(gap_report(context, 1, "Preview", matrix)))
    actual = [tuple(c.text for c in row.cells) for table in word.tables
              if table.rows[0].cells[0].text == "Requirement" for row in table.rows[1:]]
    expected = []
    by_id = {d.requirement_id: d for d in draft.plan_review.dispositions}
    for item in matrix.items:
        rid = item.requirement_id
        decision = by_id.get(rid)
        if decision:
            action = decision.step_id or decision.kind.replace("_", " ").capitalize()
        elif item.status == "optional_unselected":
            action = "Omit unless requested"
        else:
            require(item.status == "already_implemented", "Missing actionable disposition.")
            action = "Preserve"
        expected.append((rid, item.service_spec_fact.fact_key, _LABELS[item.status], action))
    require(actual == expected, "Rendered Word trace differs from planning decisions.")
    clean = re.sub(r"\\([\\`*_\[\]<>|#!~])", r"\1", markdown)
    lines = set(clean.splitlines())
    require(all("| " + " | ".join(row) + " |" in lines for row in expected),
            "Rendered Markdown trace differs from planning decisions.")
    observed = {}
    heading = ""
    for p in gap.paragraphs:
        if p.style and p.style.name == "Heading 1":
            heading = p.text
        if p.style and p.style.name == "Caption":
            rid = p.text.partition(" · ")[0]
            if rid in by_id or rid.startswith("REQ-"):
                require(rid not in observed, "Duplicate Gap Analysis row.")
                observed[rid] = heading
    require(observed == {r[0]: r[2] for r in expected}, "Rendered findings disagree.")


def plan_report(context: ReportContext, plan: IntegrationPlanResponse, matrix: GapMatrix) -> bytes:
    doc = _document("Implementation Plan", context, plan.version, plan.generated_at, _status(plan))
    blocks = _plan_blocks(context, plan, matrix)
    return _render_word(doc, blocks)


def _render_word(doc: WordDocument, blocks: list[_Block]) -> bytes:
    section_number = 0
    for block in blocks:
        if block.kind == "contents":
            doc.add_paragraph("Contents", "Subtitle")
            for n, title in enumerate(b.text for b in blocks if b.kind == "heading"):
                link = OxmlElement("w:hyperlink")
                link.set(qn("w:anchor"), f"section{n}")
                line = doc.add_paragraph()
                run = line.add_run(f"{n + 1}. {title}")
                run.font.color.rgb = RGBColor.from_string("155D85")
                link.append(run._r)
                line._p.append(link)
            doc.add_paragraph().paragraph_format.page_break_before = True
        elif block.kind == "table":
            table = doc.add_table(rows=0, cols=len(block.rows[0]))
            table.style = "Light Shading Accent 1"
            for index, row in enumerate(block.rows):
                table_row = table.add_row()
                # Keep each evidence ID on the same page as its decision and rationale.
                table_row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
                for cell, value in zip(table_row.cells, row, strict=True):
                    cell.text = _text(value)
                    if index == 0:
                        cell.paragraphs[0].paragraph_format.keep_with_next = True
            table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        elif block.kind in {"heading", "sub"}:
            heading = doc.add_heading(block.text, 1 if block.kind == "heading" else 2)
            if block.kind == "heading" and blocks[0].kind == "contents":
                start = OxmlElement("w:bookmarkStart")
                start.set(qn("w:id"), str(section_number))
                start.set(qn("w:name"), f"section{section_number}")
                end = OxmlElement("w:bookmarkEnd")
                end.set(qn("w:id"), str(section_number))
                heading._p.insert(1, start)
                heading._p.append(end)
                section_number += 1
        elif block.kind == "code":
            run = doc.add_paragraph().add_run(block.text)
            run.font.name = "Consolas"
            run.font.size = Pt(10)
        else:
            style = {"bullet": "List Bullet", "caption": "Caption"}.get(block.kind, "Normal")
            doc.add_paragraph(block.text, style)
    return _bytes(doc)


def plan_markdown(
    context: ReportContext, plan: IntegrationPlanResponse, matrix: GapMatrix
) -> bytes:
    return _render_markdown(
        f"Implementation Plan v{plan.version} · {_status(plan)}", context,
        _plan_blocks(context, plan, matrix),
    )


def _render_markdown(title: str, context: ReportContext, blocks: list[_Block]) -> bytes:
    def escape(value: str) -> str:
        text = " ".join(_text(value).splitlines()).strip()
        return re.sub(r"([\\\x60*_\[\]<>|#!~])", r"\\\1", text)

    lines = [f"# {title}", escape(context.project), escape(context.repository)]
    for block in blocks:
        if block.kind == "contents":
            lines.append("**Contents**")
            for title in (b.text for b in blocks if b.kind == "heading"):
                slug = re.sub(r"[^a-z0-9 -]", "", title.lower()).replace(" ", "-")
                lines.append(f"- [{escape(title)}](#{slug})")
        elif block.kind == "table":
            rows = ["| " + " | ".join(map(escape, row)) + " |" for row in block.rows]
            rows.insert(1, "| " + " | ".join("---" for _ in block.rows[0]) + " |")
            lines.append("\n".join(rows))
        elif block.kind == "code":
            lines.append("    " + "\n    ".join(block.text.splitlines()))
        else:
            prefix = {"heading": "## ", "sub": "### ", "bullet": "- "}.get(block.kind, "")
            lines.append(prefix + escape(block.text))
    return ("\n\n".join(lines) + "\n").encode()


def design_report(
    context: ReportContext, matrix: GapMatrix, design: LaravelDesign, version: int,
    *, markdown: bool,
) -> bytes:
    """One rendering path for both formats. This is never an approval document."""
    from app.services.planning.analysis_graph import checked_graph
    if design.version in ("evidence-design-v9", "evidence-design-v10"):
        graph = checked_graph(matrix, design)
    matrix = reviewed_matrix(matrix)
    outcomes: dict[str, str] = {}
    proposal_blocks: list[_Block] = []
    if design.version in ("evidence-design-v9", "evidence-design-v10"):
        outcomes = {d.id: d.disposition for d in graph.decisions}
        if matrix.engine_version in {"gap-engine-1.2", "gap-engine-1.3"}:
            from app.services.planning.design_scope import work_lines

            tasks = work_lines(matrix, design)
            proposal_blocks.append(_Block(
                "text", f"{len(tasks)} proposed work items · "
                f"{list(outcomes.values()).count('optional')} optional. "
                "See the shared decision index for each requirement and its source."
            ))
            if tasks:
                proposal_blocks.append(_Block("heading", "Proposed work before approval"))
                for task in tasks:
                    proposal_blocks.extend(_Block("text", line) for line in task.splitlines())
    investigations = sum(outcomes.get(r, "investigation") == "investigation"
                         for s in design.sections for r in s.requirements)
    title = "Implementation Plan · Design only"
    blocks = [
        _Block("text", _text(design.objective)),
        _Block("text", f"{investigations} investigations · "
               f"{len(design.proposals)} proposed components"
               + ("" if matrix.engine_version == "gap-engine-1.3"
                  else " · zero executable changes")),
        _Block("text", "Review the proposed changes with the developer. Confirm target files "
               "and resolve contract questions before approval. No edits are authorized."
               if matrix.engine_version == "gap-engine-1.3" else
               "Executable review stopped. No approved edits, patch steps or "
               "execution permissions. Resolve investigations and generate a new plan "
               "against verified sources before approval."),
        _Block("text", f"New work ({matrix.summary.missing}) describes missing evidence in "
               "the snapshot. Investigation describes what to verify before any code change."),
        *(_Block("text", _text(note)) for note in context.review_notes),
        *proposal_blocks,
        _Block("heading", "Repository evidence"),
        _Block("text", "These examples establish conventions only. They do not establish "
               "provider support or authorize edits."),
        *(_Block("text" if value.startswith("Static job path · ") else "bullet", value)
          for value in design.evidence),
        _Block("heading", "Proposed components"),
        _Block("text", "Proposed names only. Check for existing equivalents, autoloading "
               "and naming conflicts in the complete repository before creating files."),
    ]
    for component in design.proposals:
        if isinstance(component, SuggestedComponent):
            blocks.append(_Block("heading", f"Suggested {component.role} · {component.path}"))
            blocks.append(_Block("text", f"{component.symbol} — {component.purpose}"))
            blocks.extend(_Block("bullet", line) for line in component.review_lines())
        else:
            blocks.append(_Block("bullet", f"{component.path} · {component.symbol} — "
                                 f"{component.purpose}."))
    if not design.proposals:
        blocks.append(_Block("text", "No unambiguous directory and namespace pair found. "
                             "Confirm component locations before naming files."))
    rows = {i.requirement_id: i for i in matrix.items}
    methods = {c.role: c.symbol.rsplit("\\", 1)[-1] for c in design.proposals}
    for n, section in enumerate(design.sections, 1):
        blocks.append(_Block("heading", f"{n}. {section.title}"))
        if section.after:
            blocks.append(_Block("caption", "Prerequisites · " + " / ".join(section.after)))
        if not section.title.startswith("Investigate"):
            roles = (("controller", "request", "service") if n == 1 else ("service", "client"))
            if section.title == "Design durable submission storage":
                roles = ("migration", "model", "service")
            chain = " → ".join(methods[k] for k in roles if k in methods)
            if chain:
                blocks.append(_Block("text", "Proposed responsibility · " + chain))
        blocks.extend(_Block("bullet", value) for value in section.actions)
        blocks.append(_Block("sub", "Acceptance checks"))
        if "test" in methods:
            blocks.append(_Block("caption", "Proposed test entry point · " + methods["test"]))
        blocks.extend(_Block("bullet", check) for check in section.checks)
        blocks.extend(_Block("caption", f"{rid} · {rows[rid].service_spec_fact.fact_key} "
                             f"· {_LABELS[rows[rid].status]} · "
                             f"{outcomes.get(rid, 'investigation')}")
                      for rid in section.requirements)
    if design.version in ("evidence-design-v9", "evidence-design-v10"):
        if design.version == "evidence-design-v10":
            from app.services.planning.review_facts import review_lines

            presented = {block.text for block in proposal_blocks}

            blocks.append(_Block("heading", "Evidence and dispatch decisions"))
            blocks.extend(_Block("text", line) for line in
                          review_lines(matrix, design, graph, version)
                          if line not in presented and not line.startswith("Static job path · "))
        elif graph.candidates:
            blocks.append(_Block("heading", "Unconfirmed mapping register"))
            for c in graph.candidates:
                blocks.append(_Block("bullet", _text(
                    f"{c.operation} · {c.source} → {c.target} · {c.status}. "
                    f"Contract type {c.contract_type}, {c.requiredness}, nullable {c.nullable}, "
                    f"condition {c.condition}. {c.source_type}. {c.transformation}"
                )))
        blocks.append(_Block("heading", "Shared decision index"))
        blocks.extend(_Block("text", row.line()) for row in graph.decisions)
    blocks.append(_Block("heading", "Decisions before implementation"))
    blocks.extend(_Block("bullet", q) for q in design.questions)
    blocks.append(_Block("caption", _provenance(matrix)))
    blocks.append(_Block("caption", f"{design.version} · {design.digest()}"))
    if markdown:
        return _render_markdown(f"{title} · Gap Analysis v{version}", context, blocks)
    return _render_word(_document(title, context, version, matrix.generated_at,
                                  "Review only · execution unavailable"), blocks)


def reviewed_design_report(
    context: ReportContext, revision: dict[str, Any], history: list[dict[str, Any]], markdown: bool,
) -> bytes:
    """Only saved review data, without recomputing or approving any investigation."""
    plan = revision["plan"]
    version = plan["version"]
    title = f"Implementation Plan v{version} · Developer review only"
    blocks = [
        _Block("text", "Unapproved. No executable changes. Developer answers are unverified "
               "statements. Separate evidence, approval and authorization required."),
        _Block("text", plan["objective"]),
        _Block("text", "Proposed order · " + (" → ".join(plan["order"]) or "Blocked")),
        _Block("text", "Open questions · " + (", ".join(plan["open"]) or "None recorded")),
    ]
    for c in revision["components"]:
        blocks.extend([
            _Block("heading", c["decision"].capitalize() + " · " + c["path"]),
            _Block("text", c["symbol"] + " · " + c["responsibility"]),
            _Block("text", "Original proposal · " + c["original_path"] + " · "
                   + c["original_responsibility"]),
            _Block("text", c["basis"]),
            _Block("text", "Comment · " + (c["comment"] or "None")),
            _Block("text", "Dependencies · " + (", ".join(c["dependencies"]) or "None")),
        ])
        if c["blocked_by"]:
            blocks.append(_Block("text", "Blocked by · " + ", ".join(c["blocked_by"])))
        if c["decision"] == "confirmed":
            blocks.extend(_Block("bullet", check) for check in c["checks"])
    for q in revision["questions"]:
        blocks.extend([
            _Block("heading", q["key"] + " · " + q["decision"]),
            _Block("text", q["original"]), _Block("text", q["why"]),
            *(_Block("bullet", fact) for fact in q["evidence"]),
            _Block("text", "Developer answer · " + (q["answer"] or "Unresolved")),
            _Block("text", "Supporting notes · " + (q["comment"] or "None")),
        ])
    for section in plan["sequence"]:
        blocks.append(_Block("heading", section["title"]))
        if section["after"]:
            blocks.append(_Block("text", "After · " + ", ".join(section["after"])))
        blocks.extend(_Block("bullet", action) for action in section["actions"])
        blocks.append(_Block("text", "Acceptance tests"))
        blocks.extend(_Block("bullet", check) for check in section["checks"])
    blocks.append(_Block("heading", "Requirement mapping"))
    for row in plan["trace"]:
        blocks.append(_Block("bullet", f"{row['id']} · {row['description']} · "
                             f"{row['classification']} · {row['disposition']} · "
                             + (", ".join(row["components"]) or "Unassigned")))
    blocks.append(_Block("heading", "Review history and source binding"))
    for item in history[:revision["revision"]]:
        blocks.append(_Block("text", f"Revision {item['revision']} · {item['action']} · "
                             f"{item['created']} · Developer {item['developer']}"))
    for field in ("case", "job", "snapshot", "bundle", "design_digest", "sha256"):
        blocks.append(_Block("caption", field + " · " + revision[field]))
    if markdown:
        return _render_markdown(title, context, blocks)
    return _render_word(_document(title, context, version, datetime.fromisoformat(
        revision["created"]), "Unapproved · Execution unavailable"), blocks)


def _review_order(matrix: GapMatrix) -> list[tuple[str, list[GapItem]]]:
    """Suggested developer work order. No step IDs, edit scopes or approval."""
    phases: dict[str,list[GapItem]]={
        "Resolve environment and dispatch conditions": [],
        "Verify request construction": [],
        "Validate results before side effects": [],
    }
    labels=list(phases)
    for row in matrix.items:
        if not row.actionable:
            continue
        if row.category in {"configuration","authentication","endpoint"}:
            phases[labels[0]].append(row)
        elif row.category in {"response_handling","error_handling"}:
            phases[labels[2]].append(row)
        else:
            phases[labels[1]].append(row)
    return [(key,items) for key,items in phases.items() if items]


def investigation_report(
    context: ReportContext, matrix: GapMatrix, draft: IntegrationPlanDraft,
) -> bytes:
    """Offline developer handoff only. Never turn an investigation stop into a saved plan."""
    from app.services.planning.report_quality import check_draft

    review = draft.plan_review
    if (not review or not review.dispositions or draft.api_integration_steps
            or draft.proposed_file_changes or review.approved_deferrals
            or any(row.kind != "investigation" for row in review.dispositions)):
        raise ValueError("Expected a review-only draft without proposed edits.")
    check_draft(matrix, draft)
    rows = {row.requirement_id: row for row in review.dispositions}
    doc = _document("Implementation Plan", context, matrix.service_spec_version,
                    matrix.generated_at, "Offline review only / blocked")
    doc.add_paragraph(
        f"{len(rows)} investigations and zero executable steps. "
        "This document cannot authorize changes. Review each branch before proposing edits."
    )
    if matrix.rules_version in {"gap-rules-1.25", "gap-rules-1.26"}:
        doc.add_heading("Developer work order", 1)
        doc.add_paragraph(
            "Reproduce each finding with a local fake. Keep existing behavior that passes. "
            "Propose a focused change only for a failing check. These are review tasks."
        )
        for position,(phase,group) in enumerate(_review_order(matrix),1):
            doc.add_heading(f"{position}. {phase}",2)
            for row in group:
                where=""
                if row.code_evidence:
                    anchor=row.code_evidence[0]
                    where=f" · {anchor.file_path}:{anchor.line_start} {anchor.symbol_name or ''}"
                doc.add_paragraph(_text(row.requirement_id+where),"Caption")
                doc.add_paragraph(_text(row.recommended_next_action),"List Bullet")
    if matrix.rules_version in {"gap-rules-1.20", "gap-rules-1.21", "gap-rules-1.22",
        "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"}:
        for status, title in [
            ("already_implemented", "Preserve existing implementation"),
            ("optional_unselected", "Optional inputs outside the current request"),
        ]:
            keep = [i for i in matrix.items if i.status == status]
            if not keep:
                continue
            doc.add_heading(f"{title} ({len(keep)})", 1)
            for i in keep:
                doc.add_heading(_text(i.requirement_description), 2)
                doc.add_paragraph(_text(i.requirement_id), "Caption")
                doc.add_paragraph(_text(i.explanation))
                doc.add_paragraph(_text(i.recommended_next_action), "List Bullet")
                for note in i.uncertainty_notes:
                    legacy = matrix.rules_version not in {"gap-rules-1.21", "gap-rules-1.22",
                        "gap-rules-1.23", "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"}
                    if note.startswith("Declared servers") == legacy:
                        doc.add_paragraph(_text(note))
                refs = [_doc_source(e) for e in i.doc_evidence]
                refs.extend(f"{e.file_path}:{e.line_start}" for e in i.code_evidence)
                doc.add_paragraph(_text(" / ".join(dict.fromkeys(refs))), "Caption")
        doc.add_heading("Open checks before any changes", 1)
    if matrix.rules_version in {"gap-rules-1.22", "gap-rules-1.23", "gap-rules-1.24",
        "gap-rules-1.25", "gap-rules-1.26"}:
        doc.add_paragraph(_text(_findings(context, matrix)))
    groups = group_operations(matrix)
    included = {row.requirement_id for group in groups.values() for row in group}
    global_items = [i for i in matrix.items if i.requirement_id not in included]
    for section, items in [("Shared configuration", global_items), *groups.items()]:
        active = [i for i in items if i.requirement_id in rows]
        if not active:
            continue
        heading = doc.add_heading(_text(section), 1)
        heading.paragraph_format.page_break_before = section in groups
        if matrix.rules_version not in {"gap-rules-1.21", "gap-rules-1.22", "gap-rules-1.23",
            "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"}:
            for note in dict.fromkeys(n for i in active for n in i.uncertainty_notes):
                doc.add_paragraph(_text(note), "List Bullet")
        for item in active:
            doc.add_heading(_text(item.service_spec_fact.summary), 2)
            doc.add_paragraph(
                _text(f"{item.requirement_id} / {_LABELS[item.status]} / investigation"), "Caption"
            )
            doc.add_paragraph(_text(item.explanation))
            if matrix.rules_version in {"gap-rules-1.21", "gap-rules-1.22", "gap-rules-1.23",
                "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"}:
                for note in item.uncertainty_notes:
                    if not note.startswith("Declared servers") and note != item.explanation:
                        doc.add_paragraph(_text(note), "List Bullet")
            reason=rows[item.requirement_id].reason or ""
            if matrix.rules_version not in {"gap-rules-1.25", "gap-rules-1.26"} or (
                reason != item.recommended_next_action
            ):
                doc.add_paragraph(_text(reason), "List Bullet")
            for ev in item.code_evidence:
                doc.add_paragraph(_text(
                    f"{ev.file_path}:{ev.line_start}-{ev.line_end}  {ev.symbol_name or ''}"
                ), "Caption")
    if matrix.rules_version in {"gap-rules-1.21", "gap-rules-1.22", "gap-rules-1.23",
        "gap-rules-1.24", "gap-rules-1.25", "gap-rules-1.26"}:
        for title, notes in _limits(matrix):
            doc.add_heading(title, 1)
            for note in notes:
                doc.add_paragraph(_text(note), "List Bullet")
    return _bytes(doc)
