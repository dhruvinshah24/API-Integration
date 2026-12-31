"""Unit tests for Phase 4.1 deterministic requirement extraction, GapMatcher, and provenance."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

import pytest

from app.core.errors import ValidationDomainError
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import EvidenceRef, ServiceSpec
from app.schemas.planning import GapItem
from app.services.planning import (
    GapMatcher,
    build_capability_index,
    extract_canonical_requirements,
    validate_gap_matrix_provenance,
)


def _doc_ev(
    source_id: str, filename: str = "openapi.yaml", schema_path: str = "paths./v1/pay"
) -> dict[str, object]:
    return {
        "source_id": source_id,
        "filename": filename,
        "format": "openapi_yaml",
        "schema_path": schema_path,
        "confidence": "documented",
    }


def _code_ev(
    repo_source_id: str,
    file_path: str = "src/Controller/PayController.php",
    line_start: int = 10,
    line_end: int = 24,
    symbol: str = "App\\Controller\\PayController::store",
) -> dict[str, object]:
    return {
        "repo_source_id": repo_source_id,
        "file_path": file_path,
        "line_start": line_start,
        "line_end": line_end,
        "symbol_name": symbol,
        "extraction_method": "php_ast",
        "confidence": "documented",
        "excerpt": "$router->post('/v1/payments', ...);",
    }


def _make_base_spec(doc_id: str, **overrides: object) -> ServiceSpec:
    payload: dict[str, object] = {
        "schema_version": "1.0",
        "title": "DemoPay API",
        "api_version": "1.0.0",
        "doc_bundle_hash": "a" * 64,
        "base_urls": [
            {
                "url": "https://api.demopay.test/v1",
                "description": "Primary",
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id, schema_path="servers[0]")],
            }
        ],
        "auth_schemes": [
            {
                "name": "BearerAuth",
                "scheme_type": "http",
                "location": "header",
                "header_or_param_name": "Authorization",
                "scheme": "bearer",
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id, schema_path="components.securitySchemes.BearerAuth")],
            }
        ],
        "endpoints": [
            {
                "operation_id": "createPayment",
                "method": "POST",
                "path": "/v1/payments",
                "summary": "Create payment",
                "auth_scheme_names": ["BearerAuth"],
                "parameters": [],
                "request_body": {
                    "required": True,
                    "content_types": ["application/json"],
                    "schemas_by_content_type": {
                        "application/json": {
                            "type": "object",
                            "required": ["amount", "currency"],
                            "properties": {
                                "amount": {"type": "integer"},
                                "currency": {"type": "string"},
                            },
                        }
                    },
                    "confidence": "documented",
                },
                "responses": [
                    {
                        "status_code": "201",
                        "description": "Created",
                        "content_types": ["application/json"],
                        "is_error": False,
                        "confidence": "documented",
                    }
                ],
                "error_codes": ["422"],
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id, schema_path="paths./v1/payments.post")],
            }
        ],
    }
    payload.update(overrides)
    return ServiceSpec.model_validate(payload)


def _make_base_cap(repo_id: str, **overrides: object) -> CapabilityMap:
    payload: dict[str, object] = {
        "schema_version": "1.0",
        "repo_source_id": repo_id,
        "snapshot_hash": "b" * 64,
        "framework_detection": {"primary_framework": "laravel"},
        "coverage": {
            "total_files_in_archive": 8,
            "analyzed_php_files": 8,
            "excluded_files_count": 0,
            "truncated": False,
            "syntax_error_files": [],
            "version_mismatch_files": [],
            "unresolved_dynamic_constructs": [],
            "limitations": [],
        },
        "routes": [
            {
                "method": "POST",
                "path": "/v1/payments",
                "handler_symbol": "App\\Controller\\PayController::store",
                "middleware": ["auth:sanctum"],
                "auth_guards": ["auth:sanctum"],
                "request_params": ["amount", "currency"],
                "response_statuses": ["201", "422"],
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id)],
            }
        ],
        "controllers": [
            {
                "class_fqn": "App\\Controller\\PayController",
                "file_path": "src/Controller/PayController.php",
                "methods": [
                    {
                        "name": "store",
                        "visibility": "public",
                        "line_start": 10,
                        "line_end": 24,
                    }
                ],
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id)],
            }
        ],
        "external_http_clients": [
            {
                "client_library": "laravel_http",
                "http_method": "POST",
                "target_url_or_expr": "https://api.demopay.test/v1/payments",
                "is_dynamic_target": False,
                "caller_symbol": "App\\Service\\DemoPayClient::charge",
                "auth_header_hints": ["Authorization: Bearer"],
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id, file_path="src/Service/DemoPayClient.php")],
            }
        ],
        "auth_and_middleware": [
            {
                "kind": "bearer",
                "name": "auth:sanctum",
                "header_or_mechanism": "Authorization: Bearer",
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id, file_path="routes/api.php")],
            }
        ],
        "validation_rules": [
            {
                "target_symbol": "App\\Controller\\PayController::store",
                "rules_by_field": {"amount": ["required", "integer"], "currency": ["required"]},
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id)],
            }
        ],
        "responses_and_errors": [
            {
                "handler_symbol": "App\\Controller\\PayController::store",
                "status_codes": ["201", "422"],
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id)],
            }
        ],
    }
    payload.update(overrides)
    return CapabilityMap.model_validate(payload)


def _by_section(matrix_items: Sequence[GapItem], spec_section: str) -> GapItem:
    return next(
        item for item in matrix_items if item.service_spec_fact.spec_section == spec_section
    )


def test_exact_match_determinism_and_stable_fingerprints() -> None:
    doc_id = str(uuid.uuid4())
    repo_id = str(uuid.uuid4())
    spec_id = str(uuid.uuid4())
    cap_id = str(uuid.uuid4())
    spec = _make_base_spec(doc_id)
    cap = _make_base_cap(repo_id)

    matcher = GapMatcher()
    m1 = matcher.build_gap_matrix(
        service_spec_id=spec_id,
        service_spec_version=1,
        doc_bundle_hash="a" * 64,
        spec=spec,
        capability_map_id=cap_id,
        capability_map_version=1,
        snapshot_hash="b" * 64,
        capability_map=cap,
    )
    # Reverse evidence ordering on endpoint to verify ID & fingerprint invariance
    spec_reordered = _make_base_spec(
        doc_id,
        endpoints=[
            spec.endpoints[0].model_copy(
                update={
                    "evidence": [
                        EvidenceRef.model_validate(
                            _doc_ev(doc_id, schema_path="paths./v1/payments.post#2")
                        ),
                        EvidenceRef.model_validate(
                            _doc_ev(doc_id, schema_path="paths./v1/payments.post")
                        ),
                    ]
                }
            )
        ],
    )
    m2 = matcher.build_gap_matrix(
        service_spec_id=spec_id,
        service_spec_version=1,
        doc_bundle_hash="a" * 64,
        spec=spec_reordered,
        capability_map_id=cap_id,
        capability_map_version=1,
        snapshot_hash="b" * 64,
        capability_map=cap,
    )

    assert _by_section(m1.items, "endpoints").status == "already_implemented"
    # The fixture only maps fields and response statuses on an incoming controller.
    for section in ("endpoints.request", "endpoints.responses"):
        item = _by_section(m1.items, section)
        assert item.status == "partially_implemented"
        assert {ref.capability_section for ref in item.matched_capabilities} == {
            "external_http_clients"
        }
    assert _by_section(m1.items, "auth_schemes").status == "already_implemented"
    assert _by_section(m1.items, "endpoints.auth").status == "already_implemented"
    assert _by_section(m1.items, "base_urls").status == "already_implemented"
    assert [i.requirement_id for i in m1.items] == [i.requirement_id for i in m2.items]
    assert m1.input_fingerprint == m2.input_fingerprint
    assert m1.summary.total_requirements == len(m1.items)


def test_wrong_outbound_method_and_local_only_request_response() -> None:
    doc_id = str(uuid.uuid4())
    repo_id = str(uuid.uuid4())
    spec = _make_base_spec(
        doc_id,
        endpoints=[
            # 1. Code implements GET /v1/payments instead of DELETE /v1/payments
            {
                "method": "DELETE",
                "path": "/v1/payments",
                "parameters": [],
                "responses": [{"status_code": "204", "confidence": "documented"}],
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id)],
            },
            # 2. Similar path `/v1/payment-methods` must NOT match `/v1/payments`
            {
                "method": "GET",
                "path": "/v1/payment-methods",
                "parameters": [],
                "responses": [{"status_code": "200", "confidence": "documented"}],
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id)],
            },
            # 3. POST /v1/orders with partial validation & mismatched 201 vs 200 status
            {
                "method": "POST",
                "path": "/v1/orders",
                "request_body": {
                    "required": True,
                    "content_types": ["application/json"],
                    "schemas_by_content_type": {
                        "application/json": {
                            "type": "object",
                            "required": ["amount", "currency"],
                            "properties": {
                                "amount": {"type": "integer"},
                                "currency": {"type": "string"},
                            },
                        }
                    },
                    "confidence": "documented",
                },
                "responses": [{"status_code": "201", "confidence": "documented"}],
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id)],
            },
        ],
    )
    cap = _make_base_cap(
        repo_id,
        routes=[
            {
                "method": "GET",
                "path": "/v1/payments",
                "handler_symbol": "App\\Controller\\PayController::index",
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id)],
            },
            {
                "method": "POST",
                "path": "/v1/orders",
                "handler_symbol": "App\\Controller\\OrderController::store",
                "request_params": ["amount"],
                "response_statuses": ["200"],
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id, symbol="App\\Controller\\OrderController::store")],
            },
        ],
        external_http_clients=[
            {
                "client_library": "laravel_http",
                "http_method": "GET",
                "target_url_or_expr": "https://api.demopay.test/v1/payments",
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id)],
            }
        ],
    )

    matrix = GapMatcher().build_gap_matrix(
        service_spec_id=str(uuid.uuid4()),
        service_spec_version=1,
        doc_bundle_hash="a" * 64,
        spec=spec,
        capability_map_id=str(uuid.uuid4()),
        capability_map_version=1,
        snapshot_hash="b" * 64,
        capability_map=cap,
    )
    by_key = {
        (i.service_spec_fact.spec_section, i.service_spec_fact.fact_key): i for i in matrix.items
    }

    assert by_key[("endpoints", "DELETE /v1/payments")].status == "conflicting_implementation"
    assert by_key[("endpoints", "DELETE /v1/payments")].matching_rule_id == "RULE-EP-WRONG-METHOD"
    assert by_key[("endpoints", "GET /v1/payment-methods")].status == "missing"
    assert by_key[("endpoints", "POST /v1/orders")].status == "missing"
    assert (
        by_key[("endpoints", "POST /v1/orders")].matching_rule_id == "RULE-EP-INCOMING-ROUTE-ONLY"
    )
    assert by_key[("endpoints.request", "POST /v1/orders request")].status == "missing"
    assert by_key[("endpoints.responses", "POST /v1/orders responses")].status == "missing"


def test_auth_missing_stub_controller_dynamic_route_incomplete_coverage_and_conflicts() -> None:
    doc_id = str(uuid.uuid4())
    repo_id = str(uuid.uuid4())
    spec = _make_base_spec(
        doc_id,
        conflicts=[
            {
                "field_path": "auth_schemes",
                "fact_key": "auth_scheme_mismatch",
                "summary": "BearerAuth in OpenAPI conflicts with ApiKey in Markdown",
                "primary_value": "BearerAuth",
                "competing_values": ["ApiKey"],
                "resolution_status": "unresolved_conflict",
                "evidence": [_doc_ev(doc_id)],
            }
        ],
        endpoints=[
            # Matches dynamic route -> requires_investigation
            {
                "method": "POST",
                "path": "/v1/refunds",
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id)],
            },
            # Stub controller named InvoicesController with empty body -> requires_investigation
            {
                "operation_id": "createInvoices",
                "method": "POST",
                "path": "/v1/invoices",
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id)],
            },
            # Truly missing endpoint under truncated coverage -> undetermined
            {
                "method": "GET",
                "path": "/v1/settlements",
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id)],
            },
        ],
    )
    cap_stub_dyn = _make_base_cap(
        repo_id,
        routes=[
            {
                "method": "POST",
                "path": "/v1/{$entity}",
                "is_dynamic_path": True,
                "implementation_status": "inferred",
                "confidence": "inferred",
                "evidence": [_code_ev(repo_id)],
            }
        ],
        controllers=[
            {
                "class_fqn": "App\\Controller\\InvoicesController",
                "file_path": "src/Controller/InvoicesController.php",
                "methods": [],
                "implementation_status": "partially_implemented",
                "confidence": "inferred",
                "evidence": [_code_ev(repo_id, file_path="src/Controller/InvoicesController.php")],
            }
        ],
        auth_and_middleware=[],
        external_http_clients=[],
    )
    # Match against clean coverage first (dynamic route, stub controller guard, auth conflict)
    m_clean = GapMatcher().build_gap_matrix(
        service_spec_id=str(uuid.uuid4()),
        service_spec_version=1,
        doc_bundle_hash="a" * 64,
        spec=spec,
        capability_map_id=str(uuid.uuid4()),
        capability_map_version=1,
        snapshot_hash="b" * 64,
        capability_map=cap_stub_dyn,
    )
    clean_by_key = {
        (i.service_spec_fact.spec_section, i.service_spec_fact.fact_key): i for i in m_clean.items
    }
    assert clean_by_key[("auth_schemes", "BearerAuth")].status == "conflicting_implementation"
    assert clean_by_key[("endpoints", "POST /v1/invoices")].status == "requires_investigation"
    assert (
        clean_by_key[("endpoints", "POST /v1/invoices")].matching_rule_id
        == "RULE-EP-NAME-ONLY-GUARD"
    )
    assert clean_by_key[("endpoints", "GET /v1/settlements")].status == "missing"

    # Now mark coverage truncated + check that absent endpoints & missing auth become undetermined
    spec_no_conflict = _make_base_spec(doc_id)
    cap_trunc = _make_base_cap(
        repo_id,
        routes=[],
        controllers=[],
        external_http_clients=[],
        auth_and_middleware=[],
        validation_rules=[],
        responses_and_errors=[],
        coverage={
            "total_files_in_archive": 100,
            "analyzed_php_files": 4,
            "excluded_files_count": 0,
            "truncated": True,
            "syntax_error_files": [{"file_path": "routes/api.php", "reason": "Syntax error"}],
            "version_mismatch_files": [],
            "unresolved_dynamic_constructs": [],
            "limitations": [],
        },
    )
    # Dynamic route explicit match test: non-empty dynamic route
    cap_dyn_match = _make_base_cap(
        repo_id,
        routes=[
            {
                "method": "POST",
                "path": "/v1/payments",
                "is_dynamic_path": True,
                "implementation_status": "inferred",
                "confidence": "inferred",
                "evidence": [_code_ev(repo_id)],
            }
        ],
    )
    m_dyn = GapMatcher().build_gap_matrix(
        service_spec_id=str(uuid.uuid4()),
        service_spec_version=1,
        doc_bundle_hash="a" * 64,
        spec=spec_no_conflict,
        capability_map_id=str(uuid.uuid4()),
        capability_map_version=1,
        snapshot_hash="b" * 64,
        capability_map=cap_dyn_match,
    )
    assert _by_section(m_dyn.items, "endpoints").status == "requires_investigation"

    m_trunc = GapMatcher().build_gap_matrix(
        service_spec_id=str(uuid.uuid4()),
        service_spec_version=1,
        doc_bundle_hash="a" * 64,
        spec=spec_no_conflict,
        capability_map_id=str(uuid.uuid4()),
        capability_map_version=1,
        snapshot_hash="b" * 64,
        capability_map=cap_trunc,
    )
    assert _by_section(m_trunc.items, "endpoints").status == "undetermined"
    assert _by_section(m_trunc.items, "auth_schemes").status == "undetermined"

    # Missing auth on clean non-conflicting repo classifies cleanly as missing
    cap_no_auth = _make_base_cap(
        repo_id,
        routes=[
            {
                "method": "POST",
                "path": "/v1/payments",
                "handler_symbol": "App\\Controller\\PayController::store",
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id)],
            }
        ],
        auth_and_middleware=[],
        external_http_clients=[],
    )
    m_no_auth = GapMatcher().build_gap_matrix(
        service_spec_id=str(uuid.uuid4()),
        service_spec_version=1,
        doc_bundle_hash="a" * 64,
        spec=spec_no_conflict,
        capability_map_id=str(uuid.uuid4()),
        capability_map_version=1,
        snapshot_hash="b" * 64,
        capability_map=cap_no_auth,
    )
    assert _by_section(m_no_auth.items, "auth_schemes").status == "missing"
    assert _by_section(m_no_auth.items, "endpoints.auth").status == "missing"


def test_provenance_validator_accepts_valid_and_rejects_fabricated_references() -> None:
    doc_id = str(uuid.uuid4())
    repo_id = str(uuid.uuid4())
    spec_id = str(uuid.uuid4())
    cap_id = str(uuid.uuid4())
    spec = _make_base_spec(doc_id)
    cap = _make_base_cap(repo_id)

    matrix = GapMatcher().build_gap_matrix(
        service_spec_id=spec_id,
        service_spec_version=1,
        doc_bundle_hash="a" * 64,
        spec=spec,
        capability_map_id=cap_id,
        capability_map_version=1,
        snapshot_hash="b" * 64,
        capability_map=cap,
    )
    allowed_files = build_capability_index(cap).known_file_paths
    validate_gap_matrix_provenance(
        matrix=matrix,
        expected_service_spec_id=spec_id,
        expected_doc_bundle_hash="a" * 64,
        expected_capability_map_id=cap_id,
        expected_snapshot_hash="b" * 64,
        expected_repo_source_id=repo_id,
        valid_doc_source_ids={doc_id},
        capability_map=cap,
        allowed_repo_files=allowed_files,
    )

    # 1. Invalid document source_id
    bad_doc_matrix = matrix.model_copy(deep=True)
    bad_doc_matrix.items[0].doc_evidence[0].source_id = "forged-doc-id"
    with pytest.raises(ValidationDomainError, match="documentation source_id"):
        validate_gap_matrix_provenance(
            matrix=bad_doc_matrix,
            expected_service_spec_id=spec_id,
            expected_doc_bundle_hash="a" * 64,
            expected_capability_map_id=cap_id,
            expected_snapshot_hash="b" * 64,
            expected_repo_source_id=repo_id,
            valid_doc_source_ids={doc_id},
            capability_map=cap,
        )

    # 2. Traversal / invalid repository path
    ep_item = next(i for i in matrix.items if i.category == "endpoint")
    bad_path_matrix = matrix.model_copy(deep=True)
    next(
        i for i in bad_path_matrix.items if i.requirement_id == ep_item.requirement_id
    ).code_evidence[0].file_path = "../../etc/passwd"
    with pytest.raises(ValidationDomainError, match="Unsafe repository file_path"):
        validate_gap_matrix_provenance(
            matrix=bad_path_matrix,
            expected_service_spec_id=spec_id,
            expected_doc_bundle_hash="a" * 64,
            expected_capability_map_id=cap_id,
            expected_snapshot_hash="b" * 64,
            expected_repo_source_id=repo_id,
            valid_doc_source_ids={doc_id},
            capability_map=cap,
        )

    # 3. Fabricated capability_id
    bad_cap_id_matrix = matrix.model_copy(deep=True)
    next(
        i for i in bad_cap_id_matrix.items if i.requirement_id == ep_item.requirement_id
    ).matched_capabilities[0].capability_id = "CAP-FAKE-999"
    with pytest.raises(ValidationDomainError, match="matched capability_id"):
        validate_gap_matrix_provenance(
            matrix=bad_cap_id_matrix,
            expected_service_spec_id=spec_id,
            expected_doc_bundle_hash="a" * 64,
            expected_capability_map_id=cap_id,
            expected_snapshot_hash="b" * 64,
            expected_repo_source_id=repo_id,
            valid_doc_source_ids={doc_id},
            capability_map=cap,
        )

    # 4. Invalid line range (line_end < line_start)
    bad_line_matrix = matrix.model_copy(deep=True)
    target_ev = next(
        i for i in bad_line_matrix.items if i.requirement_id == ep_item.requirement_id
    ).code_evidence[0]
    target_ev.line_start = 25
    target_ev.line_end = 10
    with pytest.raises(ValidationDomainError, match="Invalid code line range"):
        validate_gap_matrix_provenance(
            matrix=bad_line_matrix,
            expected_service_spec_id=spec_id,
            expected_doc_bundle_hash="a" * 64,
            expected_capability_map_id=cap_id,
            expected_snapshot_hash="b" * 64,
            expected_repo_source_id=repo_id,
            valid_doc_source_ids={doc_id},
            capability_map=cap,
        )

    # 5. Summary count mismatch
    bad_summary_matrix = matrix.model_copy(deep=True)
    bad_summary_matrix.summary.missing += 1
    with pytest.raises(ValidationDomainError, match="summary count mismatch"):
        validate_gap_matrix_provenance(
            matrix=bad_summary_matrix,
            expected_service_spec_id=spec_id,
            expected_doc_bundle_hash="a" * 64,
            expected_capability_map_id=cap_id,
            expected_snapshot_hash="b" * 64,
            expected_repo_source_id=repo_id,
            valid_doc_source_ids={doc_id},
            capability_map=cap,
        )

    assert len(extract_canonical_requirements(spec)) >= 5


def test_rate_limit_pagination_webhook_and_error_format_matching() -> None:
    doc_id = str(uuid.uuid4())
    repo_id = str(uuid.uuid4())
    spec = _make_base_spec(
        doc_id,
        rate_limits=[
            {
                "scope": "merchant",
                "requests": 100,
                "window": "minute",
                "limit_header": "X-RateLimit-Remaining",
                "retry_after_header": "Retry-After",
                "description": "100 requests per minute",
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id)],
            }
        ],
        pagination=[
            {
                "style": "cursor",
                "cursor_param": "starting_after",
                "limit_param": "limit",
                "description": "Cursor pagination",
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id)],
            }
        ],
        error_formats=[
            {
                "status_codes": ["400", "422"],
                "format_type": "json_error",
                "fields": ["error_code", "message"],
                "description": "Standard JSON error",
                "confidence": "documented",
                "evidence": [_doc_ev(doc_id)],
            }
        ],
        webhooks=[{"event": "payment.succeeded", "path": "/v1/webhooks/demopay"}],
    )
    cap = _make_base_cap(
        repo_id,
        routes=[
            {
                "method": "GET",
                "path": "/v1/payments",
                "handler_symbol": "App\\Controller\\PayController::index",
                "request_params": ["starting_after", "limit"],
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id)],
            }
        ],
        auth_and_middleware=[
            {
                "kind": "hmac",
                "name": "webhook_hmac",
                "header_or_mechanism": "X-DemoPay-Signature",
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id)],
            }
        ],
        responses_and_errors=[
            {
                "handler_symbol": "App\\Controller\\PayController::store",
                "status_codes": ["400", "422"],
                "implementation_status": "explicitly_implemented",
                "confidence": "documented",
                "evidence": [_code_ev(repo_id)],
            }
        ],
    )
    matrix = GapMatcher().build_gap_matrix(
        service_spec_id=str(uuid.uuid4()),
        service_spec_version=1,
        doc_bundle_hash="a" * 64,
        spec=spec,
        capability_map_id=str(uuid.uuid4()),
        capability_map_version=1,
        snapshot_hash="b" * 64,
        capability_map=cap,
    )
    by_cat = {item.category: item for item in matrix.items}
    assert by_cat["rate_limit"].status == "missing"
    assert by_cat["pagination"].status == "partially_implemented"
    assert by_cat["webhook"].status == "partially_implemented"
    assert by_cat["error_handling"].status == "partially_implemented"
