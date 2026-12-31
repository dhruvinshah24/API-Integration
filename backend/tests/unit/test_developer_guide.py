"""Offline plan quality controls for the CedarDispatch, Trailhead and NexaMart patterns."""
from __future__ import annotations

from uuid import uuid4

import pytest

from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.services.ai.base import AIProvenanceError
from app.services.ai.review_findings import inspect_packet, project_review
from app.services.planning.developer_guide import with_developer_guidance
from app.services.planning.plan_compiler import compile_reviewed_plan
from app.services.planning.plan_review import PlanFacts, build_plan_facts, validate_plan_review
from app.services.planning.test_candidates import existing_payload_tests
from tests.fixtures_typed import required
from tests.unit.test_gap_matcher_audit_regressions import _match
from tests.unit.test_mixed_source_plan_accuracy import _draft
from tests.unit.test_phase4_1_gap_matrix import _code_ev, _make_base_cap, _make_base_spec

TEST = "tests/Feature/FlowTest.php"
OWNER = "app/Http/Controllers/FlowController.php"
CLIENT = "app/Integrations/ProviderClient.php"


def _inputs(
    operation: str = "reservations",
    method: str = "reserve",
    field: str = "priority",
    arg: str = "priority",
) -> tuple[ServiceSpec, CapabilityMap, PlanFacts, dict[str, str], str]:
    repo = str(uuid4())
    symbol = "App\\Integrations\\ProviderClient::" + method
    target = "https://api.demopay.test/v1/" + operation
    handler = r"App\Http\Controllers\FlowController::submit"
    spec = _make_base_spec(str(uuid4()), auth_schemes=[], unknown_fields=["auth_schemes"])
    endpoint = spec.endpoints[0]
    endpoint.path = "/v1/" + operation
    endpoint.operation_id = method
    endpoint.auth_scheme_names = []
    choices = {"priority": ["standard", "rush"], "service_level": ["standard", "express"]}
    prop = {"type": "string", **({"enum": choices[field]} if field in choices else {})}
    required(endpoint.request_body).schemas_by_content_type["application/json"] = {
        "type": "object", "required": ["reference", field],
        "properties": {"reference": {"type": "string"}, field: prop},
    }
    cap = _make_base_cap(
        repo, routes=[], validation_rules=[],
        external_http_clients=[{
            "client_library": "laravel_http", "http_method": "POST",
            "target_url_or_expr": target, "caller_symbol": symbol,
            "call_site_id": "one", "receiver_identity": "Http", "php_method": "post",
            "implementation_status": "explicitly_implemented", "confidence": "documented",
            "payload_fields": ["reference"],
            "outbound_flow": {
                "target": target, "origin_certainty": "definite", "headers_complete": True,
                "payload_sources": {"reference": [{"line_start": 4, "line_end": 4}]},
            },
            "evidence": [_code_ev(repo, CLIENT, 3, 5, symbol)],
        }],
        responses_and_errors=[{
            "handler_symbol": handler, "upstream_client_symbol": symbol,
            "status_codes": ["201"], "implementation_status": "explicitly_implemented",
            "confidence": "documented", "evidence": [_code_ev(repo, OWNER, 28, 28, handler)],
        }],
        http_fake_tests=[{
            "file_path": TEST, "test_class": r"Tests\Feature\FlowTest",
            "method": "test_request", "url": target, "http_method": "POST",
        }],
    )
    sources = {
        CLIENT: f"<?php\npublic function {method}($reference, ${arg}) {{\n"
                f"return Http::post('{target}', [\n'reference' => $reference,\n]);\n}}",
        TEST: "<?php\nnamespace Tests\\Feature;\nclass FlowTest extends TestCase {\n"
              "public function test_request() { Http::fake(); }\n}",
        OWNER: "",
    }
    gap = _match(spec, cap, rules_version="gap-rules-1.11")
    facts = build_plan_facts(spec, gap, cap, set(sources))
    rid = next(k for k, v in facts.actionable.items() if v.category == "request_payload")
    return spec, cap, facts, sources, rid


@pytest.mark.parametrize(("operation", "method", "field", "arg", "expected"), [
    ("shipments", "createShipment", "service_level", "serviceLevel", "express"),
    ("reservations", "reserve", "priority", "priority", "rush"),
    ("payments", "createPayment", "currency", "order", None),
])
def test_first_plan_only_changes_the_missing_mapping(
    operation: str, method: str, field: str, arg: str, expected: str
) -> None:
    spec, cap, facts, sources, rid = _inputs(operation, method, field, arg)
    tests = existing_payload_tests(facts, cap, frozenset(), sources)
    facts = with_developer_guidance(facts, cap, spec, sources, tests)
    plan = compile_reviewed_plan(_draft(), facts, discovered_tests=tests)
    review = plan.plan_review
    assert review is not None
    assert {x.requirement_id for x in review.dispositions} == set(facts.actionable)
    [step] = review.steps
    [scope] = step.scope
    assert scope.file_path == CLIENT and scope.symbol.endswith("::" + method)
    assert [t.test_methods for t in step.supporting_tests] == [["test_request"]]
    guide = step.guidance[rid]
    assert "No authentication scheme" in guide.authentication
    assert "HTTP 201 · body schema unspecified" in guide.responses
    assert any("FlowController::submit" in line and "201" in line for line in guide.related)
    assert guide.source_lines == ["'reference' => $reference,"]
    assert facts.operation_evidence[rid].missing_payload_fields == [field]
    if expected:
        assert guide.examples == [f"'{field}' => ${arg},"]
        assert any(expected in line for line in guide.request_examples)
        assert any("zero requests" in line for line in guide.testing)
    else:
        assert "verified input" in guide.examples[0] and "$order" not in guide.examples[0]
    assert all(row.kind == "investigation" for row in review.dispositions
               if row.requirement_id != rid)
    guide.related.clear()
    with pytest.raises(AIProvenanceError, match="guidance"):
        validate_plan_review(plan, facts)
    assert any(row.severity == "blocking" for row in inspect_packet(
        project_review(_draft(), plan, facts)
    ))


@pytest.mark.parametrize("case", ["method", "url", "missing", "ambiguous", "pest", "caller"])
def test_uncertain_or_unrelated_test_never_adds_file_authority(case: str) -> None:
    spec, cap, facts, sources, rid = _inputs()
    [test] = cap.http_fake_tests
    if case == "method":
        test.http_method = "GET"
    elif case == "url":
        test.url += "/other"
    elif case == "ambiguous":
        cap.http_fake_tests.append(test.model_copy(update={"method": "test_other"}))
    elif case == "pest":
        cap.http_fake_tests.clear()
        sources[TEST] = f"it('reserves', function () {{ Http::fake(['{test.url}']); 'POST'; }});"
    elif case == "caller":
        cap.external_http_clients.append(cap.external_http_clients[0].model_copy(deep=True))
    else:
        sources[TEST] = "<?php"
    assert existing_payload_tests(facts, cap, frozenset(), sources) == ()
    facts = with_developer_guidance(facts, cap, spec, sources, ())
    notes = " ".join(facts.guidance[rid].testing)
    if case in {"ambiguous", "pest"}:
        assert "Candidate only" in notes and TEST in notes
    if case in {"method", "url"}:
        assert "No unique existing test" in notes and TEST not in notes
    if case == "caller":
        assert "Multiple calls" in facts.guidance[rid].related[0]


def test_request_header_and_body_remain_distinct_and_scoped() -> None:
    spec, cap, _, sources, _ = _inputs()
    from app.schemas.documentation import EndpointSpec

    endpoint = spec.endpoints[0].model_dump()
    endpoint["parameters"] = [{"name": "X-Depot", "location": "header", "required": True}]
    spec.endpoints[0] = EndpointSpec.model_validate(endpoint)
    matrix = _match(spec, cap, rules_version="gap-rules-1.11")
    facts = build_plan_facts(spec, matrix, cap, set(sources))
    rid = next(k for k, v in facts.actionable.items()
               if v.service_spec_fact.spec_section == "required_headers")
    facts = with_developer_guidance(facts, cap, spec, sources, ())
    guide = facts.guidance[rid]
    assert "X-Depot" in guide.instructions[0]
    assert not guide.examples and not guide.request_examples
    assert any("POST /v1/reservations" in v and "body stays unchanged" in v
               for v in guide.testing)


def test_saved_summary_and_document_sources_must_match_the_verified_step() -> None:
    spec, cap, facts, sources, _ = _inputs()
    facts = with_developer_guidance(facts, cap, spec, sources, ())
    plan = compile_reviewed_plan(_draft(), facts)
    with pytest.raises(AIProvenanceError, match="summary"):
        validate_plan_review(plan.model_copy(update={"executive_summary": "All done"}), facts)
    plan.api_integration_steps[0].doc_source_ids = ["wrong-document"]
    with pytest.raises(AIProvenanceError, match="documentation"):
        validate_plan_review(plan, facts)


def test_commented_out_or_wrong_class_test_cannot_be_authorized() -> None:
    spec, cap, facts, sources, _ = _inputs()
    tests = existing_payload_tests(facts, cap, frozenset(), sources)
    assert len(tests) == 1
    original = sources[TEST]
    for invalid in (
        original.replace("class FlowTest", "class OtherTest"),
        original.replace("public function test_request()", "/* public function test_request() */"),
    ):
        sources[TEST] = invalid
        assert existing_payload_tests(facts, cap, frozenset(), sources) == ()
        with pytest.raises(AIProvenanceError, match="Cannot verify"):
            with_developer_guidance(facts, cap, spec, sources, tests)
