"""Generate V1.30 offline review documents from pinned platform outputs."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from app.schemas.ai import IntegrationPlanDraft
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapMatrix
from app.services.planning.framework_review import read_context, review
from app.services.repair.candidate import Bundle, canonical, digest
from app.services.repair.generate import require


def load(base: Path, source: Path) -> Bundle:
    return Bundle(
        ServiceSpec.model_validate_json((source / "ServiceSpec.json").read_bytes()),
        CapabilityMap.model_validate_json((source / "CapabilityMap.json").read_bytes()),
        GapMatrix.model_validate_json((base / "Gap.json").read_bytes()),
        IntegrationPlanDraft.model_validate_json((base / "Draft.json").read_bytes()),
        json.loads((source / "manifest.json").read_bytes()),
    )


def save(path: Path, value: object) -> None:
    with path.open("x", encoding="utf8") as f:
        json.dump(value, f, indent=2, ensure_ascii=False)


def clean(s: str) -> str:
    return " ".join(s.split()).replace("|", "&#124;").replace("<", "&lt;").replace(">", "&gt;")


def generate(base: Path, source: Path, dest: Path, pin: str) -> dict[str, Any]:
    b = load(base, source)
    data = read_context(source / "snapshot", b.manifest)
    result = review(b, data, pin)
    require(b.plan.plan_review is not None, "Review missing")
    if not b.plan.plan_review:
        raise ValueError("No review")
    parent = {d.requirement_id: d for d in b.plan.plan_review.dispositions}
    operations = list(dict.fromkeys(ep.method.upper() + " " + ep.path for ep in b.spec.endpoints))
    steps: list[dict[str, Any]] = []
    for existing in b.plan.api_integration_steps:
        scopes = [
            a
            for z in b.plan.plan_review.steps
            for a in z.scope
            if a.requirement_id in existing.target_requirement_ids
        ]
        steps.append(
            dict(
                step=existing.model_dump(mode="json"),
                kind="parent step",
                chain=[a.file_path + " · " + str(a.symbol) for a in scopes],
                tests=[],
                blockers=["Existing approval policy applies."],
            )
        )
    for t in result.tasks:
        require(
            all(t.plan.step_id != prev["step"]["step_id"] for prev in steps), "Overlapping step IDs"
        )
        steps.append(
            dict(
                step=t.plan.model_dump(mode="json"),
                kind=t.evidence.kind,
                operation=t.binding.operation,
                site=t.evidence.method.cite(t.evidence.node),
                evidence=t.evidence.detail,
                source=t.binding.source,
                certainty=t.binding.certainty,
                chain=list(t.chain),
                tests=list(t.tests),
                blockers=list(t.blockers),
            )
        )
    seen: set[str] = set()
    by_id = {}
    for step in steps:
        s = step["step"]
        require(set(s["depends_on"]) <= seen and s["step_id"] not in seen, "Dependency order")
        seen.add(s["step_id"])
        for rid in s["target_requirement_ids"]:
            require(rid in parent and rid not in by_id, "Unbound change")
            by_id[rid] = step
    rows = []
    advice_by_key = dict(result.guidance_by_key)
    for item in b.matrix.items:
        rid = item.requirement_id
        d = parent.get(rid)
        before = d.kind if d else "optional" if item.status == "optional_unselected" else "preserve"
        task = by_id.get(rid)
        advice = d.reason if d else item.explanation
        if before == "investigation":
            advice = advice_by_key.get(item.service_spec_fact.fact_key, advice)
        if task:
            advice = task.get("evidence", task["step"]["title"])
        rows.append(
            dict(
                id=rid,
                contract=item.service_spec_fact.fact_key,
                status=item.status,
                prior=before,
                review=task["step"]["step_id"] if task else before,
                advice=advice,
                source=task.get("site") if task else None,
                rule=item.matching_rule_id,
                documentation=[e.model_dump(mode="json") for e in item.doc_evidence],
            )
        )
    require(
        len(rows) == len({x["id"] for x in rows}) == b.matrix.summary.total_requirements,
        "Traceability mismatch",
    )
    doc = dict(
        version="offline-1.30",
        parent_rules=b.matrix.rules_version,
        binding=pin,
        source=b.cap.snapshot_hash,
        contract=b.spec.doc_bundle_hash,
        operations=operations,
        observations=result.observations,
        limits=result.limits,
        requirements=rows,
        steps=steps,
        approved=False,
        executable=False,
    )
    doc["digest"] = digest(canonical(doc))
    label = clean(base.name)
    meta = [
        f"**{label}** · {len(rows)} requirements · Review steps · {len(steps)}",
        "Offline engineering review. No approval, execution authority or provider verification.",
        "## Contract scope",
        *["- " + clean(op) for op in operations],
        "## Dispatch and data flow",
        *["- " + clean(x) for x in (*result.observations, *result.limits)],
    ]
    if not result.observations and not result.limits:
        meta.append(
            "No additional Laravel or Guzzle binding. Preserve the attached parent evidence."
        )
    table = [
        "## Requirement register",
        "The status column preserves the parent GapMatrix. "
        "Review steps replace generic investigation advice only in this report. "
        "Configuration and identity decisions stay open.",
        "| Requirement | Contract | Status | V1.30 review | Evidence or next action |",
        "|---|---|---|---|---|",
    ]
    table.extend(
        "| "
        + " | ".join(clean(str(x[k])) for k in ("id", "contract", "status", "review", "advice"))
        + " |"
        for x in rows
    )
    block = ["## Dependency order"]
    if not steps:
        block.append(
            "No safe implementation scope established. Keep the investigations below open."
        )
    for rec in steps:
        s = rec["step"]
        block.extend(
            [
                f"### {s['step_id']} · {s['title']}",
                ", ".join(s["target_requirement_ids"]),
                "Depends on " + (", ".join(s["depends_on"]) or "no earlier step") + ".",
                "Files to review · " + ", ".join(s["affected_files"]),
            ]
        )
        if "site" in rec:
            block.extend([rec["operation"] + " · " + rec["site"], rec["evidence"]])
        block.extend(
            [
                s["description"],
                "**Source chain**",
                *["- " + x for x in rec["chain"]],
                "**Acceptance tests**",
                *["- " + x for x in s["acceptance_criteria"]],
            ]
        )
        if rec["tests"]:
            block.extend(["**Related tests to inspect**", *["- " + x for x in rec["tests"]]])
        if rec["blockers"]:
            block.extend(["**Outstanding decisions**", *["- " + x for x in rec["blockers"]]])
    dest.mkdir(parents=True, exist_ok=False)
    save(dest / "review.json", doc)
    for key, detail in [("Implementation Plan", block), ("Gap Analysis", [])]:
        lines = ["# " + key + " · V1.30", *meta, *detail]
        text = (
            "\n\n".join(lines)
            + "\n\n"
            + "\n".join(table)
            + "\n\nReview digest · "
            + str(doc["digest"])
            + "\n"
        )
        (dest / (key.replace(" ", "-") + ".md")).write_text(text, encoding="utf8")
    return doc


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--pin", required=True)
    opts = parser.parse_args()
    print(generate(opts.base, opts.source or opts.base, opts.dest, opts.pin)["digest"])
