"""Supporting tests are explicit scope and never expand production authority."""

from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import ActorContext, get_current_actor
from app.api.v1.planning import router
from app.core.errors import ValidationDomainError
from app.db.models import IntegrationCase, IntegrationPlan
from app.db.session import get_db
from app.schemas.ai import IntegrationPlanDraft, SupportingTestScope
from app.schemas.capability_map import PhpAstScannerResult, PhpParsedFileAst
from app.schemas.structured_patch import PatchResult, StructuredPatchRequest
from app.services.ai.base import AIProvenanceError
from app.services.analysis import GenericPhpAdapter
from app.services.execution_patch import validate_patches, validate_supporting_test_path
from app.services.execution_steps import OpenStep
from app.services.execution_validation import _audit_scope
from app.services.planning.plan_compiler import compile_reviewed_plan
from app.services.planning.plan_review import build_plan_facts
from app.services.planning.service import PlanningService
from app.services.policy.approval_service import PlanApprovalService, compute_plan_content_hash
from tests.unit.test_gap_matcher_audit_regressions import _match
from tests.unit.test_mixed_source_plan_accuracy import _draft
from tests.unit.test_phase3_4_frameworks import _composer
from tests.unit.test_phase4_1_gap_matrix import _make_base_cap, _make_base_spec

TEST_PATH = "tests/Feature/SubmitOrderTest.php"


def _scope(requirement_id: str) -> SupportingTestScope:
    return SupportingTestScope(
        requirement_id=requirement_id,
        file_path=TEST_PATH,
        action="create",
        test_class=r"Tests\Feature\SubmitOrderTest",
        test_methods=["test_accepts_valid_order"],
        acceptance_by_method={"test_accepts_valid_order": "Send exactly one valid request."},
        reason="Exercise payload validation through the public service method.",
    )


def _plan(
    *, existing: bool = False, unrelated: bool = False
) -> tuple[IntegrationPlanDraft, SupportingTestScope]:
    spec = _make_base_spec("11111111-1111-4111-8111-111111111111")
    assert spec.endpoints[0].request_body is not None
    spec.endpoints[0].request_body.schemas_by_content_type["application/json"] = {
        "type": "object",
        "required": ["items"],
        "properties": {"items": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["quantity"],
                "properties": {"quantity": {"type": "integer", "minimum": 1}},
            },
        }},
    }
    cap = _make_base_cap("22222222-2222-4222-8222-222222222222", routes=[])
    call = cap.external_http_clients[0]
    call.payload_fields = ["items"]
    call.evidence[0].symbol_name = call.caller_symbol
    gap = _match(spec, cap)
    files = {"src/Service/DemoPayClient.php"}
    if existing:
        files.add(TEST_PATH)
    facts = build_plan_facts(spec, gap, cap, files)
    rid = next(iter(facts.body_constraints))
    test = _scope("unrelated" if unrelated else rid)
    if existing:
        test = test.model_copy(update={"action": "modify"})
    plan = compile_reviewed_plan(
        _draft(), facts, implementation_targets=frozenset({rid}), supporting_tests=(test,)
    )
    return plan, test


@pytest.mark.parametrize("existing", [False, True])
def test_supporting_scope_is_separate_and_digest_bound(existing: bool) -> None:
    plan, test = _plan(existing=existing)
    assert plan.plan_review is not None
    assert plan.plan_review.steps[0].supporting_tests == [test]
    assert plan.api_integration_steps[0].affected_files == ["src/Service/DemoPayClient.php"]
    assert "Send exactly one valid request." in plan.api_integration_steps[0].acceptance_criteria
    original = compute_plan_content_hash(plan.model_dump(mode="json"))
    plan.plan_review.steps[0].supporting_tests[0].reason = "A revised reason for test coverage."
    assert compute_plan_content_hash(plan.model_dump(mode="json")) != original


def test_unrelated_supporting_test_is_rejected() -> None:
    with pytest.raises(AIProvenanceError, match="explicit generation request"):
        _plan(unrelated=True)


@pytest.mark.parametrize("with_tests", [False, True])
def test_plan_review_get_preserves_saved_scope_and_digest(
    monkeypatch: pytest.MonkeyPatch, with_tests: bool
) -> None:
    draft, supporting_test = _plan()
    saved_json = draft.model_dump(mode="json")
    if not with_tests:
        saved_json["plan_review"]["steps"][0].pop("supporting_tests")
    case = IntegrationCase(id=uuid4(), workspace_id=uuid4())
    actor = ActorContext(uuid4(), "reviewer@example.test", case.workspace_id, "developer")
    now = datetime.now(UTC)
    plan = IntegrationPlan(
        id=uuid4(), workspace_id=case.workspace_id, case_id=case.id, version=6,
        gap_matrix_id=uuid4(), service_spec_id=uuid4(), capability_map_id=uuid4(),
        gap_matrix_version=4, service_spec_version=1, capability_map_version=1,
        gap_input_fingerprint="1" * 64, service_spec_fingerprint="2" * 64,
        doc_bundle_hash="3" * 64, snapshot_hash="4" * 64,
        provider="mock", model_name="mock-planner-v1", prompt_template_id="integration_plan_draft",
        prompt_template_version="v1", primary_framework="laravel", status="ready_for_review",
        is_current=True, plan_json=saved_json, generated_at=now, created_at=now, updated_at=now,
    )
    monkeypatch.setattr(PlanningService, "get_plan", lambda *args, **kwargs: (case, plan, [], []))
    monkeypatch.setattr(
        PlanApprovalService, "check_plan_freshness", lambda *args, **kwargs: (True, None)
    )
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides.update({get_current_actor: lambda: actor, get_db: lambda: Mock()})
    client = TestClient(app)
    for version in ("current", str(plan.version)):
        response = client.get(f"/integrations/{case.id}/plans/{version}")
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["plan_content_hash"] == compute_plan_content_hash(saved_json)
        step = result["plan_json"]["plan_review"]["steps"][0]
        if with_tests:
            assert step["supporting_tests"] == [supporting_test.model_dump(mode="json")]
        else:
            assert "supporting_tests" not in step


@pytest.mark.parametrize(
    ("path", "existing", "message"),
    [
        ("tests/Feature/../SubmitOrderTest.php", set(), "safe PHPUnit"),
        ("app/Services/SubmitOrderTest.php", set(), "safe PHPUnit"),
        (TEST_PATH, {"tests/feature/submitordertest.php"}, "conflicts"),
        (TEST_PATH, {"tests/Feature"}, "conflicts"),
        (TEST_PATH, {"tests/feature/OtherTest.php"}, "casing"),
    ],
)
def test_supporting_path_rejects_unsafe_locations_and_conflicts(
    path: str, existing: set[str], message: str
) -> None:
    scope = _scope("requirement").model_copy(update={"file_path": path})
    with pytest.raises(ValidationDomainError, match=message):
        validate_supporting_test_path(scope, existing)


def test_patch_cannot_create_an_unapproved_test_or_unrelated_production_file() -> None:
    plan, test = _plan()
    step = plan.api_integration_steps[0]
    request = StructuredPatchRequest.model_validate({
        "patches": [{"operation": "create", "file_path": TEST_PATH, "content": "<?php\n"}],
    })
    with pytest.raises(ValidationDomainError, match="outside the approved"):
        validate_patches(Mock(), {}, step, [], request, [])
    assert validate_patches(Mock(), {}, step, [], request, [], supporting_tests=(test,)) == {
        TEST_PATH: b"<?php\n",
    }
    request.patches.append(request.patches[0].model_copy(update={"file_path": "app/Other.php"}))
    with pytest.raises(ValidationDomainError, match="outside the approved"):
        validate_patches(Mock(), {}, step, [], request, [], supporting_tests=(test,))


def test_phpunit_outbound_calls_cannot_become_production_evidence() -> None:
    sample = PhpParsedFileAst.model_validate({
        "relative_path": TEST_PATH,
        "line_count": 3,
        "static_calls": [{
            "class_name": r"Illuminate\Support\Facades\Http",
            "method_name": "post",
            "arg_count": 1,
            "first_str_arg": "https://provider.test/v1/orders",
            "line_start": 2,
            "line_end": 2,
            "outbound": {},
        }],
    })
    ast = PhpAstScannerResult(
        ast_schema_version="1.0", php_runtime_version="8.3", nikic_version="5.10",
        target_php_version="8.2", scanned_files_count=2, total_records_count=2,
        files=[sample, sample.model_copy(update={"relative_path": "app/SubmitOrder.php"})],
    )
    cap = GenericPhpAdapter().build_capability_map(
        repo_source_id="example", snapshot_hash="a" * 64, total_files_in_archive=2,
        excluded_files_count=0, ast_result=ast, composer=_composer(),
    )
    assert len(cap.external_http_clients) == 1
    assert cap.external_http_clients[0].evidence[0].file_path == "app/SubmitOrder.php"


def test_scope_audit_accepts_only_the_test_file_bound_to_the_step() -> None:
    plan, test = _plan()
    step = plan.api_integration_steps[0]
    production = step.affected_files[0]
    baseline = "a" * 40
    commit = "b" * 40
    git = Mock()
    git.parent.return_value = baseline
    git.tree.return_value = {production: "baseline-blob"}
    opened = OpenStep(Mock(), plan, step, git, baseline, commit, "unused")
    patch = PatchResult(
        step_id=step.step_id, baseline_commit=baseline, step_commit=commit,
        changed_files=[production, test.file_path], reuse=[],
    )
    tree = {production: "updated-blob", test.file_path: "test-blob"}
    approved, _ = _audit_scope(opened, patch, tree)
    assert (approved.status, approved.files) == ("passed", sorted(tree))
    unrelated = "tests/Feature/UnapprovedTest.php"
    rejected, _ = _audit_scope(
        opened, patch.model_copy(update={"changed_files": [production, unrelated]}),
        {production: "updated-blob", unrelated: "other-test-blob"},
    )
    assert (rejected.status, rejected.code) == ("failed", "scope_mismatch")
