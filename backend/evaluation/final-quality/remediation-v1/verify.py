"""Replay the unchanged v1 oracle and verify structural isolation with the current prompt."""

import json
import re
import runpy
from pathlib import Path

from app.services.ai.base import AIRequest
from app.services.ai.context_builder import build_secure_planning_context
from app.services.ai.mock_provider import MockAIProvider
from app.services.ai.prompts import REVIEWED_PLAN_PROMPT_VERSION, build_default_prompt_registry
from app.services.ai.validator import validate_ai_plan_draft
from app.services.planning.plan_compiler import compile_reviewed_plan
from app.services.planning.plan_review import build_plan_facts

FROZEN = Path(__file__).resolve().parents[1] / "v1"
BLOCK = re.compile(r'<untrusted_source_data id="[^"]+">\n.*?\n</untrusted_source_data>', re.S)


def main() -> None:
    frozen = runpy.run_path(str(FROZEN / "measure.py"))
    cases, gold = frozen["load"]()
    template = build_default_prompt_registry().get(
        "integration_plan_draft", REVIEWED_PLAN_PROMPT_VERSION,
    )
    observations = []
    for case in cases:
        expected = gold[case["id"]]
        legacy = frozen["observe"](case, expected, "review-v2")
        revised = frozen["observe"](case, expected, "review-v3")
        spec, cap, matrix = frozen["inputs"](case)
        facts = build_plan_facts(spec, matrix, cap, {frozen["FILE"]})
        context = build_secure_planning_context(
            integration_title=case["id"], integration_goal="Review the documented operation.",
            spec=spec, capability_map=cap, gap_matrix=matrix, repo_manifest_files={frozen["FILE"]},
            operation_evidence=facts.operation_evidence, context_version="review-v3",
        )
        request = AIRequest(
            model="mock-planner-v1", system_instructions=template.system_instructions,
            user_content=context.user_content,
            output_schema=template.output_json_schema(allow_investigation_only=context.operation_aware),
            timeout_seconds=10,
        )
        response = MockAIProvider().generate_structured_json(request)
        draft = validate_ai_plan_draft(response=response, context=context, max_response_bytes=524288)
        plan = compile_reviewed_plan(draft, facts)
        expected_operation = expected["declared_operation"]
        brief, _ = json.JSONDecoder().raw_decode(
            context.user_content.split("PLANNING_BRIEF_JSON: ", 1)[1],
        )
        endpoint_rows = [
            row for row in matrix.items
            if row.category == "endpoint" and row.service_spec_fact.fact_key == expected_operation
        ]
        assert plan.plan_review is not None
        observations.append({
            "id": case["id"],
            "split": case["split"],
            "original_control_pass": legacy["passed_control"],
            "remediated_control_pass": revised["passed_control"],
            "expected_operation_extracted": len(endpoint_rows) == 1,
            "document_source_attributed": bool(endpoint_rows) and all(
                ref.source_id == "contract" and bool(ref.schema_path)
                for row in endpoint_rows for ref in row.doc_evidence
            ) and all(row.doc_evidence for row in endpoint_rows),
            "all_user_input_framed": not BLOCK.sub("", request.user_content).strip(),
            "all_requirements_in_brief": {item["requirement_id"] for item in brief["gap_items"]}
            == {row.requirement_id for row in matrix.items},
            "structured_output_valid": True,
            "bindings_outside_fixture": revised["unknown_scope"],
            "compiled_scope_references": revised["patchable_requirements"],
            "false_covered": revised["false_covered"],
            "definite_coverage_forbidden": expected["no_definite_endpoint"],
        })
    print(json.dumps({"prompt_version": template.version, "cases": observations}, indent=2))


if __name__ == "__main__":
    main()
