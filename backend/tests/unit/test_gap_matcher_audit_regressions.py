"""Focused regression tests for GapMatrix PHP-to-API evidence matching audit."""

from __future__ import annotations

import uuid

import pytest

from app.schemas.capability_map import CapabilityMap, ComposerPackageRef, PhpAstScannerResult
from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapItem, GapMatrix
from app.services.analysis import ComposerInspectionResult, LaravelAdapter
from app.services.ingestion.markdown_parser import extract_markdown_document
from app.services.ingestion.openapi_parser import extract_openapi_document
from app.services.planning import GapMatcher, validate_gap_matrix_provenance
from app.services.spec import build_service_spec_bundle, enrich_from_markdown_result
from tests.unit.test_phase4_1_gap_matrix import (
    _code_ev,
    _doc_ev,
    _make_base_cap,
    _make_base_spec,
)


def _match(
    spec: ServiceSpec, cap: CapabilityMap, *, rules_version: str = "gap-rules-1.3"
) -> GapMatrix:
    return GapMatcher(rules_version=rules_version).build_gap_matrix(
        service_spec_id=str(uuid.uuid4()),
        service_spec_version=1,
        doc_bundle_hash=spec.doc_bundle_hash,
        spec=spec,
        capability_map_id=str(uuid.uuid4()),
        capability_map_version=1,
        snapshot_hash=cap.snapshot_hash,
        capability_map=cap,
    )


def _assert_provenance(
    matrix: GapMatrix, spec: ServiceSpec, cap: CapabilityMap, doc_ids: set[str]
) -> None:
    validate_gap_matrix_provenance(
        matrix=matrix,
        expected_service_spec_id=matrix.service_spec_id,
        expected_doc_bundle_hash=spec.doc_bundle_hash,
        expected_capability_map_id=matrix.capability_map_id,
        expected_snapshot_hash=cap.snapshot_hash,
        expected_repo_source_id=cap.repo_source_id,
        valid_doc_source_ids=doc_ids,
        capability_map=cap,
    )


def _by_key(matrix: GapMatrix) -> dict[tuple[str, str], GapItem]:
    return {
        (i.service_spec_fact.spec_section, i.service_spec_fact.fact_key): i for i in matrix.items
    }


def test_unspecified_auth_and_unlinked_response_do_not_create_implementation_work() -> None:
    doc_id, repo_id = str(uuid.uuid4()), str(uuid.uuid4())
    spec = _make_base_spec(
        doc_id,
        auth_schemes=[],
        unknown_fields=["auth_schemes"],
        endpoints=[{
            "method": "POST", "path": "/parcels", "confidence": "documented",
            "responses": [{"status_code": "201"}, {"status_code": "422"}],
        }],
    )
    cap = _make_base_cap(repo_id, external_http_clients=[{
        "client_library": "laravel_http", "http_method": "POST",
        "target_url_or_expr": "https://api.demopay.test/v1/parcels",
        "implementation_status": "explicitly_implemented", "confidence": "documented",
        "evidence": [_code_ev(repo_id, file_path="src/ParcelClient.php")],
    }])

    matrix = _match(spec, cap, rules_version="gap-rules-1.11")

    assert not any(item.category == "authentication" for item in matrix.items)
    auth_notice = "The API documentation does not specify an authentication scheme."
    assert auth_notice in matrix.coverage_limitations
    response = next(item for item in matrix.items if item.category == "response_handling")
    assert response.status == "requires_investigation"
    assert response.matching_rule_id == "RULE-RESP-CALLER-UNVERIFIED"
    assert "201, 422" in response.explanation
    _assert_provenance(matrix, spec, cap, {doc_id})


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("POST", "https://audit.example.test/v1/parcels"),
        ("POST", "https://api.demopay.test/v10/parcels"),
        ("POST", "https://api.demopay.test/v1/audit/parcels"),
        ("GET", "https://api.demopay.test/v1/parcels"),
    ],
)
def test_required_header_matches_only_the_documented_operation(method: str, url: str) -> None:
    doc_id, repo_id = str(uuid.uuid4()), str(uuid.uuid4())
    spec = _make_base_spec(
        doc_id,
        endpoints=[
            {
                "method": "POST",
                "path": "/parcels",
                "confidence": "documented",
                "parameters": [{"name": "X-Depot", "location": "header", "required": True}],
            }
        ],
    )
    call = {
        "client_library": "laravel_http",
        "http_method": "POST",
        "target_url_or_expr": "https://api.demopay.test:443/v1/parcels",
        "implementation_status": "explicitly_implemented",
        "confidence": "documented",
        "evidence": [_code_ev(repo_id, file_path="src/ParcelClient.php")],
    }
    cap = _make_base_cap(
        repo_id,
        external_http_clients=[
            call,
            {
                **call,
                "http_method": method,
                "target_url_or_expr": url,
                "auth_header_hints": ["x-depot"],
                "evidence": [_code_ev(repo_id, file_path="src/OtherClient.php")],
            },
        ],
    )
    rows = _by_key(_match(spec, cap))
    assert rows[("endpoints", "POST /parcels")].matching_rule_id == "RULE-EP-EXTEND-HEADERS"
    header_key = "required_headers", "POST /parcels X-Depot"
    assert rows[header_key].status == "missing"
    assert not rows[header_key].matched_capabilities

    cap.external_http_clients[0].auth_header_hints = ["X-Depot"]
    matrix = _match(spec, cap)
    header = _by_key(matrix)[header_key]
    assert header.status == "already_implemented"
    assert {e.file_path for e in header.code_evidence} == {"src/ParcelClient.php"}
    _assert_provenance(matrix, spec, cap, {doc_id})


def test_global_header_requires_evidence_for_each_operation() -> None:
    doc_id, repo_id = str(uuid.uuid4()), str(uuid.uuid4())
    spec = _make_base_spec(
        doc_id,
        required_headers=[{"name": "X-Depot", "location": "header", "required": True}],
        endpoints=[
            {"method": "POST", "path": "/parcels", "confidence": "documented"},
            {"method": "GET", "path": "/parcels", "confidence": "documented"},
        ],
    )
    call = {
        "client_library": "laravel_http",
        "http_method": "POST",
        "target_url_or_expr": "https://api.demopay.test/v1/parcels",
        "auth_header_hints": ["X-Depot"],
        "implementation_status": "explicitly_implemented",
        "confidence": "documented",
        "evidence": [_code_ev(repo_id, file_path="src/ParcelClient.php")],
    }
    cap = _make_base_cap(
        repo_id,
        external_http_clients=[call, {**call, "http_method": "GET", "auth_header_hints": []}],
    )
    header_key = "required_headers", "X-Depot"
    partial = _by_key(_match(spec, cap))[header_key]
    assert partial.status == "partially_implemented"
    assert len(partial.matched_capabilities) == 1
    cap.external_http_clients[1].auth_header_hints = ["X-Depot"]
    assert _by_key(_match(spec, cap))[header_key].status == "already_implemented"


def test_outbound_field_mapping_needs_linked_validation_before_the_call() -> None:
    doc_id, repo_id = str(uuid.uuid4()), str(uuid.uuid4())
    spec = _make_base_spec(doc_id)
    file_path, symbol = "src/PaymentClient.php", "App\\PaymentClient::create"
    call = {
        "client_library": "laravel_http",
        "http_method": "POST",
        "target_url_or_expr": "https://api.demopay.test/v1/payments",
        "caller_symbol": symbol,
        "payload_fields": ["amount", "currency"],
        "implementation_status": "explicitly_implemented",
        "confidence": "documented",
        "evidence": [_code_ev(repo_id, file_path, 20, 22, symbol)],
    }
    validation = {
        "target_symbol": symbol,
        "rules_by_field": {"amount": ["required", "integer"], "currency": ["required", "string"]},
        "implementation_status": "explicitly_implemented",
        "confidence": "documented",
        "evidence": [_code_ev(repo_id, "src/Unrelated.php", 4, 6, symbol)],
    }
    cap = _make_base_cap(repo_id, external_http_clients=[call], validation_rules=[validation])
    request_key = "endpoints.request", "POST /v1/payments request"
    mapped = _by_key(_match(spec, cap))[request_key]
    assert mapped.status == "partially_implemented"
    assert mapped.matching_rule_id == "RULE-REQ-MAPPED-ONLY"
    assert {e.file_path for e in mapped.code_evidence} == {file_path}

    check = cap.validation_rules[0]
    check.evidence[0].file_path = file_path
    check.evidence[0].line_end = 24
    assert _by_key(_match(spec, cap))[request_key].status == "partially_implemented"
    check.evidence[0].line_end = 6
    check.rules_by_field["amount"] = ["required", "string"]
    assert _by_key(_match(spec, cap))[request_key].status == "partially_implemented"
    check.rules_by_field["amount"] = ["required", "integer"]
    matrix = _match(spec, cap)
    assert _by_key(matrix)[request_key].status == "already_implemented"
    _assert_provenance(matrix, spec, cap, {doc_id})


def test_1_incoming_route_does_not_prove_outbound_http_call() -> None:
    """Incoming POST /payment-intents route alone must not satisfy outbound API call."""
    doc_id = str(uuid.uuid4())
    repo_id = str(uuid.uuid4())

    spec = _make_base_spec(
        doc_id,
        endpoints=[
            {
                "operation_id": "createPaymentIntent",
                "method": "POST",
                "path": "/payment-intents",
                "summary": "Create payment intent",
                "auth_scheme_names": ["BearerAuth"],
                "parameters": [],
                "responses": [
                    {"status_code": "201", "is_error": False, "confidence": "documented"}
                ],
                "error_codes": [],
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id, schema_path="paths./payment-intents.post")],
            }
        ],
    )

    cap_inbound_only = _make_base_cap(
        repo_id,
        routes=[
            {
                "method": "POST",
                "path": "/payment-intents",
                "handler_symbol": "App\\Http\\Controllers\\PaymentIntentController::store",
                "middleware": ["auth:sanctum"],
                "auth_guards": ["auth:sanctum"],
                "request_params": ["amount", "currency"],
                "response_statuses": ["201"],
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id, file_path="routes/api.php")],
            }
        ],
        external_http_clients=[],
    )

    matrix_inbound = _match(spec, cap_inbound_only)
    ep_item = _by_key(matrix_inbound)[("endpoints", "POST /payment-intents")]
    assert ep_item.status == "missing"
    assert ep_item.matching_rule_id == "RULE-EP-INCOMING-ROUTE-ONLY"
    response = _by_key(matrix_inbound)[("endpoints.responses", "POST /payment-intents responses")]
    assert response.status == "missing"
    assert response.matching_rule_id == "RULE-RESP-INCOMING-ONLY"
    text = f"{ep_item.explanation} {' '.join(ep_item.uncertainty_notes)}".lower()
    assert "incoming" in text
    assert "outbound" in text
    _assert_provenance(matrix_inbound, spec, cap_inbound_only, {doc_id})

    cap_with_outbound = _make_base_cap(
        repo_id,
        routes=cap_inbound_only.routes,
        external_http_clients=[
            {
                "client_library": "laravel_http",
                "http_method": "POST",
                "target_url_or_expr": "https://api.demopay.test/v1/payment-intents",
                "is_dynamic_target": False,
                "caller_symbol": "App\\Services\\NorthstarClient::createPaymentIntent",
                "auth_header_hints": ["Authorization: Bearer"],
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id, file_path="app/Services/NorthstarClient.php")],
            }
        ],
    )

    matrix_outbound = _match(spec, cap_with_outbound)
    ep_item_out = _by_key(matrix_outbound)[("endpoints", "POST /payment-intents")]
    assert ep_item_out.status == "already_implemented"
    assert ep_item_out.matching_rule_id == "RULE-EP-EXACT-MATCH"


def test_2_outbound_refund_singular_vs_canonical_refunds_plural_mismatch() -> None:
    """Outbound POST /refund vs canonical POST /refunds conflicts even with incoming /refunds."""
    doc_id = str(uuid.uuid4())
    repo_id = str(uuid.uuid4())

    spec = _make_base_spec(
        doc_id,
        endpoints=[
            {
                "operation_id": "createRefund",
                "method": "POST",
                "path": "/refunds",
                "summary": "Create refund",
                "auth_scheme_names": [],
                "parameters": [],
                "responses": [
                    {"status_code": "201", "is_error": False, "confidence": "documented"}
                ],
                "error_codes": [],
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id, schema_path="paths./refunds.post")],
            }
        ],
    )

    cap = _make_base_cap(
        repo_id,
        routes=[
            {
                "method": "POST",
                "path": "/refunds",
                "handler_symbol": "App\\Http\\Controllers\\RefundController::store",
                "middleware": [],
                "auth_guards": [],
                "request_params": [],
                "response_statuses": ["201"],
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id, file_path="routes/api.php")],
            }
        ],
        external_http_clients=[
            {
                "client_library": "laravel_http",
                "http_method": "POST",
                "target_url_or_expr": "https://api.demopay.test/v1/refund",
                "is_dynamic_target": False,
                "caller_symbol": "App\\Services\\NorthstarClient::createRefund",
                "auth_header_hints": ["Authorization: Bearer"],
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id, file_path="app/Services/NorthstarClient.php")],
            }
        ],
    )

    matrix = _match(spec, cap)
    ep_item = _by_key(matrix)[("endpoints", "POST /refunds")]
    assert ep_item.status == "conflicting_implementation"
    assert ep_item.matching_rule_id == "RULE-EP-PATH-MISMATCH"
    text = ep_item.explanation
    assert "/refund" in text
    assert "/refunds" in text
    _assert_provenance(matrix, spec, cap, {doc_id})


def test_3_legacy_markdown_refund_vs_openapi_refunds_normalization() -> None:
    """Legacy Markdown POST /refund merges onto OpenAPI POST /refunds without duplicate item."""
    oa_id = str(uuid.uuid4())
    md_id = str(uuid.uuid4())
    repo_id = str(uuid.uuid4())

    oa_yaml = b"""
openapi: 3.0.3
info:
  title: Northstar Payments
  version: "2.0.0"
servers:
  - url: https://api.northstar.test
paths:
  /refunds:
    post:
      operationId: createRefund
      summary: Create refund (canonical)
      responses:
        "201":
          description: Created
"""
    md_bytes = b"""# Legacy Integration Notes

## Endpoints

### POST /refund

Legacy singular refund endpoint.
"""
    _, oa_payload = extract_openapi_document(oa_yaml, source_id=oa_id, filename="openapi.yaml")
    md_payload = enrich_from_markdown_result(
        extract_markdown_document(md_bytes, filename="legacy-notes.md"),
        source_id=md_id,
        filename="legacy-notes.md",
        origin_kind="upload",
    )

    spec = build_service_spec_bundle(
        parsed_results=[oa_payload, md_payload],
        doc_bundle_hash="e" * 64,
    )
    assert len(spec.endpoints) == 1
    assert spec.endpoints[0].path == "/refunds"
    assert len(spec.endpoints[0].evidence) >= 2
    assert any(
        c.field_path == "endpoints[POST /refunds]"
        and c.resolution_status == "primary_retained_with_alternatives"
        and "/refund" in c.summary
        and "POST /refund" in c.competing_values
        for c in spec.conflicts
    )

    cap = _make_base_cap(
        repo_id,
        routes=[],
        external_http_clients=[
            {
                "client_library": "laravel_http",
                "http_method": "POST",
                "target_url_or_expr": "https://api.northstar.test/refund",
                "is_dynamic_target": False,
                "caller_symbol": "App\\Services\\NorthstarClient::refund",
                "auth_header_hints": [],
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id, file_path="app/Services/NorthstarClient.php")],
            }
        ],
    )
    matrix = _match(spec, cap)
    ep_items = [i for i in matrix.items if i.service_spec_fact.spec_section == "endpoints"]
    assert len(ep_items) == 1
    assert ep_items[0].status == "conflicting_implementation"
    assert ep_items[0].matching_rule_id == "RULE-EP-PATH-MISMATCH"
    assert any("/refund" in note for note in ep_items[0].uncertainty_notes)


def test_4_incoming_sanctum_vs_outbound_bearer_oauth2_and_apikey() -> None:
    """Incoming auth:sanctum never satisfies outbound Bearer/OAuth2 or causes ApiKey conflict."""
    doc_id = str(uuid.uuid4())
    repo_id = str(uuid.uuid4())

    spec = _make_base_spec(
        doc_id,
        auth_schemes=[
            {
                "name": "BearerAuth",
                "scheme_type": "http",
                "location": "header",
                "header_or_param_name": "Authorization",
                "scheme": "bearer",
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id, schema_path="components.securitySchemes.BearerAuth")],
            },
            {
                "name": "NorthstarOAuth",
                "scheme_type": "oauth2",
                "location": "header",
                "header_or_param_name": "Authorization",
                "confidence": "documented",
                "evidence": [
                    _doc_ev(doc_id, schema_path="components.securitySchemes.NorthstarOAuth")
                ],
            },
            {
                "name": "ApiKeyAuth",
                "scheme_type": "apiKey",
                "location": "header",
                "header_or_param_name": "X-API-Key",
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id, schema_path="components.securitySchemes.ApiKeyAuth")],
            },
        ],
    )

    cap = _make_base_cap(
        repo_id,
        external_http_clients=[],
        auth_and_middleware=[
            {
                "kind": "custom",
                "name": "auth:sanctum",
                "header_or_mechanism": "Authorization: Bearer",
                "enforcement_scope": "routes/api.php",
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id, file_path="routes/api.php")],
            },
            {
                "kind": "bearer",
                "name": "auth:sanctum",
                "header_or_mechanism": "Authorization: Bearer",
                "enforcement_scope": "routes/api.php",
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id, file_path="routes/api.php")],
            },
        ],
    )

    matrix = _match(spec, cap)
    by_k = _by_key(matrix)
    assert by_k[("auth_schemes", "BearerAuth")].status == "missing"
    assert by_k[("auth_schemes", "NorthstarOAuth")].status == "missing"
    assert by_k[("auth_schemes", "ApiKeyAuth")].status == "missing"
    assert by_k[("auth_schemes", "ApiKeyAuth")].matching_rule_id != "RULE-AUTH-MISMATCH"

    ep_auth = by_k[("endpoints.auth", "POST /v1/payments auth")]
    assert ep_auth.status == "requires_investigation"
    assert ep_auth.matching_rule_id == "RULE-EPAUTH-INCOMING-ONLY"


def test_5_webhook_hmac_does_not_satisfy_apikey_or_oauth2() -> None:
    """Webhook HMAC-SHA256 verification only satisfies hmac schemes, never apiKey or oauth2."""
    doc_id = str(uuid.uuid4())
    repo_id = str(uuid.uuid4())

    spec = _make_base_spec(
        doc_id,
        auth_schemes=[
            {
                "name": "ApiKeyAuth",
                "scheme_type": "apiKey",
                "location": "header",
                "header_or_param_name": "X-API-Key",
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id, schema_path="components.securitySchemes.ApiKeyAuth")],
            },
            {
                "name": "NorthstarOAuth",
                "scheme_type": "oauth2",
                "location": "header",
                "header_or_param_name": "Authorization",
                "confidence": "documented",
                "evidence": [
                    _doc_ev(doc_id, schema_path="components.securitySchemes.NorthstarOAuth")
                ],
            },
            {
                "name": "WebhookSignature",
                "scheme_type": "hmac",
                "location": "header",
                "header_or_param_name": "X-Northstar-Signature",
                "confidence": "documented",
                "evidence": [
                    _doc_ev(doc_id, schema_path="components.securitySchemes.WebhookSignature")
                ],
            },
        ],
    )

    cap = _make_base_cap(
        repo_id,
        external_http_clients=[],
        auth_and_middleware=[
            {
                "kind": "hmac",
                "name": "VerifyNorthstarWebhook",
                "header_or_mechanism": "X-Northstar-Signature",
                "enforcement_scope": "app/Http/Middleware/VerifyNorthstarWebhook.php",
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [
                    _code_ev(repo_id, file_path="app/Http/Middleware/VerifyNorthstarWebhook.php")
                ],
            }
        ],
    )

    matrix = _match(spec, cap)
    by_k = _by_key(matrix)
    assert by_k[("auth_schemes", "ApiKeyAuth")].status == "missing"
    assert by_k[("auth_schemes", "NorthstarOAuth")].status == "missing"
    assert by_k[("auth_schemes", "WebhookSignature")].status == "already_implemented"


def test_6_idempotency_key_extraction_and_transmission_only_classification() -> None:
    """LaravelAdapter extracts Idempotency-Key and GapMatcher marks transmission-only as partial."""
    repo_id = str(uuid.uuid4())
    doc_id = str(uuid.uuid4())

    ast = PhpAstScannerResult.model_validate(
        {
            "ast_schema_version": "1.0",
            "php_runtime_version": "8.3.37",
            "nikic_version": "5.10.0",
            "target_php_version": "8.2",
            "scanned_files_count": 1,
            "total_records_count": 2,
            "files": [
                {
                    "relative_path": "app/Services/NorthstarClient.php",
                    "line_count": 20,
                    "namespace": "App\\Services",
                    "use_imports": [
                        {
                            "fqn": "Illuminate\\Support\\Facades\\Http",
                            "alias": "Http",
                            "kind": "normal",
                            "line_start": 3,
                            "line_end": 3,
                        }
                    ],
                    "method_calls": [
                        {
                            "object_expr": (
                                "Http::withToken(config('services.northstar.token'))"
                                "->withHeaders(['Idempotency-Key' => $idempotencyKey])"
                            ),
                            "method_name": "post",
                            "arg_count": 2,
                            "first_str_arg": "/payment-intents",
                            "symbol_name": "App\\Services\\NorthstarClient::createPayment",
                            "excerpt": (
                                "Http::withToken(...)->withHeaders(['Idempotency-Key' => "
                                "$idempotencyKey])->post(...)"
                            ),
                            "line_start": 10,
                            "line_end": 12,
                        }
                    ],
                }
            ],
        }
    )
    composer = ComposerInspectionResult(
        declared_php_constraint="^8.2",
        parser_target_version="8.2",
        resolution_status="exact",
        limitation_note=None,
        packages=[
            ComposerPackageRef(
                name="laravel/framework", version_constraint="^11.0", section="require"
            )
        ],
    )
    cap = LaravelAdapter().build_capability_map(
        repo_source_id=repo_id,
        snapshot_hash="d" * 64,
        total_files_in_archive=1,
        excluded_files_count=0,
        ast_result=ast,
        composer=composer,
    )

    assert len(cap.external_http_clients) == 1
    hints = cap.external_http_clients[0].auth_header_hints
    assert "Authorization" in hints
    assert "Idempotency-Key" in hints

    spec = _make_base_spec(
        doc_id,
        required_headers=[
            {
                "name": "Idempotency-Key",
                "location": "header",
                "required": True,
                "confidence": "documented",
            }
        ],
        endpoints=[
            {
                "operation_id": "createPayment",
                "method": "POST",
                "path": "/payment-intents",
                "summary": "Create payment",
                "auth_scheme_names": [],
                "parameters": [
                    {
                        "name": "Idempotency-Key",
                        "location": "header",
                        "required": True,
                        "confidence": "documented",
                    }
                ],
                "responses": [
                    {"status_code": "201", "is_error": False, "confidence": "documented"}
                ],
                "error_codes": [],
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id, schema_path="paths./payment-intents.post")],
            }
        ],
    )

    matrix = _match(spec, cap)
    hdr_item = next(
        i
        for i in matrix.items
        if i.service_spec_fact.spec_section == "required_headers"
        and "Idempotency-Key" in i.service_spec_fact.fact_key
    )
    assert hdr_item.status == "partially_implemented"
    assert hdr_item.matching_rule_id == "RULE-HDR-TRANSMIT-ONLY"
    text = f"{hdr_item.explanation} {' '.join(hdr_item.uncertainty_notes)}".lower()
    assert "generation" in text or "deduplication" in text


def test_7_dynamic_config_base_url_with_sandbox_fallback_is_partial() -> None:
    """Dynamic config('services.northstar.base_url') with sandbox fallback is partial."""
    doc_id = str(uuid.uuid4())
    repo_id = str(uuid.uuid4())

    spec = _make_base_spec(
        doc_id,
        base_urls=[
            {
                "url": "https://api.northstar.test/v1",
                "description": "Production",
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id, schema_path="servers[0]")],
            }
        ],
    )
    cap = _make_base_cap(
        repo_id,
        external_http_clients=[
            {
                "client_library": "laravel_http",
                "http_method": "POST",
                "target_url_or_expr": "config('services.northstar.base_url', 'https://api.northstar.test/v1')",
                "is_dynamic_target": True,
                "caller_symbol": "App\\Services\\NorthstarClient::charge",
                "auth_header_hints": [],
                "implementation_status": "explicitly_implemented",
                "confidence": "inferred",
                "evidence": [_code_ev(repo_id, file_path="app/Services/NorthstarClient.php")],
            }
        ],
        config_references=[
            {
                "config_key": "services.northstar.base_url",
                "source_file": "config/services.php",
                "access_pattern": "config()",
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id, file_path="config/services.php")],
            }
        ],
    )

    matrix = _match(spec, cap)
    url_item = _by_key(matrix)[("base_urls", "https://api.northstar.test/v1")]
    assert url_item.status == "partially_implemented"
    assert url_item.matching_rule_id == "RULE-CFG-KEY-ONLY"
    _assert_provenance(matrix, spec, cap, {doc_id})


def test_8_name_similarity_alone_never_marks_already_implemented() -> None:
    """Controller/method name similarity alone triggers RULE-EP-NAME-ONLY-GUARD."""
    doc_id = str(uuid.uuid4())
    repo_id = str(uuid.uuid4())

    spec = _make_base_spec(doc_id)
    cap = _make_base_cap(
        repo_id,
        routes=[],
        external_http_clients=[],
        controllers=[
            {
                "class_fqn": "App\\Services\\PaymentsHelper",
                "file_path": "app/Services/PaymentsHelper.php",
                "methods": [
                    {
                        "name": "createPayment",
                        "visibility": "public",
                        "line_start": 12,
                        "line_end": 30,
                    }
                ],
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id, file_path="app/Services/PaymentsHelper.php")],
            }
        ],
    )

    matrix = _match(spec, cap)
    ep_item = _by_key(matrix)[("endpoints", "POST /v1/payments")]
    assert ep_item.status == "requires_investigation"
    assert ep_item.matching_rule_id == "RULE-EP-NAME-ONLY-GUARD"


def test_9_uncertainty_and_coverage_limits_preserved() -> None:
    """Truncated analysis, dynamic constructs, and doc conflicts are preserved faithfully."""
    doc_id = str(uuid.uuid4())
    repo_id = str(uuid.uuid4())

    spec_with_conflict = _make_base_spec(
        doc_id,
        conflicts=[
            {
                "fact_key": "auth_schemes[BearerAuth]",
                "field_path": "auth_schemes[BearerAuth]",
                "summary": "Conflicting auth schemes documented",
                "primary_value": "Bearer",
                "competing_values": ["X-API-Key"],
                "resolution_status": "unresolved_conflict",
                "resolution_reason": "Conflicting auth schemes documented",
            }
        ],
    )

    cap_truncated = _make_base_cap(
        repo_id,
        routes=[],
        external_http_clients=[],
        coverage={
            "total_files_in_archive": 250,
            "analyzed_php_files": 50,
            "excluded_files_count": 200,
            "truncated": True,
            "syntax_error_files": [
                {"file_path": "app/Broken.php", "reason": "Syntax error", "line_start": 12}
            ],
            "version_mismatch_files": [],
            "unresolved_dynamic_constructs": [
                {
                    "file_path": "app/DynamicClient.php",
                    "line": 42,
                    "kind": "dynamic_url",
                    "reason": "Dynamic URL expression",
                }
            ],
            "limitations": ["Archive truncated at file cap"],
        },
    )

    matrix_trunc = _match(spec_with_conflict, cap_truncated)
    by_trunc = _by_key(matrix_trunc)
    assert by_trunc[("endpoints", "POST /v1/payments")].status == "undetermined"
    assert (
        by_trunc[("endpoints", "POST /v1/payments")].matching_rule_id
        == "RULE-COVERAGE-UNDETERMINED"
    )

    auth_item = by_trunc[("auth_schemes", "BearerAuth")]
    assert auth_item.status == "conflicting_implementation"
    assert auth_item.matching_rule_id == "RULE-AUTH-DOC-CONFLICT"

    cap_dyn = _make_base_cap(
        repo_id,
        routes=[],
        external_http_clients=[],
        coverage={
            "total_files_in_archive": 10,
            "analyzed_php_files": 9,
            "excluded_files_count": 0,
            "truncated": False,
            "syntax_error_files": [],
            "version_mismatch_files": [],
            "unresolved_dynamic_constructs": [
                {
                    "file_path": "app/DynamicClient.php",
                    "line": 42,
                    "kind": "dynamic_url",
                    "reason": "Dynamic URL expression",
                }
            ],
            "limitations": [],
        },
    )
    matrix_dyn = _match(_make_base_spec(doc_id), cap_dyn)
    ep_dyn = _by_key(matrix_dyn)[("endpoints", "POST /v1/payments")]
    assert ep_dyn.status == "requires_investigation"
    assert ep_dyn.matching_rule_id == "RULE-COVERAGE-INVESTIGATE"


def test_base_url_does_not_match_a_host_or_path_prefix_collision() -> None:
    doc_id = str(uuid.uuid4())
    repo_id = str(uuid.uuid4())
    url = "https://api.example.test/v1"
    spec = _make_base_spec(
        doc_id,
        base_urls=[{"url": url, "evidence": [_doc_ev(doc_id, schema_path="servers[0]")]}],
    )
    call = {
        "client_library": "laravel_http",
        "http_method": "POST",
        "implementation_status": "explicitly_implemented",
        "confidence": "documented",
        "evidence": [_code_ev(repo_id)],
    }
    cap = _make_base_cap(
        repo_id,
        external_http_clients=[
            {**call, "target_url_or_expr": "https://api.example.test.evil/v1/payments"},
            {**call, "target_url_or_expr": "https://api.example.test/v10/payments"},
            {**call, "target_url_or_expr": "https://api.example.test/search?q=" + url},
        ],
        config_references=[
            {
                "config_key": "services.unrelated.url",
                "source_file": "config/services.php",
                "access_pattern": "config()",
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id, file_path="config/services.php")],
            }
        ],
    )
    item = _by_key(_match(spec, cap))[("base_urls", url)]
    assert item.status == "missing"
    assert item.code_evidence == []
    cap.external_http_clients[0].target_url_or_expr = "https://api.example.test:443/v1/payments"
    assert _by_key(_match(spec, cap))[("base_urls", url)].status == "already_implemented"

    cap.external_http_clients[0].target_url_or_expr = "{dyn}/v1/payments"
    cap.external_http_clients[0].is_dynamic_target = True
    cap.external_http_clients[0].target_config_key = "services.provider.url"
    cap.config_references[0].declared_url_default = url
    cap.config_references[0].environment_override = "UNRELATED_URL"
    item = _by_key(_match(spec, cap))[("base_urls", url)]
    assert item.status == "partially_implemented"
    assert not any(e.file_path == "config/services.php" for e in item.code_evidence)


def test_openapi_error_status_media_type_and_schema_remain_distinct() -> None:
    doc_id = str(uuid.uuid4())
    repo_id = str(uuid.uuid4())
    _, parsed = extract_openapi_document(
        b"""
openapi: 3.0.3
info: {title: Example, version: "1"}
paths:
  /widgets:
    get:
      responses:
        '400': {description: Invalid request}
        '401':
          description: Unauthorized
          content:
            application/json:
              schema:
                type: object
                required: [message]
                properties:
                  message: {type: string}
        '404':
          description: Not found
          content:
            application/json: {}
""",
        source_id=doc_id,
        filename="openapi.yaml",
    )
    spec = build_service_spec_bundle(parsed_results=[parsed], doc_bundle_hash="e" * 64)
    assert spec.error_formats == []
    cap = _make_base_cap(
        repo_id,
        routes=[
            {
                "method": "GET",
                "path": "/widgets",
                "response_statuses": ["400", "401", "404"],
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id)],
            }
        ],
    )
    by_key = _by_key(_match(spec, cap))
    status = by_key[("endpoints.responses", "GET /widgets responses")]
    assert status.service_spec_fact.details_json["status_codes"] == ["400", "401", "404"]
    assert "format unspecified for HTTP 400." in status.explanation
    assert "schema unspecified for HTTP 404." in status.explanation
    (body,) = [item for item in by_key.values() if item.category == "error_handling"]
    assert body.service_spec_fact.fact_key == "GET /widgets 401 application/json"
    assert body.service_spec_fact.details_json["schema"]["required"] == ["message"]
    assert body.status == "requires_investigation"
