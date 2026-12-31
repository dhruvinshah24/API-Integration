"""Score frozen replay observations against the Phase 6.1 reference labels."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

from app.schemas.ai import IntegrationPlanDraft, PlanStepDraft
from app.services.execution_patch import approved_file_requirements, safe_php_path
from app.services.planning.provenance_validator import is_safe_relative_repo_path
from evaluation.run import ROOT, read_record, replay, repo_inputs

COVERED = "already_implemented"
UNCERTAIN = {"requires_investigation", "undetermined"}
CLASSES = (
    COVERED,
    "partially_implemented",
    "missing",
    "conflicting_implementation",
    "requires_investigation",
    "undetermined",
)


def rate(numerator: int, denominator: int) -> dict[str, int | float | None]:
    return {
        "numerator": numerator,
        "denominator": denominator,
        "fraction": numerator / denominator if denominator else None,
    }


def key(fact: dict[str, Any]) -> tuple[str, str]:
    return fact["spec_section"], fact["fact_key"]


def gap_score(labels: list[dict[str, Any]], items: list[dict[str, Any]]) -> dict[str, Any]:
    expected = {key(row): row for row in labels}
    observed = {key(row["service_spec_fact"]): row for row in items}
    if len(expected) != len(labels) or len(observed) != len(items):
        raise ValueError("Duplicate requirement keys cannot be scored.")
    comparable = {k: v for k, v in expected.items() if v["expected_gap_status"] is not None}
    pairs = []
    for k, row in comparable.items():
        got = observed.get(k)
        pairs.append(
            {
                "requirement": k,
                "expected": row["expected_gap_status"],
                "observed": got["status"] if got else None,
                "rule": got["matching_rule_id"] if got else None,
                "critical": row["critical_false_covered"],
            }
        )
    false_covered = [p for p in pairs if p["observed"] == COVERED and p["expected"] != COVERED]
    anchors = []
    for k, row in comparable.items():
        # For positive claims, a matching path and symbol are minimum support.
        # Decoys on negative rows do not count as positive evidence.
        if row["expected_gap_status"] not in {COVERED, "partially_implemented"}:
            continue
        expected_anchors = row["code_evidence"]
        if not expected_anchors:
            continue
        observed_anchors = observed.get(k, {}).get("code_evidence", [])

        def match(a: dict[str, Any], b: dict[str, Any]) -> bool:
            actual_symbol = b.get("symbol_name") or ""
            symbol = a["symbol"] or ""
            return a["path"] == b["file_path"] and (
                actual_symbol == symbol or actual_symbol.endswith("\\" + symbol)
            )

        hits = sum(any(match(a, b) for b in observed_anchors) for a in expected_anchors)
        anchors.append(
            {
                "requirement": k,
                "matched": hits,
                "expected": len(expected_anchors),
                "observed_anchors": observed_anchors,
            }
        )
    return {
        "comparisons": pairs,
        "requirement_coverage": rate(len(expected.keys() & observed.keys()), len(expected)),
        "adjudication_exclusions": len(expected) - len(comparable),
        "unexpected_requirements": sorted(observed.keys() - expected.keys()),
        "false_covered": false_covered,
        "indeterminate": rate(sum(i["status"] in UNCERTAIN for i in items), len(items)),
        "minimum_code_anchor_checks": anchors,
    }


def per_class(pairs: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        cls: {
            "precision": rate(
                sum(p["expected"] == p["observed"] == cls for p in pairs),
                sum(p["observed"] == cls for p in pairs),
            ),
            "recall": rate(
                sum(p["expected"] == p["observed"] == cls for p in pairs),
                sum(p["expected"] == cls for p in pairs),
            ),
        }
        for cls in CLASSES
    }


def eligible_files(
    step: PlanStepDraft, draft: IntegrationPlanDraft, source_paths: set[str]
) -> set[str]:
    scoped = approved_file_requirements(step, draft.proposed_file_changes)
    occupied = {path.casefold() for path in source_paths}
    return {
        path for path in step.affected_files if safe_php_path(path) and path in source_paths
    } | {
        path
        for path, action in scoped
        if safe_php_path(path)
        and (
            (action == "modify" and path in source_paths)
            or (
                action == "create"
                and not any(
                    other == path.casefold()
                    or other.startswith(path.casefold() + "/")
                    or path.casefold().startswith(other + "/")
                    for other in occupied
                )
            )
        )
    }


def declared_ancestors(step: PlanStepDraft, steps: dict[str, PlanStepDraft]) -> set[str]:
    found: set[str] = set()
    queue = list(step.depends_on)
    while queue:
        dependency = queue.pop()
        if dependency not in found and dependency in steps and dependency != step.step_id:
            found.add(dependency)
            queue.extend(steps[dependency].depends_on)
    return found


def plan_score(
    labels: list[dict[str, Any]], items: list[dict[str, Any]], draft: IntegrationPlanDraft, source_paths: set[str]
) -> dict[str, Any]:
    expected = {key(row): row for row in labels}
    by_id = {row["requirement_id"]: key(row["service_spec_fact"]) for row in items}
    requirements = {k: rid for rid, k in by_id.items()}
    steps = {step.step_id: step for step in draft.api_integration_steps}
    questions = {q.related_requirement_id for q in draft.open_questions}
    eligible = {sid: eligible_files(step, draft, source_paths) for sid, step in steps.items()}
    targets = {
        k: [step for step in steps.values() if requirements.get(k) in step.target_requirement_ids]
        for k in expected
    }
    rows = []
    dependencies = []
    for k, row in expected.items():
        if row["expected_gap_status"] is None or row["plan"]["disposition"] == "none":
            continue
        spec = row["plan"]
        target = targets[k]
        rid = requirements.get(k)
        scoped = set().union(*(eligible[step.step_id] for step in target))
        allowed = {anchor["path"] for anchor in spec["allowed_scope"]}
        # The draft schema has no typed investigation step. Recognize explicit
        # questions and the mock's three unambiguous inspection titles.
        disposition = (
            bool(target)
            if spec["disposition"] == "implement"
            else (
                (rid is not None and rid in questions)
                or any(
                    step.title.startswith(
                        (
                            "Confirm runtime config value",
                            "Inspect flagged PHP files",
                            "Verify runtime path resolution",
                        )
                    )
                    for step in target
                )
            )
        )
        criteria = [criterion for step in target for criterion in step.acceptance_criteria]
        rows.append(
            {
                "requirement": k,
                "disposition": spec["disposition"],
                "explicit_disposition": disposition,
                "step_ids": [step.step_id for step in target],
                "eligible_php_files": sorted(scoped),
                "expected_paths": sorted(allowed),
                "path_scope_match": bool(scoped & allowed) if allowed else None,
                "required_validation": spec["validation"],
                "acceptance_criteria": criteria,
                "specific_validation_candidate": any(
                    criterion.strip()
                    and not criterion.startswith("Verify the documented requirement:")
                    for criterion in criteria
                ),
            }
        )
        for prerequisite in spec["dependencies"]:
            earlier = [
                step
                for match, linked in targets.items()
                if match[1] == prerequisite
                for step in linked
            ]
            dependencies.append(
                {
                    "requirement": k,
                    "prerequisite": prerequisite,
                    "satisfied": bool(target)
                    and all(
                        any(
                            dep.step_order < step.step_order
                            and dep.step_id in declared_ancestors(step, steps)
                            for dep in earlier
                        )
                        for step in target
                    ),
                }
            )

    implementation_ids = {
        target
        for step in steps.values()
        for target in step.target_requirement_ids
        if by_id.get(target) in expected
        and expected[by_id[target]]["plan"]["disposition"] == "implement"
        and expected[by_id[target]]["expected_gap_status"] is not None
    }
    unassessed_step_ids = [
        step.step_id
        for step in steps.values()
        if not set(step.target_requirement_ids) & implementation_ids
    ]
    step_rows = []
    for sid, step in steps.items():
        linked = [
            expected[by_id[rid]] for rid in step.target_requirement_ids if rid in implementation_ids
        ]
        if not linked:
            continue
        allowed = {a["path"] for row in linked for a in row["plan"]["allowed_scope"]}
        step_rows.append(
            {
                "step_id": sid,
                "eligible_php_files": sorted(eligible[sid]),
                "scope_outside_reference": sorted(eligible[sid] - allowed) if allowed else None,
            }
        )

    creates = {p.file_path for p in draft.proposed_file_changes if p.action == "create"}
    file_refs = (
        {p.file_path for p in draft.existing_files_to_reference}
        | {p.file_path for p in draft.proposed_file_changes}
        | {p for s in steps.values() for p in s.affected_files}
        | {p for a in draft.architecture_changes for p in a.code_files}
    )
    invalid_files = {
        p for p in file_refs if not is_safe_relative_repo_path(p) or p not in source_paths | creates
    }
    invalid_files.update(
        p.file_path for p in draft.existing_files_to_reference if p.file_path not in source_paths
    )
    invalid_files.update(
        p.file_path
        for p in draft.proposed_file_changes
        if p.action == "modify" and p.file_path not in source_paths
    )
    unnecessary = [
        step.step_id
        for step in steps.values()
        if all(
            by_id.get(rid) in expected
            and expected[by_id[rid]]["expected_gap_status"] == COVERED
            and expected[by_id[rid]]["plan"]["disposition"] == "none"
            for rid in step.target_requirement_ids
        )
    ]
    return {
        "requirements": rows,
        "implementation_steps": step_rows,
        "other_steps": unassessed_step_ids,
        "dependencies": dependencies,
        "all_draft_steps_with_resolvable_scope": rate(
            sum(bool(files) for files in eligible.values()), len(steps)
        ),
        "unsupported_file_references": sorted(invalid_files),
        "steps_for_covered_requirements_only": unnecessary,
        "structured_symbol_scope": "unmeasured: draft schema has no explicit symbol scope",
        "semantic_validation_criteria": "unmeasured: requires behavior-specific review",
    }


def execution_receipts(receipts: list[dict[str, Any]]) -> dict[str, Any]:
    checks = [check for receipt in receipts for check in receipt["checks"]]
    tests = [check for check in checks if check["kind"] == "tests"]
    return {
        "receipts": len(receipts),
        "observed_patch_commits": len({r["step_commit"] for r in receipts if r.get("step_commit")}),
        "validation": dict(Counter(receipt["status"] for receipt in receipts)),
        "scope_check_failures": sum(
            c["kind"] == "scope" and c["status"] == "failed" for c in checks
        ),
        "test_checks_ran": sum(c["status"] in {"passed", "failed"} for c in tests),
        "test_checks_unavailable": sum(c.get("code") == "no_offline_tests" for c in tests),
        "patch_application_attempts": None,
        "requirements_resolved": None,
        "regressions": None,
        "human_corrections": None,
        "acceptance": None,
    }


def build_report(root: Path = ROOT) -> dict[str, Any]:
    from evaluation.counterexamples import run_counterexamples

    report, _ = replay("v1", "mock", root=root)
    manifest = json.loads((root / "backend/evaluation/v1/manifest.json").read_bytes())
    entries = {entry["case"]: entry for entry in manifest["cases"]}
    labels = {}
    sources = {}
    results = []
    for obs in report["cases"]:
        name = obs["case"]
        entry = entries[name]
        labels[name] = json.loads(read_record(root, entry["gold"]))["requirements"]
        sources[name] = set(repo_inputs(root, entry["repository"])[0])
        items = obs["gap_matrix"]["items"]
        plan = obs["plan"]
        history = obs["historical_observations"]
        receipts = history.get("northstar_blocked.execution-observation.json", {}).get("receipts")
        if receipts is None:
            receipts = history.get("northstar_completed.validation-summary.json", {}).get("steps")
        results.append(
            {
                "case": name,
                "gap": gap_score(labels[name], items),
                "mock_plan": plan_score(
                    labels[name],
                    items,
                    IntegrationPlanDraft.model_validate(plan["draft"]),
                    sources[name],
                )
                if plan["status"] == "validated"
                else {"status": plan["status"]},
                "historical_execution": execution_receipts(receipts)
                if receipts is not None
                else None,
            }
        )

    pairs = [p for case in results for p in case["gap"]["comparisons"]]
    plans = [case["mock_plan"] for case in results if "requirements" in case["mock_plan"]]
    rows = [row for plan in plans for row in plan["requirements"]]
    implementation = [step for plan in plans for step in plan["implementation_steps"]]
    dependencies = [dep for plan in plans for dep in plan["dependencies"]]
    scope = [r for r in rows if r["path_scope_match"] is not None]
    anchor = [a for case in results for a in case["gap"]["minimum_code_anchor_checks"]]
    return {
        "dataset_manifest_sha256": report["dataset_manifest_sha256"],
        "versions": report["versions"],
        "label_basis": "provisional: non-null frozen labels from approved Step 1 dataset",
        "real_provider": "not_run",
        "mock_provider": {
            k: report["cases"][0]["plan"][k] for k in ("provider", "model", "prompt_version")
        },
        "case_results": results,
        "gap_totals": {
            "per_class": per_class(pairs),
            "false_covered": sum(len(c["gap"]["false_covered"]) for c in results),
            "critical_false_covered": sum(
                p["critical"] for c in results for p in c["gap"]["false_covered"]
            ),
            "requirement_coverage": rate(
                sum(c["gap"]["requirement_coverage"]["numerator"] for c in results),
                sum(c["gap"]["requirement_coverage"]["denominator"] for c in results),
            ),
            "indeterminate": rate(
                sum(c["gap"]["indeterminate"]["numerator"] for c in results),
                sum(c["gap"]["indeterminate"]["denominator"] for c in results),
            ),
            "minimum_code_anchor_recall": rate(
                sum(a["matched"] for a in anchor), sum(a["expected"] for a in anchor)
            ),
            "contradiction_detection": per_class(pairs)["conflicting_implementation"]["recall"],
            "adjudication_exclusions": sum(c["gap"]["adjudication_exclusions"] for c in results),
        },
        "plan_totals": {
            "actionable_disposition": rate(sum(r["explicit_disposition"] for r in rows), len(rows)),
            "resolvable_php_file_scope": rate(
                sum(bool(s["eligible_php_files"]) for s in implementation), len(implementation)
            ),
            "reference_path_match": rate(sum(r["path_scope_match"] for r in scope), len(scope)),
            "required_dependencies": rate(
                sum(d["satisfied"] for d in dependencies), len(dependencies)
            ),
            "unsupported_file_references": sum(
                len(p["unsupported_file_references"]) for p in plans
            ),
            "steps_for_covered_requirements_only": sum(
                len(p["steps_for_covered_requirements_only"]) for p in plans
            ),
            "non_boilerplate_validation_candidates": rate(
                sum(r["specific_validation_candidate"] for r in rows), len(rows)
            ),
        },
        "counterexamples": run_counterexamples(report, manifest, labels, sources, root=root),
    }


def markdown(report: dict[str, Any]) -> str:
    def display(value: Any) -> str:
        if isinstance(value, dict):
            return f"{value['numerator']}/{value['denominator']}" if value["denominator"] else "N/A"
        return str(value)

    lines = ["# Phase 6.1 provisional scorecard", "", report["label_basis"], ""]
    for title, section in (("GapMatrix", "gap_totals"), ("Mock plans", "plan_totals")):
        lines += [f"## {title}", "", "| Metric | Result |", "| --- | --- |"]
        for name, value in report[section].items():
            if name == "per_class":
                continue
            lines.append(f"| {name.replace('_', ' ')} | {display(value)} |")
        lines.append("")
    lines += ["## Per-class results", "", "| Class | Precision | Recall |", "| --- | --- | --- |"]
    for name, scores in report["gap_totals"]["per_class"].items():
        lines.append(f"| {name} | {display(scores['precision'])} | {display(scores['recall'])} |")
    lines += ["", "## False-covered findings", ""]
    for result in report["case_results"]:
        for failure in result["gap"]["false_covered"]:
            lines.append(
                f"- {result['case']} — {failure['requirement'][1]} "
                f"(expected {failure['expected']}, rule {failure['rule']})."
            )
    lines += [
        "",
        "## Archived execution",
        "",
        "| Case | Receipt-bearing commits | Passing receipts | Test checks run |",
        "| --- | ---: | ---: | ---: |",
    ]
    for result in report["case_results"]:
        history = result["historical_execution"]
        if history is not None:
            lines.append(
                f"| {result['case']} | {history['observed_patch_commits']} | "
                f"{history['validation'].get('passed', 0)} | {history['test_checks_ran']} |"
            )
    lines += ["", "## Known failure cases", "", "| Case | Kind | Result |", "| --- | --- | --- |"]
    for check in report["counterexamples"]:
        lines.append(f"| {check['id']} | {check['kind']} | {check['result']} |")
    lines += [
        "",
        "Original Northstar 9/13 remains unverified. Receipt observations are historical.",
        "PHP extraction and independent behavior verification remain unmeasured.",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New report directory")
    args = parser.parse_args()
    report = build_report()
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "score.json").write_bytes(
        (json.dumps(report, indent=2, sort_keys=True) + "\n").encode()
    )
    (args.output / "score.md").write_bytes(markdown(report).encode())


if __name__ == "__main__":
    main()
