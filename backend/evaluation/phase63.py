"""Compare reviewed plans with the unchanged Phase 6.1 and 6.2 replay profiles."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.schemas.ai import IntegrationPlanDraft
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapMatrix
from app.services.planning.plan_compiler import compile_reviewed_plan
from app.services.planning.plan_review import build_plan_facts
from evaluation.run import ROOT, read_record, replay, repo_inputs
from evaluation.score import plan_score, rate


def comparison() -> dict:
    root = ROOT / "backend/evaluation/v1"
    manifest = json.loads((root / "manifest.json").read_bytes())
    baseline = json.loads((root / "baseline.json").read_bytes())["scorecard"]
    replayed, _ = replay("v1", "mock")
    cases = []
    for observation, entry in zip(replayed["cases"], manifest["cases"], strict=True):
        assert observation["case"] == entry["case"]
        paths = set(repo_inputs(ROOT, entry["repository"])[0])
        labels = json.loads(read_record(ROOT, entry["gold"]))["requirements"]
        draft = IntegrationPlanDraft.model_validate(observation["plan"]["draft"])
        matrix_json = observation["gap_matrix"]
        facts = build_plan_facts(
            ServiceSpec.model_validate(observation["documentation"]["spec"]),
            GapMatrix.model_validate(matrix_json),
            CapabilityMap.model_validate(observation["repository"]["capability_map"]),
            paths,
        )
        reviewed = compile_reviewed_plan(draft, facts)
        assert reviewed.plan_review is not None
        cases.append(
            {
                "case": observation["case"],
                "phase_6_2": plan_score(labels, matrix_json["items"], draft, paths),
                "phase_6_3_gold_comparison": plan_score(
                    labels, matrix_json["items"], reviewed, paths
                ),
                "phase_6_3_review": reviewed.plan_review.model_dump(mode="json"),
                "phase_6_3_actions": len(facts.actionable),
                "phase_6_3_plan": reviewed.model_dump(mode="json"),
            }
        )

    def comparable(profile: str) -> dict:
        scores = [case[profile] for case in cases]
        requirements = [row for score in scores for row in score["requirements"]]
        steps = [row for score in scores for row in score["implementation_steps"]]
        dependencies = [row for score in scores for row in score["dependencies"]]
        return {
            "actionable_disposition": rate(
                sum(row["explicit_disposition"] for row in requirements), len(requirements)
            ),
            "resolvable_php_file_scope": rate(
                sum(bool(row["eligible_php_files"]) for row in steps), len(steps)
            ),
            "required_dependencies": rate(
                sum(row["satisfied"] for row in dependencies), len(dependencies)
            ),
        }

    dispositions = [row for case in cases for row in case["phase_6_3_review"]["dispositions"]]
    reviews = [row for case in cases for row in case["phase_6_3_review"]["steps"]]
    compatible = comparable("phase_6_3_gold_comparison")
    gold_covered = 0
    gold_actions = 0
    gold_implemented = 0
    gold_implementation_targets = 0
    for case in cases:
        actual = {
            row["requirement_id"]: row["kind"] for row in case["phase_6_3_review"]["dispositions"]
        }
        replay_case = next(row for row in replayed["cases"] if row["case"] == case["case"])
        ids = {
            (row["service_spec_fact"]["spec_section"], row["service_spec_fact"]["fact_key"]): row[
                "requirement_id"
            ]
            for row in replay_case["gap_matrix"]["items"]
        }
        for row in case["phase_6_3_gold_comparison"]["requirements"]:
            kind = actual.get(ids.get(tuple(row["requirement"]), ""))
            gold_actions += 1
            gold_covered += kind is not None
            if row["disposition"] == "implement":
                gold_implementation_targets += 1
                gold_implemented += kind == "implementation"
    compatible["actionable_disposition"] = rate(gold_covered, gold_actions)
    compatible["gold_implementation_targets_planned"] = rate(
        gold_implemented, gold_implementation_targets
    )
    return {
        "dataset_manifest_sha256": replayed["dataset_manifest_sha256"],
        "phase_6_1": baseline["plan_totals"],
        "phase_6_2": comparable("phase_6_2"),
        "phase_6_3_gold_comparison": compatible,
        "phase_6_3_contract_coverage": rate(
            len(dispositions), sum(c["phase_6_3_actions"] for c in cases)
        ),
        "phase_6_3_investigations": sum(row["kind"] == "investigation" for row in dispositions),
        "phase_6_3_all_executable_step_scope": rate(
            sum(bool(row["scope"]) for row in reviews), len(reviews)
        ),
        "cases": cases,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = comparison()
    with args.output.open("x", encoding="utf-8", newline="\n") as out:
        json.dump(report, out, indent=2, sort_keys=True)
        out.write("\n")
    for key, value in report.items():
        if key not in {"cases", "dataset_manifest_sha256"}:
            print(key, json.dumps(value, sort_keys=True))


if __name__ == "__main__":
    main()
