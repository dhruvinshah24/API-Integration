"""Validate the delivered artifacts, including the contents of the package."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from html import unescape
from typing import TYPE_CHECKING

from docx import Document

from app.schemas.planning import GapMatrix
from app.services.planning.analysis_graph import checked_graph
from app.services.planning.laravel_design import LaravelDesign
from app.services.planning.report_quality import require

if TYPE_CHECKING:
    from app.services.planning.reports import ReportContext


def _plain(text: str) -> str:
    return " ".join(text.split())


def audit_artifacts(
    matrix: GapMatrix, design: LaravelDesign, outputs: dict[str, bytes], run: str, version: int = 1
) -> None:
    from app.services.planning.design_package import FILES, _cell, trace

    graph = checked_graph(matrix, design)
    require(set(outputs) == set(FILES) - {"package.zip"}, "Incomplete report bundle.")
    rows = trace(matrix, design)
    expected = [["job", *rows[0]], *[[run, *map(_cell, row.values())] for row in rows]]
    actual = list(csv.reader(io.StringIO(outputs["trace.csv"].decode("utf-8-sig"))))
    require(actual == expected, "CSV differs from canonical decisions.")
    from app.services.planning.review_facts import review_lines

    shared = review_lines(matrix, design, graph, version)
    index = {r.id for r in graph.decisions}
    for kind, data in outputs.items():
        if kind == "trace.csv":
            continue
        if kind.endswith("docx"):
            doc = Document(io.BytesIO(data))
            text = "\n".join(p.text for p in doc.paragraphs)
        elif kind.endswith("html"):
            text = unescape(re.sub(r"<[^>]+>", "\n", data.decode()))
        else:
            text = re.sub(r"\\([\\\x60*_\[\]<>|#!~])", r"\1", data.decode())
        from collections import Counter

        counts = Counter(_plain(line) for line in text.splitlines())
        lines = set(counts)
        if shared:
            require(
                all(counts[_plain(x)] for x in shared), f"{kind} lost a review gate or identity."
            )
            require(
                all(counts[_plain(d.line())] == 1 for d in graph.decisions),
                f"{kind} duplicate or missing decision.",
            )
            if matrix.engine_version == "gap-engine-1.3":
                from app.services.planning.design_scope import work_lines

                work = Counter(
                    _plain(line)
                    for task in work_lines(matrix, design) for line in task.splitlines()
                )
                require(
                    all(counts[line] == n for line, n in work.items()),
                    f"{kind} duplicated or omitted a work instruction.",
                )
            for line in lines:
                if "Proposed mapping ·" in line or any(
                    f"→ {c.target} ·" in line for c in graph.candidates
                ):
                    require(
                        "unresolved · proposed only · dispatch blocked" in line
                        and not re.search(r"approved for dispatch|dispatch.ready", line, re.I),
                        "Mapping cannot be presented as approved.",
                    )
        if kind != "report.md" and kind != "report.docx":
            require(f"{len(index)} requirements" in text, "Requirement total drift.")
        if (
            matrix.engine_version in {"gap-engine-1.2", "gap-engine-1.3"}
            and design.version == "evidence-design-v10"
        ):
            for label in ("proposed work", "optional"):
                n = sum(d.disposition == label for d in graph.decisions)
                require(f"{n} {label}" in text, "Advisory scope summary drift.")
        if kind.startswith("report."):
            count = sum(d.disposition == "investigation" for d in graph.decisions)
            require(
                f"{count} investigations · {len(design.proposals)} proposed components" in text,
                "Design summary drift.",
            )
        require(
            {_plain(r.line()) for r in graph.decisions} <= lines,
            f"{kind} lost a decision or changed its evidence.",
        )
        require(
            set(re.findall(r"\bREQ-[A-Z-]+-[A-F0-9]{10}\b", text)) == index,
            f"{kind} has a conflicting ID inventory.",
        )
        from app.services.planning.reports import _LABELS

        if kind == "gap.md":
            for row in rows:
                start = "## " + row["id"] + "\n"
                section = text.partition(start)[2].split("\n## ", 1)[0]
                for field in ("classification", "disposition", "operation", "documentation", "php"):
                    require(
                        _plain(field.title() + " · " + row[field]) in _plain(section),
                        "Gap row differs from canonical evidence.",
                    )
        elif kind == "gap.docx":
            current = ""
            observed = {}
            for paragraph in doc.paragraphs:
                if paragraph.style and paragraph.style.name == "Heading 1":
                    current = paragraph.text
                if paragraph.style and paragraph.style.name == "Caption":
                    rid = paragraph.text.partition(" · ")[0]
                    if rid in index:
                        require(rid not in observed, "Repeated gap row.")
                        observed[rid] = current
            require(
                observed == {r.id: _LABELS[r.classification] for r in graph.decisions},
                "Word classification differs from gap.",
            )
        if kind.startswith("report."):
            for r, item in zip(graph.decisions, matrix.items, strict=True):
                if r.section:
                    caption = f"{r.id} · {item.service_spec_fact.fact_key} · "
                    caption += _LABELS[r.classification] + " · " + r.disposition
                    require(_plain(caption) in lines, "Incorrect plan disposition.")
            body = _plain(text)
            require(all(p.path in body for p in design.proposals), f"{kind} lost a component.")
            for candidate in graph.candidates:
                require(
                    _plain(f"{candidate.source} → {candidate.target} · unresolved") in body,
                    "Missing unresolved mapping.",
                )
            for s in design.sections:
                require(
                    all(_plain(a) in body for a in (*s.actions, *s.checks)),
                    f"{kind} lost instructions for {s.title}.",
                )


def bundle(
    context: ReportContext, matrix: GapMatrix, design: LaravelDesign, version: int, run: str
) -> dict[str, bytes]:
    from app.services.planning.design_package import FILES, _render

    outputs = {
        k: _render(k, context, matrix, design, version, run) for k in FILES if k != "package.zip"
    }
    audit_artifacts(matrix, design, outputs, run, version)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for k, data in outputs.items():
            archive.writestr(FILES[k][0], data)
    with zipfile.ZipFile(buf) as packaged:
        require(
            all(packaged.read(FILES[k][0]) == data for k, data in outputs.items()),
            "Packaged artifact mismatch.",
        )
    outputs["package.zip"] = buf.getvalue()
    return outputs
