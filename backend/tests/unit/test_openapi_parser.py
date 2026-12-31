"""Unit tests for OpenAPI 3.x YAML/JSON parsing, $ref safety, and ServiceSpec normalization."""

from __future__ import annotations

import json

import pytest

from app.core.errors import ValidationDomainError
from app.services.ingestion.openapi_parser import (
    detect_and_validate_openapi_bytes,
    extract_openapi_document,
)
from app.services.spec import build_service_spec_bundle, compute_doc_bundle_hash

_SAMPLE_YAML = b"""
openapi: 3.0.3
info:
  title: Sample OCR API
  version: "1.2.0"
  description: Document extraction service for synthetic testing.
servers:
  - url: https://api.ocr-mock.local/{env}
    description: Sandbox server
    variables:
      env:
        default: v1
security:
  - ApiKeyAuth: []
components:
  securitySchemes:
    ApiKeyAuth:
      type: apiKey
      in: header
      name: X-API-Key
  schemas:
    OcrRequest:
      type: object
      required: [document_url]
      properties:
        document_url:
          type: string
    OcrResult:
      type: object
      properties:
        text:
          type: string
paths:
  /documents/{doc_id}/extract:
    parameters:
      - name: doc_id
        in: path
        required: true
        schema:
          type: string
    post:
      operationId: extractDocument
      summary: Extract text from document
      tags: [ocr]
      parameters:
        - name: language
          in: query
          required: false
          schema:
            type: string
      requestBody:
        required: true
        content:
          application/json:
            schema:
              $ref: "#/components/schemas/OcrRequest"
      responses:
        "200":
          description: Extraction succeeded
          content:
            application/json:
              schema:
                $ref: "#/components/schemas/OcrResult"
        "422":
          description: Invalid payload
"""


def test_extract_openapi_yaml_preserves_evidence_and_resolves_internal_refs() -> None:
    source_type, parsed = extract_openapi_document(
        _SAMPLE_YAML,
        source_id="src-1",
        filename="ocr.yaml",
    )
    assert source_type == "openapi_yaml"
    assert parsed.title == "Sample OCR API"
    assert parsed.api_version == "1.2.0"
    assert parsed.base_urls[0].url == "https://api.ocr-mock.local/v1"
    assert parsed.base_urls[0].evidence[0].schema_path == "servers[0]"

    assert len(parsed.auth_schemes) == 1
    auth = parsed.auth_schemes[0]
    assert auth.name == "ApiKeyAuth"
    assert auth.header_or_param_name == "X-API-Key"
    assert auth.evidence[0].schema_path == "components.securitySchemes.ApiKeyAuth"

    assert len(parsed.endpoints) == 1
    ep = parsed.endpoints[0]
    assert ep.method == "POST"
    assert ep.path == "/documents/{doc_id}/extract"
    assert ep.auth_scheme_names == ["ApiKeyAuth"]
    assert {p.name for p in ep.parameters} == {"doc_id", "language"}
    assert ep.request_body is not None
    assert (
        ep.request_body.schemas_by_content_type["application/json"]["required"] == ["document_url"]
    )
    assert ep.error_codes == ["422"]
    assert ep.evidence[0].schema_path == "paths./documents/{doc_id}/extract.post"

    spec = build_service_spec_bundle(
        parsed_results=[parsed],
        doc_bundle_hash=compute_doc_bundle_hash(["a" * 64]),
    )
    assert spec.endpoints[0].operation_id == "extractDocument"


def test_extract_openapi_json_handles_cyclic_internal_refs_safely() -> None:
    payload = {
        "openapi": "3.1.0",
        "info": {"title": "Graph API", "version": "1.0"},
        "components": {
            "schemas": {
                "Node": {
                    "type": "object",
                    "properties": {"next": {"$ref": "#/components/schemas/Node"}},
                }
            }
        },
        "paths": {
            "/nodes": {
                "get": {
                    "responses": {
                        "200": {
                            "description": "OK",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/Node"}
                                }
                            },
                        }
                    }
                }
            }
        },
    }
    source_type, parsed = extract_openapi_document(
        json.dumps(payload).encode("utf-8"),
        source_id="src-2",
        filename="graph.json",
    )
    assert source_type == "openapi_json"
    schema = parsed.endpoints[0].responses[0].schemas_by_content_type["application/json"]
    assert schema["properties"]["next"] == {
        "$circular_ref": "#/components/schemas/Node",
        "type": "object",
    }
    assert sum("cyclic $ref" in w for w in parsed.warnings) == 1


def test_deep_nesting_and_percent_encoded_json_pointer_resolve_cleanly() -> None:
    payload = {
        "openapi": "3.0.3",
        "info": {"title": "Deep API", "version": "1.0"},
        "security": [{"BearerAuth": []}],
        "components": {
            "securitySchemes": {
                "BearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}
            },
            "schemas": {
                "Leaf": {"type": "object", "properties": {"code": {"type": "string"}}},
                "Wrapper": {
                    "type": "object",
                    "properties": {
                        "a": {
                            "type": "object",
                            "properties": {"b": {"$ref": "#/components/schemas/Leaf"}},
                        }
                    },
                },
            },
        },
        "paths": {
            "/users/{id}": {
                "get": {
                    "responses": {"200": {"description": "OK"}},
                }
            },
            "/public": {
                "get": {
                    "security": [],
                    "responses": {
                        "200": {
                            "description": "Public",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/Wrapper"}
                                }
                            },
                        }
                    },
                }
            },
            "/alias": {
                "$ref": "#/paths/~1users~1%7Bid%7D",
            },
        },
    }
    _, parsed = extract_openapi_document(
        json.dumps(payload).encode("utf-8"),
        source_id="src-3",
        filename="deep.json",
    )
    by_path = {ep.path: ep for ep in parsed.endpoints}
    # security: [] explicitly overrides root BearerAuth
    assert by_path["/public"].auth_scheme_names == []
    assert by_path["/users/{id}"].auth_scheme_names == ["BearerAuth"]
    # Percent-encoded JSON Pointer resolved
    assert "/alias" in by_path
    # Deep leaf resolved despite nesting depth
    public_schema = by_path["/public"].responses[0].schemas_by_content_type["application/json"]
    assert public_schema["properties"]["a"]["properties"]["b"]["properties"]["code"] == {
        "type": "string"
    }


@pytest.mark.parametrize(
    "bad_ref",
    [
        "https://evil.example/payload.yaml#/components/schemas/X",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
        "../secrets.yaml#/token",
    ],
)
def test_rejects_external_and_traversal_refs(bad_ref: str) -> None:
    doc = {
        "openapi": "3.0.1",
        "info": {"title": "Unsafe", "version": "1.0"},
        "paths": {
            "/ping": {
                "get": {
                    "responses": {
                        "200": {
                            "description": "ok",
                            "content": {"application/json": {"schema": {"$ref": bad_ref}}},
                        }
                    }
                }
            }
        },
    }
    with pytest.raises(ValidationDomainError, match="External or unsafe"):
        detect_and_validate_openapi_bytes(
            json.dumps(doc).encode("utf-8"),
            filename="unsafe.json",
        )


def test_rejects_python_yaml_tags_yaml_bombs_and_swagger_2() -> None:
    evil_yaml = b"!!python/object/apply:os.system ['echo pwned']"
    with pytest.raises(ValidationDomainError, match="YAML"):
        detect_and_validate_openapi_bytes(evil_yaml, filename="evil.yaml")

    swagger_2 = json.dumps(
        {"swagger": "2.0", "info": {"title": "Old", "version": "1.0"}, "paths": {}}
    ).encode("utf-8")
    with pytest.raises(ValidationDomainError, match="OpenAPI 3.x"):
        detect_and_validate_openapi_bytes(swagger_2, filename="swagger.json")

    alias_bomb_lines = ["openapi: '3.0.3'", "info: {title: Bomb, version: '1'}", "paths: {}"]
    alias_bomb_lines.append("x-anchor: &a ['x']")
    alias_bomb_lines.append("x-refs: [" + ", ".join(["*a"] * 120) + "]")
    with pytest.raises(ValidationDomainError, match="alias limit"):
        detect_and_validate_openapi_bytes(
            "\n".join(alias_bomb_lines).encode("utf-8"),
            filename="bomb.yaml",
        )
