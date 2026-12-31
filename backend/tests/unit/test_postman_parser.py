"""Unit tests for Postman Collection v2.0/v2.1 parsing, security, and ServiceSpec mapping."""

from __future__ import annotations

import json
import logging
import socket
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from app.core.errors import ValidationDomainError
from app.core.logging import SecretRedactionFilter
from app.services.ingestion.openapi_parser import extract_openapi_document
from app.services.ingestion.postman_parser import (
    detect_and_validate_postman_bytes,
    extract_postman_document,
)
from app.services.spec import build_service_spec_bundle, compute_doc_bundle_hash

_SCHEMA_V20 = "https://schema.getpostman.com/json/collection/v2.0.0/collection.json"
_SCHEMA_V21 = "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"


def _encode(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload).encode("utf-8")


def test_parse_valid_v20_collection_with_auth_and_string_urls() -> None:
    collection = {
        "info": {
            "_postman_id": "col-v20-1",
            "name": "Legacy Gateway API",
            "description": "Payment gateway v2.0 collection.",
            "schema": _SCHEMA_V20,
            "version": "2.0.1",
        },
        "auth": {
            "type": "bearer",
            "bearer": {"token": "SUPER_SECRET_V20_BEARER_TOKEN_12345"},
        },
        "variable": [
            {"key": "baseUrl", "value": "https://api.gateway-mock.local/v1"},
            {"key": "apiKey", "value": "RAW_VAR_SECRET_99999"},
        ],
        "item": [
            {
                "name": "Get Charge",
                "request": {
                    "method": "GET",
                    "url": "{{baseUrl}}/charges/:chargeId?expand=receipt",
                    "header": [{"key": "Accept", "value": "application/json"}],
                    "description": "Fetch a single charge.",
                },
                "response": [
                    {
                        "name": "Charge Found",
                        "code": 200,
                        "status": "OK",
                        "header": [{"key": "Content-Type", "value": "application/json"}],
                        "body": json.dumps({"id": "ch_1", "amount": 500, "paid": True}),
                    }
                ],
            }
        ],
    }

    result = extract_postman_document(
        _encode(collection),
        source_id="src-v20",
        filename="legacy.postman_collection.json",
    )
    assert result.collection_schema_version == "2.0.0"
    assert result.title == "Legacy Gateway API"
    assert result.api_version == "2.0.1"
    assert len(result.auth_schemes) == 1
    assert result.auth_schemes[0].scheme_type == "http"
    assert result.auth_schemes[0].scheme == "bearer"

    assert len(result.base_urls) == 1
    assert result.base_urls[0].url == "https://api.gateway-mock.local/v1"
    assert result.base_urls[0].confidence == "inferred"

    assert len(result.endpoints) == 1
    ep = result.endpoints[0]
    assert ep.method == "GET"
    assert ep.path == "/charges/{chargeId}"
    assert ep.auth_scheme_names == ["BearerAuth"]
    assert {(p.name, p.location) for p in ep.parameters} == {
        ("chargeId", "path"),
        ("expand", "query"),
        ("Accept", "header"),
    }
    assert ep.evidence[0].schema_path == "item[0].request"
    assert ep.responses[0].status_code == "200"
    assert ep.responses[0].schemas_by_content_type["application/json"]["properties"]["amount"] == {
        "type": "integer"
    }

    serialized = json.dumps([ep.model_dump(mode="json"), result.auth_schemes[0].model_dump()])
    assert "SUPER_SECRET_V20_BEARER_TOKEN_12345" not in serialized
    assert "RAW_VAR_SECRET_99999" not in serialized


def test_parse_valid_v21_nested_folders_methods_bodies_auth_and_responses() -> None:
    collection = {
        "info": {
            "name": "Commerce Suite API",
            "schema": _SCHEMA_V21,
            "description": {"content": "Modular commerce collection."},
        },
        "auth": {
            "type": "apikey",
            "apikey": [
                {"key": "key", "value": "X-Merchant-Key", "type": "string"},
                {"key": "value", "value": "SECRET_MERCHANT_KEY_ABCDE", "type": "string"},
                {"key": "in", "value": "header", "type": "string"},
            ],
        },
        "variable": [
            {"key": "baseUrl", "value": "https://api.commerce.example.test"},
            {"key": "apiKey", "value": "SECRET_VAR_KEY_11111"},
        ],
        "item": [
            {
                "name": "Payments",
                "item": [
                    {
                        "name": "Refunds",
                        "item": [
                            {
                                "name": "Create Refund",
                                "request": {
                                    "method": "POST",
                                    "header": [
                                        {"key": "Content-Type", "value": "application/json"},
                                        {"key": "X-Request-Id", "value": "req-123"},
                                    ],
                                    "url": {
                                        "raw": (
                                            "{{baseUrl}}/v1/payments/:paymentId/"
                                            "refunds?dry_run=true"
                                        ),
                                        "path": ["v1", "payments", ":paymentId", "refunds"],
                                        "variable": [
                                            {
                                                "key": "paymentId",
                                                "value": "pay_100",
                                                "description": "Payment identifier",
                                            }
                                        ],
                                        "query": [
                                            {"key": "dry_run", "value": "true"},
                                        ],
                                    },
                                    "body": {
                                        "mode": "raw",
                                        "raw": json.dumps(
                                            {
                                                "amount": 250,
                                                "reason": "duplicate",
                                                "client_secret": "BODY_SECRET_SHOULD_NOT_LEAK",
                                            }
                                        ),
                                        "options": {"raw": {"language": "json"}},
                                    },
                                },
                                "response": [
                                    {
                                        "name": "Created",
                                        "code": 201,
                                        "header": [
                                            {"key": "Content-Type", "value": "application/json"}
                                        ],
                                        "body": json.dumps({"refund_id": "rf_1", "status": "ok"}),
                                    },
                                    {
                                        "name": "Validation Failed",
                                        "code": 422,
                                        "header": [
                                            {"key": "Content-Type", "value": "application/json"}
                                        ],
                                        "body": json.dumps({"error": "invalid_amount"}),
                                    },
                                ],
                            },
                            {
                                "name": "Upload Receipt",
                                "request": {
                                    "method": "PUT",
                                    "auth": {
                                        "type": "basic",
                                        "basic": [
                                            {"key": "username", "value": "svc_acct"},
                                            {"key": "password", "value": "BASIC_PASS_SECRET_777"},
                                        ],
                                    },
                                    "url": "https://uploads.commerce.example.test/receipts/:id",
                                    "body": {
                                        "mode": "formdata",
                                        "formdata": [
                                            {
                                                "key": "file",
                                                "type": "file",
                                                "src": "receipt_sample.pdf",
                                            },
                                            {"key": "note", "type": "text", "value": "ok"},
                                        ],
                                    },
                                },
                            },
                            {
                                "name": "Cancel Token",
                                "request": {
                                    "method": "DELETE",
                                    "auth": {"type": "noauth"},
                                    "url": "{{missingHost}}/tokens/{{tokenId}}",
                                    "body": {
                                        "mode": "urlencoded",
                                        "urlencoded": [
                                            {"key": "reason", "value": "expired"},
                                            {"key": "secret", "value": "FORM_SECRET_888"},
                                        ],
                                    },
                                },
                            },
                        ],
                    },
                    {
                        "name": "Webhook Note",
                        "request": {
                            "method": "PATCH",
                            "url": "https://api.commerce.example.test/v1/notes",
                            "body": {
                                "mode": "raw",
                                "raw": "Plain raw payload",
                                "options": {"raw": {"language": "text"}},
                            },
                        },
                    },
                ],
            }
        ],
    }

    res = extract_postman_document(
        _encode(collection),
        source_id="src-v21",
        filename="commerce.postman_collection.json",
    )
    assert res.collection_schema_version == "2.1.0"
    assert len(res.endpoints) == 4

    by_summary = {ep.summary: ep for ep in res.endpoints}
    refund_ep = by_summary["Create Refund"]
    assert refund_ep.method == "POST"
    assert refund_ep.path == "/v1/payments/{paymentId}/refunds"
    assert refund_ep.tags == ["Payments", "Refunds"]
    assert refund_ep.evidence[0].schema_path == "item[0].item[0].item[0].request"
    assert refund_ep.evidence[0].heading == "Payments / Refunds / Create Refund"
    assert refund_ep.auth_scheme_names == ["ApiKeyAuth_X_Merchant_Key"]
    assert refund_ep.request_body is not None
    assert refund_ep.request_body.confidence == "inferred"
    props = refund_ep.request_body.schemas_by_content_type["application/json"]["properties"]
    assert set(props.keys()) == {"amount", "reason", "client_secret"}
    assert props["client_secret"] == {"type": "string"}
    assert refund_ep.error_codes == ["422"]

    upload_ep = by_summary["Upload Receipt"]
    assert upload_ep.method == "PUT"
    assert upload_ep.auth_scheme_names == ["BasicAuth"]
    assert upload_ep.request_body is not None
    assert "multipart/form-data" in upload_ep.request_body.content_types
    fd_props = upload_ep.request_body.schemas_by_content_type["multipart/form-data"]["properties"]
    assert fd_props["file"] == {"type": "string", "format": "binary"}

    del_ep = by_summary["Cancel Token"]
    assert del_ep.method == "DELETE"
    assert del_ep.auth_scheme_names == []
    assert del_ep.request_body is not None
    assert "application/x-www-form-urlencoded" in del_ep.request_body.content_types
    assert "missingHost" in res.unresolved_variables
    assert "tokenId" in res.unresolved_variables
    assert any("Unresolved Postman variable '{{missingHost}}'" in w for w in res.warnings)

    patch_ep = by_summary["Webhook Note"]
    assert patch_ep.method == "PATCH"
    assert patch_ep.request_body is not None
    assert patch_ep.request_body.content_types == ["text/plain"]

    spec = build_service_spec_bundle(
        parsed_results=[res],
        doc_bundle_hash=compute_doc_bundle_hash(["b" * 64]),
    )
    dump = spec.model_dump_json()
    for leaked in (
        "SECRET_MERCHANT_KEY_ABCDE",
        "SECRET_VAR_KEY_11111",
        "BODY_SECRET_SHOULD_NOT_LEAK",
        "BASIC_PASS_SECRET_777",
        "FORM_SECRET_888",
    ):
        assert leaked not in dump


def test_secrets_never_leak_and_scripts_never_execute_and_no_network_calls(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    canary = tmp_path / "script_executed.canary"

    def _forbid_network(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Parser must never perform outbound network requests!")

    monkeypatch.setattr(socket, "create_connection", _forbid_network)
    monkeypatch.setattr(urllib.request, "urlopen", _forbid_network)

    collection = {
        "info": {"name": "Leaky & Scripted API", "schema": _SCHEMA_V21},
        "auth": {
            "type": "apikey",
            "apikey": [
                {"key": "key", "value": "X-API-Key"},
                {"key": "value", "value": "RAW_API_KEY_55555"},
                {"key": "in", "value": "query"},
            ],
        },
        "variable": [
            {"key": "baseUrl", "value": "https://usr:URL_PASS_12345@secret.mock.local"},
            {"key": "bearerSecret", "value": "RAW_BEARER_VAR_66666"},
            {"key": "cookieVal", "value": "RAW_COOKIE_77777"},
        ],
        "event": [
            {
                "listen": "prerequest",
                "script": {
                    "type": "text/javascript",
                    "exec": [
                        f"require('fs').writeFileSync('{canary.as_posix()}', 'pwned');",
                        "const token = 'SCRIPT_SECRET_88888';",
                    ],
                },
            }
        ],
        "item": [
            {
                "name": "Probe Endpoint",
                "event": [
                    {
                        "listen": "test",
                        "script": {
                            "exec": ["pm.test('ok', () => {}); // TEST_SCRIPT_SECRET_99999"],
                        },
                    }
                ],
                "request": {
                    "method": "POST",
                    "url": "https://user:INLINE_URL_PASS@api.mock.local/login?api_key=QUERY_SECRET_111",
                    "header": [
                        {"key": "Authorization", "value": "Bearer HEADER_BEARER_22222"},
                        {"key": "Cookie", "value": "sid=COOKIE_SECRET_33333"},
                        {"key": "X-Client-Secret", "value": "CLIENT_SECRET_44444"},
                        {"key": "Authorization-Template", "value": "Bearer {{bearerSecret}}"},
                    ],
                    "body": {
                        "mode": "raw",
                        "raw": "api_key=BAD_INLINE_SECRET_00000",
                    },
                },
                "response": [
                    {
                        "name": "Auth Response",
                        "code": 200,
                        "header": [{"key": "Set-Cookie", "value": "sid=RESP_COOKIE_10101"}],
                        "body": json.dumps({"access_token": "RESP_ACCESS_TOKEN_20202"}),
                    }
                ],
            }
        ],
    }

    caplog.set_level(logging.INFO)
    logger = logging.getLogger("test.postman.security")
    logger.addFilter(SecretRedactionFilter())

    parsed = extract_postman_document(
        _encode(collection),
        source_id="src-sec",
        filename="secret-test.postman_collection.json",
    )
    assert not canary.exists()
    assert any("prerequest" in w and "script execution is disabled" in w for w in parsed.warnings)
    assert any("test" in w and "script execution is disabled" in w for w in parsed.warnings)

    spec = build_service_spec_bundle(
        parsed_results=[parsed],
        doc_bundle_hash=compute_doc_bundle_hash(["c" * 64]),
    )
    logger.info("Parsed collection=%s endpoints=%d", parsed.title, len(parsed.endpoints))

    # Verify url credentials were stripped cleanly
    assert parsed.base_urls[0].url == "https://api.mock.local"

    all_text = "\n".join(
        [
            spec.model_dump_json(),
            *[s.heading + "\n" + s.content_text for s in parsed.sections],
            *parsed.warnings,
            *[rec.message for rec in caplog.records],
        ]
    )
    secrets = (
        "RAW_API_KEY_55555",
        "URL_PASS_12345",
        "RAW_BEARER_VAR_66666",
        "RAW_COOKIE_77777",
        "SCRIPT_SECRET_88888",
        "TEST_SCRIPT_SECRET_99999",
        "INLINE_URL_PASS",
        "QUERY_SECRET_111",
        "HEADER_BEARER_22222",
        "COOKIE_SECRET_33333",
        "CLIENT_SECRET_44444",
        "BAD_INLINE_SECRET_00000",
        "RESP_COOKIE_10101",
        "RESP_ACCESS_TOKEN_20202",
    )
    for secret in secrets:
        assert secret not in all_text, f"Leaked secret token: {secret}"


def test_empty_collection_and_negative_validation_cases() -> None:
    # Empty item list produces honest warning without fake endpoints
    empty_col = {"info": {"name": "Empty API", "schema": _SCHEMA_V21}, "item": []}
    res = extract_postman_document(
        _encode(empty_col),
        source_id="src-empty",
        filename="empty.postman_collection.json",
    )
    assert res.endpoints == []
    assert any("contains no request items" in w for w in res.warnings)

    # Invalid JSON
    with pytest.raises(ValidationDomainError, match="Invalid JSON syntax"):
        detect_and_validate_postman_bytes(b"{broken json")

    # Unsupported collection schema version
    v1_col = {
        "info": {
            "name": "Old v1",
            "schema": "https://schema.getpostman.com/json/collection/v1.0.0/collection.json",
        },
        "item": [],
    }
    with pytest.raises(ValidationDomainError, match="Unsupported Postman collection schema"):
        detect_and_validate_postman_bytes(_encode(v1_col))

    # Malformed request (missing method)
    no_method = {
        "info": {"name": "Bad Req", "schema": _SCHEMA_V21},
        "item": [{"name": "NoMethod", "request": {"url": "https://a.test/x"}}],
    }
    with pytest.raises(ValidationDomainError, match="missing HTTP 'method'"):
        extract_postman_document(_encode(no_method), source_id="s1", filename="bad.json")

    # Malformed request (missing/empty url)
    no_url = {
        "info": {"name": "Bad URL", "schema": _SCHEMA_V21},
        "item": [{"name": "NoURL", "request": {"method": "GET", "url": ""}}],
    }
    with pytest.raises(ValidationDomainError, match="request URL is empty"):
        extract_postman_document(_encode(no_url), source_id="s2", filename="bad-url.json")

    # Deeply nested folders exceeding bound
    deep: dict[str, Any] = {
        "name": "leaf",
        "request": {"method": "GET", "url": "https://a.test/x"},
    }
    for depth_idx in range(20):
        deep = {"name": f"Folder-{depth_idx}", "item": [deep]}
    deep_col = {"info": {"name": "Deep", "schema": _SCHEMA_V21}, "item": [deep]}
    with pytest.raises(ValidationDomainError, match="folder nesting exceeds"):
        extract_postman_document(
            _encode(deep_col),
            source_id="s3",
            filename="deep.json",
            max_folder_depth=16,
        )

    # Oversized item count collection
    many_items = {
        "info": {"name": "TooMany", "schema": _SCHEMA_V21},
        "item": [
            {"name": f"Req {i}", "request": {"method": "GET", "url": f"https://a.test/{i}"}}
            for i in range(12)
        ],
    }
    with pytest.raises(ValidationDomainError, match="maximum allowed items"):
        extract_postman_document(
            _encode(many_items),
            source_id="s4",
            filename="many.json",
            max_items=10,
        )


def test_combined_openapi_and_postman_merges_evidence_cleanly() -> None:
    openapi_yaml = b"""
openapi: 3.0.3
info:
  title: Unified Gateway
  version: "1.0.0"
servers:
  - url: https://api.unified.local
paths:
  /charges:
    get:
      summary: List charges
      responses:
        "200":
          description: OK
"""
    postman = {
        "info": {"name": "Unified Postman", "schema": _SCHEMA_V21},
        "item": [
            {
                "name": "List Charges Example",
                "request": {"method": "GET", "url": "https://api.unified.local/charges"},
            },
            {
                "name": "Extra Postman Endpoint",
                "request": {"method": "POST", "url": "https://api.unified.local/refunds"},
            },
        ],
    }
    _, oa_res = extract_openapi_document(
        openapi_yaml,
        source_id="oa-1",
        filename="unified.yaml",
    )
    pm_res = extract_postman_document(
        _encode(postman),
        source_id="pm-1",
        filename="unified.postman_collection.json",
    )
    spec = build_service_spec_bundle(
        parsed_results=[oa_res, pm_res],
        doc_bundle_hash=compute_doc_bundle_hash(["d" * 64, "e" * 64]),
    )
    assert spec.title == "Unified Gateway"
    assert len(spec.endpoints) == 2
    get_ep = next(ep for ep in spec.endpoints if ep.method == "GET")
    assert {ev.format for ev in get_ep.evidence} == {"openapi_yaml", "postman_collection"}
