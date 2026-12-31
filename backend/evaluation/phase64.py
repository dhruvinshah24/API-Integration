"""Replay Phase 6.4 on the unchanged frozen evaluation cases without network or a database."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.schemas.ai import IntegrationPlanDraft
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapMatrix
from app.services.ai.base import AIProviderError
from app.services.ai.context_builder import build_secure_planning_context
from app.services.ai.mock_provider import MockAIProvider
from app.services.ai.prompts import build_default_prompt_registry
from app.services.ai.review_coordinator import CallReservation, coordinate_plan_review
from app.services.ai.review_findings import inspect_packet, project_review
from app.services.planning.plan_compiler import compile_reviewed_plan
from app.services.planning.plan_review import build_plan_facts
from evaluation.run import ROOT, read_record, replay, repo_inputs
from evaluation.score import plan_score


class ReplayLedger:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.results: list[dict[str, Any]] = []

    def reserve(self, call: CallReservation) -> None:
        self.calls.append(asdict(call))

    def record(self, call: CallReservation, details: dict[str, Any]) -> None:
        self.results.append({"ordinal": call.ordinal, **details})


def comparison() -> dict[str, Any]:
    replayed, _ = replay("v1", "mock")
    manifest = json.loads((ROOT / "backend/evaluation/v1/manifest.json").read_bytes())
    settings = Settings.model_construct()
    template = build_default_prompt_registry().get("integration_plan_draft")
    cases = []
    for obs, entry in zip(replayed["cases"], manifest["cases"], strict=True):
        assert obs["case"] == entry["case"]
        files = set(repo_inputs(ROOT, entry["repository"])[0])
        labels = json.loads(read_record(ROOT, entry["gold"]))["requirements"]
        spec = ServiceSpec.model_validate(obs["documentation"]["spec"])
        cap = CapabilityMap.model_validate(obs["repository"]["capability_map"])
        matrix = GapMatrix.model_validate(obs["gap_matrix"])
        facts = build_plan_facts(spec, matrix, cap, files)
        draft = IntegrationPlanDraft.model_validate(obs["plan"]["draft"])
        before = compile_reviewed_plan(draft, facts)
        before_findings = inspect_packet(project_review(draft, before, facts))
        context = build_secure_planning_context(
            integration_title=obs["case"].replace("_", " "),
            integration_goal="Integrate the frozen API contract with the frozen PHP repository.",
            spec=spec,
            capability_map=cap,
            gap_matrix=matrix,
            repo_manifest_files=files,
        )
        ledger = ReplayLedger()
        provider = MockAIProvider()
        result: dict[str, Any] = {"outcome": "passed"}
        try:
            reviewed = coordinate_plan_review(
                provider=provider,
                settings=settings,
                context=context,
                template=template,
                facts=facts,
                compile_plan=lambda draft, facts=facts: compile_reviewed_plan(draft, facts),
                ledger=ledger,
                check_abort=lambda: None,
            ).draft
            result["compiled_score"] = plan_score(
                labels, obs["gap_matrix"]["items"], reviewed, files
            )
        except AIProviderError as exc:
            result.update(outcome="stopped", reason=str(exc))
        cases.append(
            {
                "case": obs["case"],
                "before": {
                    "raw_findings": [
                        finding.model_dump(mode="json") for finding in before_findings
                    ],
                    "compiled_score": plan_score(labels, obs["gap_matrix"]["items"], before, files),
                    "provider_calls": 1,
                },
                "after": {
                    **result,
                    "provider_calls": len(ledger.calls),
                    "refinement_calls": sum(call["stage"] == "refinement" for call in ledger.calls),
                    "reservations": ledger.calls,
                    "attempts": ledger.results,
                },
            }
        )
    return {"dataset_manifest_sha256": replayed["dataset_manifest_sha256"], "cases": cases}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    report = comparison()
    with args.output.open("x", encoding="utf-8", newline="\n") as out:
        json.dump(report, out, indent=2, sort_keys=True)
        out.write("\n")
    for row in report["cases"]:
        print(
            row["case"],
            *(row["after"][key] for key in ("outcome", "provider_calls", "refinement_calls")),
        )


if __name__ == "__main__":
    main()
