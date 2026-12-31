"""Score saved outputs only. Labels never enter extraction, planning or critique."""

import json
import sys
from collections import Counter
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from docx import Document

from app.schemas.ai import IntegrationPlanDraft
from app.schemas.planning import GapMatrix
from app.services.planning import reports

ROOT = Path(__file__).parent


def export(folder, gap, plan):
    ctx = reports.ReportContext("Warehouse", "Procurement", "Depot", "warehouse")
    checks = {}

    def verify(name, data):
        if name.endswith(".md"):
            content = data.decode()
        else:
            doc = Document(BytesIO(data))
            content = "\n".join(
                [p.text for p in doc.paragraphs]
                + [c.text for t in doc.tables for r in t.rows for c in r.cells]
            )
        checks[name + " IDs"] = all(row.requirement_id in content for row in gap.items)
        checks[name + " operations"] = all(
            row.service_spec_fact.fact_key in content.replace("\\_", "_")
            for row in gap.items
            if row.service_spec_fact.spec_section == "endpoints"
        )
        if plan and name.startswith("plan"):
            checks[name + " steps"] = all(s.step_id in content for s in plan.api_integration_steps)
        with (folder / name).open("xb") as f:
            f.write(data)

    verify("gap.docx", reports.gap_report(ctx, 1, "Current", gap))
    if plan:
        reports.verify_publication(plan, gap, ctx)
        steps = [
            SimpleNamespace(
                **s.model_dump(),
                **{
                    key + "_json": getattr(s, key)
                    for key in (
                        "affected_files",
                        "target_requirement_ids",
                        "acceptance_criteria",
                        "depends_on",
                    )
                },
            )
            for s in plan.api_integration_steps
        ]
        preview = SimpleNamespace(
            plan_json=plan,
            steps=steps,
            status="ready_for_review",
            is_current=True,
            is_stale=False,
            primary_framework=gap.primary_framework,
            service_spec_version=gap.service_spec_version,
            gap_matrix_version=1,
            capability_map_version=gap.capability_map_version,
            snapshot_hash=gap.snapshot_hash,
            version=1,
            generated_at=gap.generated_at,
        )
        verify("plan.docx", reports.plan_report(ctx, preview, gap))
        verify("plan.md", reports.plan_markdown(ctx, preview, gap))
        checks["publication gate"] = True
    return checks


def score(folder):
    def load(name):
        return json.loads((folder / (name + ".json")).read_bytes())

    gold = json.loads((ROOT / "expected.json").read_bytes())
    expected = dict(gold["global_rows"])
    for op, case in gold["operations"].items():
        expected.update({(op + " " + suffix).strip(): v for suffix, v in case["expected"].items()})
    gap = GapMatrix.model_validate(load("matrix"))
    cap = load("cap")
    idx = cap["repository_index"]
    passed = (folder / "draft.json").exists()
    plan = IntegrationPlanDraft.model_validate(load("draft")) if passed else None
    review = load("draft" if passed else "blocked")["plan_review"]
    labels = {
        "already_implemented": "covered",
        "requires_investigation": "review",
        "partially_implemented": "partial",
    }
    rows = {i.service_spec_fact.fact_key: labels.get(i.status, i.status) for i in gap.items}
    if len(rows) != len(gap.items):
        raise ValueError("Ambiguous benchmark facts")
    ids = {i.requirement_id: i.service_spec_fact.fact_key for i in gap.items}
    counts = Counter(d["requirement_id"] for d in review["dispositions"])
    anchors = {
        (e.file_path, e.line_start, e.line_end, e.symbol_name)
        for i in gap.items
        for e in i.code_evidence
    }

    def anchored(path, start, end, symbol):
        p = ROOT / "warehouse" / path
        if (
            not p.is_file()
            or not start
            or not end
            or not 1 <= start <= end <= len(p.read_text().splitlines())
        ):
            return False
        # A route cites its handler at the registration site, outside the declaration.
        if any(
            edge["kind"] == "route"
            and edge["path"] == path
            and edge["line"] == start
            and edge["target"] == symbol
            for edge in idx["edges"]
        ):
            return any(s["name"] == symbol and s["kind"] == "method" for s in idx["symbols"])
        return not symbol or any(
            s["name"] == symbol and s["path"] == path and s["start"] <= start <= end <= s["end"]
            for s in idx["symbols"]
        )

    def short(name):
        return name.split("\\")[-1]

    observed = {
        (short(e["source"]), short(e["target"]))
        for e in idx["edges"]
        if e["kind"] == "typed_call" and not e["path"].startswith("tests/")
    }
    wanted = {tuple(e) for e in gold["edges"]}
    covered = {k for k, v in rows.items() if v == "covered"}
    missing = {k for k, v in expected.items() if v == "missing"}
    scopes = [
        (ids[s["requirement_id"]], short(s["symbol"]))
        for step in review["steps"]
        for s in step["scope"]
    ]
    tests = {
        ids[rid]: " ".join(g["testing"])
        for step in review["steps"]
        for rid, g in step["guidance"].items()
    }
    expected_dependencies = {tuple(pair) for pair in gold["dependencies"]}
    actual_dependencies = {
        (step.step_id, parent)
        for step in (plan.api_integration_steps if plan else [])
        for parent in step.depends_on
    }
    checks = export(folder, gap, plan)
    metrics = dict(
        accounting=[
            sum(
                counts[i.requirement_id] == int(i.status != "already_implemented")
                for i in gap.items
            ),
            len(gap.items),
        ],
        classification=[sum(v == expected.get(k) for k, v in rows.items()), len(rows)],
        common_labels=[sum(rows.get(k) == v for k, v in expected.items()), len(expected)],
        label_recall=[len(rows.keys() & expected.keys()), len(expected)],
        false_covered=[sum(expected.get(k) != "covered" for k in covered), len(covered)],
        missing_recall=[sum(rows.get(k) == "missing" for k in missing), len(missing)],
        source_anchors=[sum(anchored(*a) for a in anchors), len(anchors)],
        edges=[len(wanted & observed), len(observed)],
        edge_recall=[len(wanted & observed), len(wanted)],
        scope=[sum(gold["steps"].get(k) == v for k, v in scopes), len(scopes)],
        scope_recall=[sum((k, v) in scopes for k, v in gold["steps"].items()), len(gold["steps"])],
        existing_test=[
            sum(test in tests.get(k, "") for k, test in gold["tests"].items()),
            len(gold["tests"]),
        ],
        checks=[sum(checks.values()), len(checks)],
        step_dependencies=[
            len(expected_dependencies & actual_dependencies),
            len(expected_dependencies | actual_dependencies),
        ],
        human_acceptance=[0, 0],
    )
    return dict(
        matrix_rows={
            i.requirement_id: [i.service_spec_fact.fact_key, i.status, i.matching_rule_id]
            for i in gap.items
        },
        metrics=metrics,
        checks=checks,
        counts=gap.summary.model_dump(),
        review=plan.ai_review.model_dump() if plan else "blocked",
        unmatched=sorted(rows.keys() - expected.keys()),
        differences={k: [v, rows.get(k)] for k, v in expected.items() if rows.get(k) != v},
        unverified_anchors=[a for a in sorted(anchors, key=str) if not anchored(*a)],
        dispositions=review["dispositions"],
    )


if __name__ == "__main__":
    for directory in sys.argv[1:]:
        result = score(Path(directory))
        print(result["metrics"], result["checks"], result["unverified_anchors"][:4])
        with (Path(directory) / "score.json").open("x") as f:
            json.dump(result, f, indent=2)
