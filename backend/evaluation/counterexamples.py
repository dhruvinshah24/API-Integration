"""Run frozen counterexamples and explicit, offline fault-injection cases."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.schemas.ai import IntegrationPlanDraft
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.services.ai.base import AIProvenanceError
from app.services.ai.validator import validate_plan_draft_structure_and_provenance
from app.services.planning.gap_matcher import GapMatcher
from evaluation.run import REPLAY_TIME, read_record, replay_case
from evaluation.score import execution_receipts, key, plan_score


def run_counterexamples(
    report: dict[str, Any],
    manifest: dict[str, Any],
    labels: dict[str, list[dict[str, Any]]],
    sources: dict[str, set[str]],
    *,
    root: Path,
) -> list[dict[str, Any]]:
    cases = {case["case"]: case for case in report["cases"]}
    catalog = json.loads(read_record(root, manifest["counterexamples"]))
    results = {}

    def record(name: str, kind: str, ok: bool | None, detail: Any) -> None:
        results[name] = {
            "id": name,
            "kind": kind,
            "result": "unmeasured" if ok is None else ("pass" if ok else "fail"),
            "detail": detail,
        }

    def item(case: str, fact: str) -> dict[str, Any]:
        return next(
            i
            for i in cases[case]["gap_matrix"]["items"]
            if i["service_spec_fact"]["fact_key"] == fact
        )

    def statuses(case: str, *facts: str) -> dict[str, Any]:
        return {fact: item(case, fact)["status"] for fact in facts}

    covered = "already_implemented"
    inbound = statuses("generic_php", "GET /health", "GET /health responses")
    record("inbound-route", "observed", all(s == "missing" for s in inbound.values()), inbound)
    methods = statuses("payments", "GET /payments", "GET /payments/{payment_id}")
    record("method-and-path", "observed", all(s == "missing" for s in methods.values()), methods)
    header = item("held_out", "POST /parcels X-Depot")
    header_anchors = header["code_evidence"]
    record(
        "wrong-client-origin",
        "observed",
        not any(e["line_start"] == 20 for e in header_anchors),
        header_anchors,
    )
    base = item("northstar_blocked", "https://api.northstar-inventory.test/v1")
    record(
        "dynamic-base-url",
        "observed",
        base["status"] != covered
        and any(ref["file_path"] == "config/services.php" for ref in base["code_evidence"]),
        {"status": base["status"], "rule": base["matching_rule_id"]},
    )
    # Isolate the GET decoy by inspecting which call was actually cited.
    record(
        "header-wrong-operation",
        "observed",
        not any(e["symbol_name"] == "ParcelClient::lookup" for e in header_anchors),
        {"status": header["status"], "anchors": header_anchors},
    )
    headers = statuses("held_out", "POST /parcels X-Depot", "GET /parcels/{id} X-Depot")
    record(
        "header-shared-contract",
        "observed",
        list(headers.values()) == ["missing", covered],
        headers,
    )
    response = item("payments", "POST /payments responses")
    schema_keys = [
        key(i["service_spec_fact"])
        for i in cases["payments"]["gap_matrix"]["items"]
        if i["service_spec_fact"]["spec_section"] == "endpoints.responses.schemas"
    ]
    record(
        "status-only",
        "observed",
        response["status"] == "partially_implemented" and not schema_keys,
        {"status": response["status"], "schema_requirements": schema_keys},
    )
    record(
        "injected-wrapper",
        "parser unmeasured",
        None,
        {
            "downstream_status": item("symfony", "POST /settle")["status"],
            "reason": "Input map already contains the result of source inspection.",
        },
    )
    record(
        "uncalled-helper",
        "parser unmeasured",
        None,
        {
            "reason": "Curated map omits the unused helper. Extraction remains unmeasured.",
            "counterexample_anchors": header_anchors,
        },
    )
    record(
        "parser-coverage",
        "parser unmeasured",
        None,
        {
            "curated_warning": cases["symfony"]["repository"]["capability_map"][
                "analysis_warnings"
            ],
            "dynamic_get": item("symfony", "GET /settle/{id}")["status"],
        },
    )

    blocked = cases["northstar_blocked"]["historical_observations"][
        "northstar_blocked.execution-observation.json"
    ]
    record("missing-scopes", "historical", None, blocked["scope_claim"])
    results["missing-scopes"]["result"] = "unverified"

    def draft(name: str) -> IntegrationPlanDraft:
        return IntegrationPlanDraft.model_validate(cases[name]["plan"]["draft"])

    def score(name: str, candidate: IntegrationPlanDraft) -> dict[str, Any]:
        return plan_score(
            labels[name], cases[name]["gap_matrix"]["items"], candidate, sources[name]
        )

    def validate(name: str, candidate: IntegrationPlanDraft) -> None:
        gap = cases[name]["gap_matrix"]["items"]
        expected = {i["requirement_id"]: i["status"] for i in gap}
        validate_plan_draft_structure_and_provenance(
            draft=candidate,
            valid_requirement_ids=set(expected),
            expected_gap_statuses=expected,
            valid_doc_source_ids={f"{name}:documentation"},
            valid_repo_files=sources[name],
        )

    pay = "payments"
    completed = "northstar_completed"
    candidate = draft(pay)
    rid = item(pay, "POST /payments responses")["requirement_id"]
    step = next(s for s in candidate.api_integration_steps if rid in s.target_requirement_ids)
    step.affected_files = ["sample-php-app/routes/api.php"]
    validate(pay, candidate)
    scored = score(pay, candidate)
    row = next(
        row for row in scored["requirements"] if row["requirement"][1] == "POST /payments responses"
    )
    record(
        "irrelevant-existing-file",
        "controlled mutation",
        row["path_scope_match"] is False,
        {
            "structural_validator_accepted": True,
            "eligible_but_irrelevant": row["eligible_php_files"],
        },
    )

    step.affected_files = ["missing/DoesNotExist.php"]
    try:
        validate(pay, candidate)
    except AIProvenanceError as exc:
        record(
            "fabricated-file", "controlled mutation", "unknown affected file" in str(exc), str(exc)
        )
    else:
        record("fabricated-file", "controlled mutation", False, "Unknown file accepted.")

    candidate = draft(completed)
    rid = item(completed, "POST /items request")["requirement_id"]
    before = score(completed, candidate)
    candidate.api_integration_steps = [
        s for s in candidate.api_integration_steps if rid not in s.target_requirement_ids
    ]
    candidate.open_questions = [
        q for q in candidate.open_questions if q.related_requirement_id != rid
    ]
    validate(completed, candidate)
    after = score(completed, candidate)
    before_count = sum(r["explicit_disposition"] for r in before["requirements"])
    after_count = sum(r["explicit_disposition"] for r in after["requirements"])
    record(
        "omitted-gap",
        "controlled mutation",
        after_count == before_count - 1,
        {"before": before_count, "after": after_count, "denominator": len(after["requirements"])},
    )

    candidate = draft(pay)
    prerequisite_id = item(pay, "GET /payments")["requirement_id"]
    response_id = item(pay, "GET /payments responses")["requirement_id"]
    implementation = next(
        s for s in candidate.api_integration_steps if prerequisite_id in s.target_requirement_ids
    )
    response_step = next(
        s for s in candidate.api_integration_steps if response_id in s.target_requirement_ids
    )
    implementation.step_order, response_step.step_order = sorted(
        [implementation.step_order, response_step.step_order]
    )
    response_step.depends_on = [implementation.step_id]
    validate(pay, candidate)
    before = score(pay, candidate)
    implementation.step_order, response_step.step_order = (
        response_step.step_order,
        implementation.step_order,
    )
    validate(pay, candidate)
    after = score(pay, candidate)

    def dependency_met(scored: dict[str, Any]) -> bool:
        return next(
            bool(d["satisfied"])
            for d in scored["dependencies"]
            if d["requirement"][1] == "GET /payments responses"
        )

    record(
        "wrong-dependency-order",
        "controlled mutation",
        dependency_met(before) and not dependency_met(after),
        {
            "correct_order": dependency_met(before),
            "reversed_order": dependency_met(after),
            "structural_validator_accepted_reversed_order": True,
        },
    )

    entry = next(e for e in manifest["cases"] if e["case"] == pay)
    paths = root / "backend/evaluation/v1/replay/manifest.json"
    cap = json.loads(paths.read_bytes())["cases"][pay]
    for budget in (9000, 7000, 5000, 3500, 2500):
        context_case, _ = replay_case(
            root,
            entry,
            {**cap, "lf_sha256": cap["sha256"]},
            Settings.model_construct(ai_max_context_chars=budget),
            "mock",
        )
        plan = context_case["plan"]
        if plan["status"] == "validated" and plan["context"]["truncated"]:
            break
    context = plan.get("context", {})
    if plan["status"] == "validated":
        forced = score(pay, IntegrationPlanDraft.model_validate(plan["draft"]))
        undisposed = [
            r["requirement"] for r in forced["requirements"] if not r["explicit_disposition"]
        ]
    else:
        undisposed = None
    record(
        "truncation",
        "controlled production invocation",
        plan["status"] == "validated" and context.get("truncated") is True,
        {
            "character_budget": budget,
            "plan_status": plan["status"],
            "context": context,
            "undisposed_actionable_requirements": undisposed,
        },
    )

    smoke = execution_receipts(
        [
            {
                "status": "passed",
                "checks": [{"kind": "lint", "status": "passed", "code": "ok"}],
            }
        ]
    )
    record(
        "lint-only",
        "controlled mutation",
        smoke["requirements_resolved"] is None and smoke["test_checks_ran"] == 0,
        smoke,
    )
    no_tests = execution_receipts(
        [
            {
                "status": "passed",
                "checks": [{"kind": "tests", "status": "skipped", "code": "no_offline_tests"}],
            }
        ]
    )
    record(
        "tests-unavailable",
        "controlled receipt",
        no_tests["test_checks_unavailable"] == 1 and no_tests["test_checks_ran"] == 0,
        {
            "generic_fixture_has_no_tests": not any(
                p.endswith("Test.php") for p in sources["generic_php"]
            ),
            "receipt_observation": no_tests,
        },
    )

    case = cases[pay]
    spec = ServiceSpec.model_validate(case["documentation"]["spec"])
    payload = spec.model_dump(mode="json")
    payload["conflicts"].append(
        {
            "field_path": "auth_schemes",
            "fact_key": "auth_scheme_mismatch",
            "summary": "Fixture mutation declares conflicting authentication.",
            "primary_value": "BearerAuth",
            "competing_values": ["ApiKey"],
            "resolution_status": "unresolved_conflict",
            "evidence": [],
        }
    )
    mutated = ServiceSpec.model_validate(payload)
    capability = CapabilityMap.model_validate(case["repository"]["capability_map"])
    matrix = GapMatcher().build_gap_matrix(
        service_spec_id="conflict:spec",
        service_spec_version=1,
        doc_bundle_hash=spec.doc_bundle_hash,
        spec=mutated,
        capability_map_id="conflict:capability",
        capability_map_version=1,
        snapshot_hash=capability.snapshot_hash,
        capability_map=capability,
        generated_at=REPLAY_TIME,
    )
    auth = next(i for i in matrix.items if i.service_spec_fact.fact_key == "BearerAuth")
    record(
        "conflicting-auth",
        "controlled production invocation",
        auth.status == "conflicting_implementation",
        {"status": auth.status, "rule": auth.matching_rule_id},
    )

    return [results[row["id"]] for row in catalog] + [
        results[name] for name in ("fabricated-file", "conflicting-auth")
    ]
