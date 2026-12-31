"""A verified Laravel convention permits only fixed offline request definitions."""

import hashlib
import json
from dataclasses import replace

import pytest

from app.core.errors import ValidationDomainError
from app.schemas.ai import DeveloperGuidance, IntegrationPlanDraft
from app.schemas.capability_map import ComposerPackageRef, IndexedFile, IndexedSymbol
from app.services.ai.base import AIProvenanceError
from app.services.ai.review_findings import inspect_packet, project_review
from app.services.planning.endpoint_targets import (
    target_source,
    verify_target_source,
    with_endpoint_targets,
)
from app.services.planning.plan_compiler import compile_reviewed_plan
from app.services.planning.plan_review import PlanFacts, build_plan_facts, validate_plan_review
from evaluation.run import replay
from tests.unit.test_gap_matcher_audit_regressions import _match
from tests.unit.test_laravel_layout import COMPOSER, project


def fixture(issue: str = "") -> PlanFacts:
    _, spec, cap, _, files = project()
    composer = json.loads(COMPOSER)
    composer["require-dev"] = {"phpunit/phpunit": "^11"}
    composer["autoload-dev"] = {"psr-4": {"Tests\\": "tests/"}}
    if issue == "ambiguous":
        composer["autoload"]["psr-4"]["App\\Integrations\\"] = "other/"
    source = json.dumps(composer)
    idx = cap.repository_index
    assert idx
    cap.framework_detection.composer_packages.append(ComposerPackageRef(
        name="phpunit/phpunit", version_constraint="^11", section="require-dev"
    ))
    idx.files.append(IndexedFile(
        path="composer.json", module="root", role="configuration", state="metadata",
        sha256=hashlib.sha256(source.encode()).hexdigest(),
    ))
    peers = [r"App\Integrations\TrainingClient", r"Tests\Unit\ProfileTest"]
    if issue == "provider":
        peers.append(r"App\Integrations\CopperlineClient")
    if issue == "collision":
        peers.append(r"App\Integrations\CopperlinePostV1PaymentsTarget")
    for name in peers:
        path = name.replace("\\", "/").replace("App/", "app/").replace("Tests/", "tests/")+".php"
        files.add(path)
        idx.files.append(IndexedFile(path=path, module="test", role="php", state="parsed"))
        idx.symbols.append(IndexedSymbol(path=path, name=name, kind="class", start=3, end=8))
    cap.coverage.total_files_in_archive = len(files)
    cap.coverage.analyzed_php_files = len(files)-1
    if issue == "incomplete":
        cap.coverage.truncated = True
    if issue == "digest":
        source += " "
    if issue == "no_test":
        idx.symbols.pop()
    if issue == "unsafe":
        spec.endpoints[0].path = "/v1/../pay"
    matrix = _match(spec, cap, rules_version="gap-rules-1.26")
    facts = build_plan_facts(spec, matrix, cap, files)
    if issue == "uncertain":
        for item in facts.actionable.values():
            if item.service_spec_fact.spec_section == "endpoints":
                item.status = "requires_investigation"
    facts = replace(facts, guidance={
        key: DeveloperGuidance(
            operation=op.operation, current=[], related=[], instructions=["Implement full client"],
            examples=[], responses=[], authentication="Assumed", testing=["Find a feature test"],
        )
        for key, op in facts.operation_evidence.items()
        if key in facts.actionable and facts.actionable[key].category == "endpoint"
    })
    return with_endpoint_targets(facts, cap, spec, {"composer.json": source})


@pytest.mark.parametrize("issue", [
    "provider", "collision", "incomplete", "ambiguous", "digest", "no_test", "unsafe", "uncertain",
])
def test_fail_closed(issue: str) -> None:
    assert not fixture(issue).endpoint_targets


@pytest.fixture(scope="module")
def draft() -> IntegrationPlanDraft:
    row = next(c for c in replay("v1", "mock")[0]["cases"] if c["case"] == "payments")
    return IntegrationPlanDraft.model_validate(row["plan"]["draft"])


def test_approved_surface_has_no_transport_or_simulator_edits(draft: IntegrationPlanDraft) -> None:
    facts = fixture()
    assert len(facts.endpoint_targets) == 1
    rid, target = next(iter(facts.endpoint_targets.items()))
    assert target.scope.file_path == "app/Integrations/CopperlinePostV1PaymentsTarget.php"
    assert not facts.scope_by_requirement[rid] and not facts.operation_evidence[rid].calls
    plan = compile_reviewed_plan(draft, facts)
    assert plan.plan_review and len(plan.plan_review.steps) == 1
    step = plan.plan_review.steps[0]
    assert step.supporting_tests == [target.test]
    assert "No HTTP" in step.guidance[rid].instructions[0]
    assert target.test.file_path in step.guidance[rid].testing[0]
    assert "Assumed" not in step.guidance[rid].authentication
    assert step.scope == [target.scope] and target.scope.action == "create"
    assert plan.proposed_file_changes == [target.proposal]
    validate_plan_review(IntegrationPlanDraft.model_validate_json(plan.model_dump_json()), facts)
    packet = project_review(plan, plan, facts)
    assert rid not in packet.unresolved_operations
    assert not any(f.kind == "unsupported_scope" for f in inspect_packet(packet))
    content = target_source(target.scope.symbol, target.operation).encode()
    verify_target_source(plan, step.step_id, {target.scope.file_path: content})
    for modified in (b"", content + b"Http::get('/private');", content.replace(b"POST", b"GET")):
        with pytest.raises(ValidationDomainError):
            verify_target_source(plan, step.step_id, {target.scope.file_path: modified})
    with pytest.raises(AIProvenanceError):
        validate_plan_review(plan, replace(facts, endpoint_targets={}))


@pytest.mark.parametrize("mutation", ["test", "method", "modify", "path", "instruction", "proof"])
def test_tampering_still_fails(draft: IntegrationPlanDraft, mutation: str) -> None:
    facts = fixture()
    plan = compile_reviewed_plan(draft, facts)
    assert plan.plan_review
    record = plan.plan_review.steps[0]
    scope = record.scope[0]
    if mutation == "test":
        record.supporting_tests.clear()
    elif mutation == "method":
        scope.symbol += "Unsafe"
    elif mutation == "modify":
        scope.action = "modify"
    elif mutation == "proof":
        scope.evidence_id = "model-assertion"
    elif mutation == "instruction":
        plan.api_integration_steps[0].description = "Send the request now."
    else:
        scope.file_path = "app/Integrations/Other.php"
        plan.api_integration_steps[0].affected_files = [scope.file_path]
        plan.proposed_file_changes[0].file_path = scope.file_path
    with pytest.raises(AIProvenanceError):
        validate_plan_review(plan, facts)

