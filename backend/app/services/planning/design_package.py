"""Read-only projections of a pinned design. No executable plan or user paths."""
from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import asdict, replace
from html import escape
from typing import Any

from app.schemas.planning import GapMatrix
from app.services.planning.analysis_graph import V9, VERSION, checked_graph
from app.services.planning.evidence_review import reviewed_matrix
from app.services.planning.laravel_design import LaravelDesign, SuggestedComponent
from app.services.planning.reports import (
    DOCX_MEDIA,
    ReportContext,
    design_report,
    gap_report,
)

FILES = {
    "report.md": ("Implementation-Plan.md", "text/markdown"),
    "report.docx": ("Implementation-Plan.docx", DOCX_MEDIA),
    "gap.md": ("Gap-Analysis-Report.md", "text/markdown"),
    "gap.docx": ("Gap-Analysis-Report.docx", DOCX_MEDIA),
    "technical.md": ("Technical-Report.md", "text/markdown"),
    "trace.csv": ("Requirement-Traceability.csv", "text/csv"),
    "report.html": ("START-HERE.html", "text/html"),
    "package.zip": ("Design-Reports.zip", "application/zip"),
}


def enrich_design(design: LaravelDesign) -> LaravelDesign:
    """Retain the v1 projection for historical digest checks."""
    review = {
        "client": "Check for an existing provider adapter and approved credential store",
        "request": "Check shared validators, ownership checks and input size limits",
        "service": "Verify the submission owner, retry policy and storage boundary",
        "controller": "Locate the protected route and check existing handlers first",
        "test": "Verify the test bootstrap and extend equivalent coverage where possible",
    }
    proposals = []
    for item in design.proposals:
        peer = next(e for e in design.evidence if e.startswith(item.role + " convention:"))
        refs = [
            rid for section in design.sections for rid in section.requirements
            if item.role in {"service", "test"}
            or (item.role == "request" and rid.startswith(("REQ-REQ-", "REQ-PARAM-")))
            or (item.role == "controller" and rid.startswith(("REQ-EP-", "REQ-EPAUTH-")))
            or (item.role == "client" and rid.startswith(("REQ-AUTH-", "REQ-CFG-", "REQ-EP-")))
        ]
        scope = ", ".join(refs) if 0 < len(refs) <= 6 else "see the operation crosswalk below"
        purpose = f"{item.purpose}. Static {peer} {review[item.role]}. Design scope · {scope}"
        proposals.append(replace(item, purpose=purpose))
    sections = []
    questions = list(design.questions)
    for section in design.sections:
        actions = list(section.actions)
        for line in section.actions:
            if "from the saved success shape" in line:
                actions.append(
                    "Use only the top-level response field shown in the login example. "
                    "Treat sample credentials as proposed server inputs. Confirm mandatory "
                    "fields and token invalidation rules before implementation."
                )
            if "mandatory if " in line and "conditional" in line:
                options = [x for x in section.actions if "one of " in x]
                questions.append(
                    f"Confirm where the discriminator for {line} comes from. "
                    "A separate enum does not establish the condition. " + " ".join(options)
                )
            if "either url or resource" in line and "application/pdf" in line:
                actions.append(
                    "The file contract lists url as an alternative to resource. This proposal "
                    "uses only inline PDF bytes. Do not fetch or publish a URL. "
                    "The wrapper reflects the example, not a separate requiredness guarantee."
                )
            if "Confirm the top-level id" in line and any(
                "client_case_id" in action for action in section.actions
            ):
                actions.append(
                    "The success example also contains client_case_id. Keep this separate "
                    "from the candidate top-level id until the provider confirms their roles."
                )
        sections.append(replace(section, actions=tuple(actions)))
    return replace(design, proposals=tuple(proposals), sections=tuple(sections),
                   questions=tuple(questions), version="laravel-design-v2")


def trace(matrix: GapMatrix, design: LaravelDesign) -> list[dict[str, str]]:
    if design.version in (VERSION, V9):
        graph = checked_graph(matrix, design)
        return [{
            "id": d.id, "description": i.requirement_description, "operation": d.operation,
            "classification": d.classification, "risk": i.risk_level,
            "documentation": d.documentation, "php": d.php,
            "action": i.recommended_next_action, "reason": i.explanation,
            "disposition": d.disposition, "section": d.section, "basis": d.basis,
            "components": ", ".join(d.components),
        } for d, i in zip(graph.decisions, reviewed_matrix(matrix).items, strict=True)]
    refs = {rid: s.title for s in design.sections for rid in s.requirements}
    return [{
        "id": i.requirement_id, "description": i.requirement_description,
        "operation": refs.get(i.requirement_id, i.service_spec_fact.fact_key),
        "classification": i.status, "risk": i.risk_level,
        "documentation": ", ".join(dict.fromkeys(
            f"{e.filename} · {e.schema_path or e.heading or i.service_spec_fact.fact_key}"
            for e in i.doc_evidence
        )) or "Check ServiceSpec",
        "php": ", ".join(f"{e.file_path}:{e.line_start}" for e in i.code_evidence)
        or "No matching evidence in this snapshot",
        "action": i.recommended_next_action, "reason": i.explanation,
        "disposition": "investigation" if i.requirement_id in refs else "preserve",
    } for i in reviewed_matrix(matrix).items]


def design_view(matrix: GapMatrix, design: LaravelDesign) -> dict[str, Any]:
    from app.services.planning.design_scope import implementation_outline

    return {**asdict(design), "implementation_outline": implementation_outline(matrix, design),
            "trace": trace(matrix, design), "reports": list(FILES),
            "digest": design.digest(), "rules": matrix.rules_version}


def _cell(value: str) -> str:
    value = " ".join(value.split())
    return "'" + value if value.startswith(("=", "-", "+", "@")) else value


def render(kind: str, context: ReportContext, matrix: GapMatrix, design: LaravelDesign,
           version: int, run: str) -> bytes:
    if design.version in (VERSION, V9):
        from app.services.planning.pair_quality import bundle
        return bundle(context, matrix, design, version, run)[kind]
    return _render(kind, context, matrix, design, version, run)


def _render(kind: str, context: ReportContext, matrix: GapMatrix, design: LaravelDesign,
            version: int, run: str) -> bytes:
    from app.services.planning.review_facts import review_lines
    shared = (review_lines(matrix, design, checked_graph(matrix, design), version)
              if design.version == VERSION else ())
    decisions = (tuple(d.line() for d in checked_graph(matrix, design).decisions)
                 if design.version in (VERSION, V9) else ())
    if design.evidence and design.version in (
        "evidence-design-v7", "evidence-design-v8", V9, VERSION
    ):
        marker = "Provider · "
        if any(line.startswith(marker) for line in design.evidence):
            identity = tuple(x for x in design.evidence if x.startswith(
                (marker, "Source collection only · ")))
            context = replace(context, api=identity[0].removeprefix(marker))
            if kind in {"gap.md", "technical.md", "gap.docx"}:
                target = f"Target project · {context.project} ({context.repository})"
                notes = (target, *identity) if kind != "gap.docx" else identity[1:]
                context = replace(context, review_notes=(*notes, *context.review_notes))
    if kind == "package.zip":
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            for key, (filename, _) in FILES.items():
                if key != kind:
                    archive.writestr(filename, render(key, context, matrix, design, version, run))
        return buf.getvalue()
    if kind in {"report.docx", "report.md"}:
        return design_report(context, matrix, design, version, markdown=kind == "report.md")
    rows = trace(matrix, design)
    if kind == "trace.csv":
        out = io.StringIO(newline="")
        writer = csv.writer(out)
        writer.writerow(["job", *rows[0]])
        for row in rows:
            writer.writerow([run, *map(_cell, row.values())])
        return out.getvalue().encode("utf-8-sig")
    count = sum(r["disposition"] == "investigation" for r in rows)
    checks = sum(len(s.checks) for s in design.sections)
    summary = (f"Gap v{version} · {len(rows)} requirements · {count} investigations · "
               f"{len(design.proposals)} proposals · {len(design.sections)} sections · "
               f"{checks} proposed checks · 0 executable changes")
    if matrix.engine_version in {"gap-engine-1.2", "gap-engine-1.3"}:
        summary += (f" · {sum(r['disposition'] == 'proposed work' for r in rows)} proposed work"
                    f" · {sum(r['disposition'] == 'optional' for r in rows)} optional")
    intro = ("Design only. Execution not approved. Static evidence is limited to the "
             "uploaded snapshot. Absence here does not prove absence in the full application.")
    if matrix.engine_version == "gap-engine-1.3":
        summary = summary.replace(" · 0 executable changes", "")
        intro = ("Review proposed files and contract questions with the developer. "
                 "Static findings apply only to this snapshot. No edits are authorized.")
    if kind == "gap.docx":
        return gap_report(
            context, version, "Current", matrix,
            decisions=(*shared, *decisions),
            design_note=f"{summary}\n{intro}\nJob {run}\nDesign {design.digest()}",
        )
    if kind == "report.html":
        body = design_report(context, matrix, design, version, markdown=True).decode()
        blocks = []
        for paragraph in body.split("\n\n"):
            tag = "h2" if paragraph.startswith("## ") else "p"
            clean = re.sub(r"\\([\\\x60*_\[\]<>|#!~])", r"\1", paragraph.lstrip("# "))
            blocks.append(f"<{tag}>{escape(clean)}</{tag}>")
        return (
            '<!doctype html><html lang="en"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
            'style-src \'unsafe-inline\'"><title>Design review</title>'
            '<style>body{background:#f4f7fa;color:#163244;margin:4% auto;max-width:900px;'
            'padding:1rem;font:17px/1.55 system-ui;overflow-wrap:anywhere}h2{margin-top:2em;'
            'border-top:2px solid #227769;padding-top:1em}b{color:#116451}</style>'
            f'<main><h1>{escape(context.project)}</h1><b>{summary}</b><p>{intro}</p>'
            f'<small>Job {escape(run)}</small>{"".join(blocks)}</main></html>'
        ).encode()
    if kind not in {"technical.md", "gap.md"}:
        raise ValueError("Unknown report")
    title = "Technical report" if kind == "technical.md" else "Gap Analysis"
    lines = [f"# {title}", summary, intro, *context.review_notes,
             f"Generation job {run}", f"Design {design.digest()}",
             f"Repository {design.snapshot}", f"Documentation {design.bundle}"]
    if kind == "technical.md":
        lines += ["## Static conventions", *design.evidence, "## Proposed boundaries",
                  *(line for p in design.proposals for line in (
                      (f"{p.path} · {p.symbol} · {p.purpose}", *p.review_lines())
                      if isinstance(p, SuggestedComponent) else (f"{p.path} · {p.purpose}",)
                  )),
                  "## Investigations before implementation", *design.questions,
                  "## Requirement index",
                  *(f"{r['id']} · {r['operation']} · {r['classification']} · "
                    f"{r['disposition']}" for r in rows)]
    else:
        for row in rows:
            lines.append("## " + row["id"])
            lines.extend(f"{k.title()} · {v}" for k, v in row.items() if k != "id")
    if decisions:
        lines.extend(("## Shared decision index", *shared, *decisions))
    # Treat user-supplied filenames, headings and source strings as literal text.
    return ("\n\n".join(line if line.startswith("#") else
                         re.sub(r"([\\\x60*_\[\]<>|#!~])", r"\\\1", " ".join(line.splitlines()))
                         for line in lines) + "\n").encode()
