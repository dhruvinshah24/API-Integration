"""Regression coverage for equivalent docs and evidence-grounded outbound plans."""

from __future__ import annotations

import json
import uuid

import pytest

from app.schemas.ai import IntegrationPlanDraft, PlanReviewRecord
from app.schemas.documentation import ParameterSpec
from app.services.ai.base import AIProvenanceError
from app.services.ingestion.openapi_parser import extract_openapi_document
from app.services.ingestion.postman_parser import extract_postman_document
from app.services.planning.plan_compiler import compile_reviewed_plan
from app.services.planning.plan_review import (
    build_plan_facts,
    needs_investigation,
    validate_plan_review,
)
from app.services.spec import build_service_spec_bundle
from tests.unit.test_gap_matcher_audit_regressions import _match
from tests.unit.test_phase4_1_gap_matrix import _code_ev, _make_base_cap, _make_base_spec


def _draft() -> IntegrationPlanDraft:
    return IntegrationPlanDraft.model_validate(
        {
            "executive_summary": "Verify outbound payment behavior.",
            "current_capabilities_summary": "A PHP transport is present.",
            "api_integration_steps": [],
            "testing_strategy": {"framework_test_runner": "PHPUnit"},
            "complexity_estimate": {"level": "low", "estimated_person_days_range": "1-2"},
            "plan_review": PlanReviewRecord(dispositions=[], steps=[], prerequisites=[]),
        }
    )


@pytest.mark.parametrize("auth_type", ["bearer", "basic"])
def test_postman_path_template_and_http_auth_merge_by_semantics(auth_type: str) -> None:
    _, openapi = extract_openapi_document(
        b"""
openapi: 3.0.3
info: {title: Orders, version: '1'}
paths:
  /orders/{order_id}:
    get:
      parameters:
        - {in: path, name: order_id, required: true, schema: {type: string}}
      responses: {'200': {description: Found}}
components:
  securitySchemes:
    providerToken: {type: http, scheme: bearer}
security: [{providerToken: []}]
""",
        source_id="spec",
        filename="orders.yaml",
    )
    raw = "{{baseUrl}}/orders/{{order_id}}"
    postman = extract_postman_document(
        json.dumps(
            {
                "info": {
                    "name": "Order examples",
                    "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
                },
                "auth": {"type": auth_type},
                "item": [{"name": "Lookup", "request": {"method": "GET", "url": raw}}],
                "variable": [{"key": "baseUrl", "value": "https://provider.test"}],
            }
        ).encode(),
        source_id="examples",
        filename="orders.json",
    )
    assert postman.endpoints[0].path == "/orders/{order_id}"
    assert any(p.name == "order_id" and p.required for p in postman.endpoints[0].parameters)
    spec = build_service_spec_bundle(parsed_results=[postman, openapi], doc_bundle_hash="a" * 64)
    assert [(e.method, e.path) for e in spec.endpoints] == [("GET", "/orders/{order_id}")]
    assert {ev.source_id for ev in spec.endpoints[0].evidence} == {"spec", "examples"}
    assert spec.endpoints[0].auth_scheme_names == ["providerToken"]
    if auth_type == "bearer":
        (scheme,) = spec.auth_schemes
        assert {ev.source_id for ev in scheme.evidence} == {"spec", "examples"}
        assert not any("auth" in c.field_path for c in spec.conflicts)
    else:
        assert any(c.fact_key == "auth_scheme_mismatch" for c in spec.conflicts)


@pytest.mark.parametrize("config_key", ["services.provider.url", "services.other.url"])
def test_header_uses_linked_default_without_assuming_unrelated_config(config_key: str) -> None:
    repo_id = str(uuid.uuid4())
    spec = _make_base_spec(str(uuid.uuid4()))
    endpoint = spec.endpoints[0]
    endpoint.parameters.append(ParameterSpec(name="X-Store-ID", location="header", required=True))
    cap = _make_base_cap(repo_id)
    client = cap.external_http_clients[0]
    client.target_url_or_expr = "{dyn}/v1/payments"
    client.is_dynamic_target = True
    client.target_config_key = config_key
    client.auth_header_hints.append("X-Store-ID")
    cap = cap.model_copy(
        update={
            "config_references": _make_base_cap(
                repo_id,
                config_references=[
                    {
                        "config_key": "services.provider.url",
                        "source_file": "config/services.php",
                        "access_pattern": "env()",
                        "declared_url_default": "https://api.demopay.test/v1",
                        "environment_override": "PROVIDER_URL",
                        "confidence": "documented",
                        "implementation_status": "explicitly_implemented",
                        "evidence": [_code_ev(repo_id)],
                    }
                ],
            ).config_references
        }
    )
    matrix = _match(spec, cap)
    header = next(item for item in matrix.items if item.category == "http_header")
    expected = (
        "already_implemented" if config_key == "services.provider.url" else "partially_implemented"
    )
    assert header.status == expected
    assert (
        next(item for item in matrix.items if item.category == "configuration").status
        != "already_implemented"
    )


def test_status_comparison_is_scoped_to_typed_caller_and_proves_no_success() -> None:
    repo_id = str(uuid.uuid4())
    spec = _make_base_spec(str(uuid.uuid4()))
    cap = _make_base_cap(repo_id, routes=[], responses_and_errors=[])
    client = cap.external_http_clients[0]
    client_path = "src/Service/DemoPayClient.php"
    client.evidence[0].symbol_name = client.caller_symbol
    handler = "App\\Controller\\Checkout::store"
    controller_path = "src/Controller/Checkout.php"
    evidence = {**_code_ev(repo_id, file_path=controller_path), "symbol_name": handler}
    cap = _make_base_cap(
        repo_id,
        routes=[],
        external_http_clients=[client.model_dump()],
        responses_and_errors=[
            {
                "handler_symbol": handler,
                "upstream_client_symbol": client.caller_symbol,
                "status_codes": ["200"],
                "confidence": "documented",
                "implementation_status": "explicitly_implemented",
                "evidence": [evidence],
            },
            {
                "handler_symbol": handler,
                "upstream_client_symbol": "App\\Service\\Other::charge",
                "status_codes": ["201", "422"],
                "confidence": "documented",
                "implementation_status": "explicitly_implemented",
                "evidence": [{**evidence, "file_path": "src/Controller/Unrelated.php"}],
            },
        ],
    )
    matrix = _match(spec, cap)
    response = next(item for item in matrix.items if item.category == "response_handling")
    assert response.status == "partially_implemented"
    assert "compares the upstream status against 200" in response.explanation
    assert {ref.file_path for ref in response.code_evidence} == {client_path, controller_path}
    facts = build_plan_facts(spec, matrix, cap, {client_path, controller_path})
    (scope,) = facts.scope_by_requirement[response.requirement_id]
    assert (scope.file_path, scope.symbol) == (controller_path, handler)


def test_wrong_verb_has_corrective_scope_but_missing_lookup_still_needs_evidence() -> None:
    repo_id = str(uuid.uuid4())
    spec = _make_base_spec(str(uuid.uuid4()))
    spec.endpoints.append(
        spec.endpoints[0].model_copy(
            update={
                "method": "GET",
                "path": "/v1/transactions/{id}",
                "operation_id": "getTransaction",
            }
        )
    )
    cap = _make_base_cap(repo_id, routes=[])
    client = cap.external_http_clients[0]
    client.http_method = "PUT"
    client.bearer_token = True
    client.evidence[0].symbol_name = client.caller_symbol
    client.call_site_id = "a" * 64
    client.receiver_identity = "GuzzleHttp\\Client"
    matrix = _match(spec, cap)
    items = {item.service_spec_fact.fact_key: item for item in matrix.items}
    wrong = items["POST /v1/payments"]
    absent = items["GET /v1/transactions/{id}"]
    assert wrong.status == "conflicting_implementation"
    facts = build_plan_facts(spec, matrix, cap, {"src/Service/DemoPayClient.php"})
    assert not needs_investigation(wrong.requirement_id, facts)
    assert facts.scope_by_requirement[wrong.requirement_id][0].symbol == client.caller_symbol
    assert not facts.scope_by_requirement[absent.requirement_id]
    auth = items["POST /v1/payments auth"]
    assert auth.status == "partially_implemented"
    assert auth.matching_rule_id == "RULE-EPAUTH-WRONG-METHOD"
    plan = compile_reviewed_plan(_draft(), facts)
    step = next(
        s for s in plan.api_integration_steps if wrong.requirement_id in s.target_requirement_ids
    )
    assert auth.requirement_id in step.target_requirement_ids
    assert any(
        "retains the existing configured Bearer" in check for check in step.acceptance_criteria
    )
    assert step.title == "Change existing PUT to POST /v1/payments."
    assert any("Content-Type application/json" in check for check in step.acceptance_criteria)
    assert any("No PUT request" in check for check in step.acceptance_criteria)
    assert plan.plan_review is not None
    step_review = next(
        record for record in plan.plan_review.steps if record.step_id == step.step_id
    )
    verb_check = next(
        check for check in step_review.checks if check.requirement_id == wrong.requirement_id
    )
    verb_check.expected_result = "Check POST."
    step.acceptance_criteria.append("Check POST.")
    with pytest.raises(AIProvenanceError, match="acceptance criteria"):
        validate_plan_review(plan, facts)


def test_endpoint_does_not_authorize_headers_still_under_investigation() -> None:
    repo_id = str(uuid.uuid4())
    spec = _make_base_spec(str(uuid.uuid4()))
    spec.endpoints[0].parameters.append(
        ParameterSpec(name="Idempotency-Key", location="header", required=True)
    )
    cap = _make_base_cap(repo_id, routes=[])
    cap.external_http_clients[0].evidence[0].symbol_name = cap.external_http_clients[
        0
    ].caller_symbol
    cap.coverage.truncated = True
    matrix = _match(spec, cap)
    rows = {item.category: item for item in matrix.items}
    root, header = rows["endpoint"], rows["http_header"]
    assert root.matching_rule_id == "RULE-EP-EXTEND-HEADERS"
    assert header.status == "undetermined"
    facts = build_plan_facts(spec, matrix, cap, {"src/Service/DemoPayClient.php"})
    plan = compile_reviewed_plan(_draft(), facts)
    assert plan.plan_review is not None
    dispositions = {entry.requirement_id: entry for entry in plan.plan_review.dispositions}
    assert dispositions[header.requirement_id].kind == "investigation"
    assert dispositions[header.requirement_id].reason.startswith("POST /v1/payments:")
    assert dispositions[root.requirement_id].kind == "investigation"
    assert header.requirement_id in dispositions[root.requirement_id].reason


def test_postman_example_content_type_is_not_a_second_json_body_requirement() -> None:
    _, openapi = extract_openapi_document(
        b"""
openapi: 3.0.3
info: {title: Orders, version: '1'}
paths:
  /orders:
    post:
      requestBody:
        required: true
        content:
          application/json:
            schema: {type: object}
      responses: {'201': {description: Created}}
""",
        source_id="spec",
        filename="orders.yaml",
    )
    postman = extract_postman_document(
        json.dumps(
            {
                "info": {
                    "name": "Order examples",
                    "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
                },
                "item": [
                    {
                        "name": "Create",
                        "request": {
                            "method": "POST",
                            "url": "https://provider.test/orders",
                            "header": [{"key": "Content-Type", "value": "application/json"}],
                            "body": {"mode": "raw", "raw": '{"reference":"one"}'},
                        },
                    }
                ],
            }
        ).encode(),
        source_id="examples",
        filename="orders.json",
    )
    spec = build_service_spec_bundle(parsed_results=[openapi, postman], doc_bundle_hash="a" * 64)
    (endpoint,) = spec.endpoints
    assert not endpoint.parameters
    assert endpoint.request_body is not None
    assert endpoint.request_body.content_types == ["application/json"]
    assert {ev.source_id for ev in endpoint.evidence} == {"spec", "examples"}


@pytest.mark.parametrize("truncated", [False, True])
def test_status_change_cannot_skip_downstream_provider_requirements(truncated: bool) -> None:
    repo_id = str(uuid.uuid4())
    spec = _make_base_spec(str(uuid.uuid4()))
    spec.endpoints.append(
        spec.endpoints[0].model_copy(
            update={
                "path": "/v1/authorizations",
                "operation_id": "authorize",
            }
        )
    )
    cap = _make_base_cap(repo_id, routes=[], responses_and_errors=[])
    client = cap.external_http_clients[0]
    client.evidence[0].symbol_name = client.caller_symbol
    downstream = client.model_copy(deep=True)
    downstream.http_method = "PUT"
    downstream.target_url_or_expr = "https://api.demopay.test/v1/authorizations"
    downstream.caller_symbol = "App\\Service\\DemoPayClient::authorize"
    downstream.evidence[0].symbol_name = downstream.caller_symbol
    client.call_site_id = "a" * 64
    client.receiver_identity = "GuzzleHttp\\Client"
    downstream.call_site_id = "b" * 64
    downstream.receiver_identity = "GuzzleHttp\\Client"
    cap.external_http_clients.append(downstream)
    controller = "App\\Controller\\Checkout::store"
    owner = "src/Controller/Checkout.php"
    cap = _make_base_cap(
        repo_id,
        routes=[],
        external_http_clients=[client.model_dump(), downstream.model_dump()],
        responses_and_errors=[
            {
                "handler_symbol": controller,
                "upstream_client_symbol": client.caller_symbol,
                "continuation_client_symbol": downstream.caller_symbol,
                "status_codes": ["200"],
                "confidence": "documented",
                "implementation_status": "explicitly_implemented",
                "evidence": [{**_code_ev(repo_id, file_path=owner), "symbol_name": controller}],
            }
        ],
    )
    cap.coverage.truncated = truncated
    matrix = _match(spec, cap)
    facts = build_plan_facts(spec, matrix, cap, {"src/Service/DemoPayClient.php", owner})
    items = {r.service_spec_fact.fact_key: r.requirement_id for r in matrix.items}
    response_id = items["POST /v1/payments responses"]
    downstream_id = items["POST /v1/authorizations"]
    edges = {e.prerequisite_id for e in facts.prerequisites if e.requirement_id == response_id}
    assert downstream_id in edges
    assert items["POST /v1/authorizations responses"] in edges
    plan = compile_reviewed_plan(_draft(), facts)
    assert plan.plan_review is not None
    records = {r.requirement_id: r for r in plan.plan_review.dispositions}
    assert records[downstream_id].kind == "implementation"
    assert records[response_id].kind == "investigation"
    assert "before enabling this success path" in records[response_id].reason
    assert owner in records[response_id].reason and controller in records[response_id].reason


def test_response_proxy_and_nested_payload_require_outcome_checks() -> None:
    repo_id = str(uuid.uuid4())
    spec = _make_base_spec(str(uuid.uuid4()))
    assert spec.endpoints[0].request_body is not None
    spec.endpoints[0].request_body.schemas_by_content_type["application/json"] = {
        "type": "object",
        "required": ["items"],
        "properties": {
            "items": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "required": ["quantity"],
                    "properties": {"quantity": {"type": "integer", "minimum": 1}},
                },
            }
        },
    }
    cap = _make_base_cap(repo_id, routes=[], responses_and_errors=[])
    client = cap.external_http_clients[0]
    client.payload_fields = ["items"]
    client.evidence[0].symbol_name = client.caller_symbol
    controller = "App\\Controller\\Checkout::store"
    owner = "src/Controller/Checkout.php"
    cap = _make_base_cap(
        repo_id,
        routes=[],
        external_http_clients=[client.model_dump()],
        responses_and_errors=[
            {
                "handler_symbol": controller,
                "upstream_client_symbol": client.caller_symbol,
                "confidence": "documented",
                "implementation_status": "explicitly_implemented",
                "evidence": [{**_code_ev(repo_id, file_path=owner), "symbol_name": controller}],
            }
        ],
    )
    matrix = _match(spec, cap)
    facts = build_plan_facts(spec, matrix, cap, {"src/Service/DemoPayClient.php", owner})
    plan = compile_reviewed_plan(_draft(), facts)
    assert plan.plan_review is not None
    proxy = next(s for s in plan.plan_review.steps if any(p.file_path == owner for p in s.scope))
    assert proxy.scope[0].symbol == controller
    assert "provider status reaches the application response" in proxy.checks[0].expected_result
    payload = next(
        s
        for s in plan.plan_review.steps
        if "$.items[].quantity minimum 1" in s.checks[0].expected_result
    )
    assert "before any outbound call" in payload.checks[0].expected_result
    payload.checks[0].expected_result = "Check top-level items."
    with pytest.raises(AIProvenanceError, match="acceptance criteria"):
        validate_plan_review(plan, facts)
