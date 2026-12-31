"""Unit tests for Milestone 2.5 multi-source enrichment, merging, and conflict handling."""

from __future__ import annotations

import json
from typing import Any

from app.services.ingestion.html_parser import extract_html_document
from app.services.ingestion.markdown_parser import extract_markdown_document
from app.services.ingestion.openapi_parser import (
    ParsedDocSection,
    extract_openapi_document,
)
from app.services.ingestion.pdf_parser import PdfParseResult
from app.services.ingestion.postman_parser import extract_postman_document
from app.services.spec import (
    build_service_spec_bundle,
    compute_doc_bundle_hash,
    enrich_from_html_result,
    enrich_from_markdown_result,
    enrich_from_pdf_result,
)

_OPENAPI_DOC = b"""
openapi: 3.0.3
info:
  title: Unified Gateway API
  version: "2.0.0"
servers:
  - url: https://api.gateway.test/v2
security:
  - BearerAuth: []
components:
  securitySchemes:
    BearerAuth:
      type: http
      scheme: bearer
  schemas:
    ChargeReq:
      type: object
      required: [amount]
      properties:
        amount:
          type: integer
paths:
  /v2/charges:
    post:
      operationId: createCharge
      summary: Create a charge (authoritative OpenAPI schema)
      requestBody:
        required: true
        content:
          application/json:
            schema:
              $ref: "#/components/schemas/ChargeReq"
      responses:
        "201":
          description: Created
        "400":
          description: Validation error
"""

_POSTMAN_DOC: dict[str, Any] = {
    "info": {
        "name": "Gateway Postman",
        "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
    },
    "auth": {
        "type": "bearer",
        "bearer": [{"key": "token", "value": "SECRET_PM_TOKEN_111"}],
    },
    "item": [
        {
            "name": "Charges",
            "item": [
                {
                    "name": "Create Charge",
                    "request": {
                        "method": "POST",
                        "url": "https://api.gateway.test/v2/charges",
                        "body": {
                            "mode": "raw",
                            "raw": json.dumps({"amount": 100, "currency": "USD"}),
                        },
                    },
                },
                {
                    "name": "List Refunds",
                    "request": {
                        "method": "GET",
                        "url": "https://api.gateway.test/v2/refunds?cursor=abc",
                    },
                },
            ],
        }
    ],
}


def test_unified_openapi_plus_pdf_markdown_html_postman_and_conflicts() -> None:
    _, oa_res = extract_openapi_document(_OPENAPI_DOC, source_id="src-oa", filename="oa.yaml")
    pm_res = extract_postman_document(
        json.dumps(_POSTMAN_DOC).encode("utf-8"),
        source_id="src-pm",
        filename="gw.postman_collection.json",
    )
    md_bytes = b"""# Gateway Operational Guide

Base URL: https://api.gateway.test/v2

## Rate Limits & Pagination

API calls allow 100 requests per minute and expose X-RateLimit-Limit and Retry-After headers.
List endpoints use cursor pagination with cursor and next_cursor fields (`limit`).
Required Header: Idempotency-Key

## Additional Endpoints

### GET /v2/payouts/{payoutId}

Fetch payout status. Returns 200 or 404.
"""
    md_res = extract_markdown_document(md_bytes, filename="guide.md")
    md_enriched = enrich_from_markdown_result(
        md_res,
        source_id="src-md",
        filename="guide.md",
        origin_kind="upload",
    )

    html_bytes = b"""<!DOCTYPE html>
<html>
  <body>
    <section id="auth-override">
      <h2>Alternative Legacy Auth & Webhook Security</h2>
      <p>Legacy callers may use Basic auth over HTTPS required transport.</p>
      <p>Verify HMAC-SHA256 webhook signature on POST /v2/charges notifications.</p>
    </section>
  </body>
</html>"""
    html_res = extract_html_document(html_bytes, filename="portal.html")
    html_enriched = enrich_from_html_result(
        html_res,
        source_id="src-html",
        filename="portal.html",
        origin_kind="url_fetch",
        origin_url="https://docs.gateway.test/portal.html",
    )

    pdf_res = PdfParseResult(
        title="Partner PDF Manual",
        page_count=2,
        total_chars=400,
        total_alnum_chars=320,
        image_count=0,
        needs_ocr_or_manual_review=False,
        sections=[
            ParsedDocSection(
                section_order=0,
                section_key="page.1",
                heading="Rate Limits",
                schema_path="page=1",
                page_number=1,
                content_text=(
                    "Sandbox endpoints enforce 60 requests per minute.\n"
                    "POST /v2/charges creates a payment ledger charge."
                ),
            ),
            ParsedDocSection(
                section_order=1,
                section_key="page.2",
                heading="Error Payload",
                schema_path="page=2",
                page_number=2,
                content_text=(
                    'Standard error responses return 400 or 429:\n'
                    '```json\n{"error": "rate_limited", "message": "Too many requests"}\n```'
                ),
            ),
        ],
    )
    pdf_enriched = enrich_from_pdf_result(pdf_res, source_id="src-pdf", filename="manual.pdf")

    # Deliberately pass in reverse order to verify merge precedence sorts OpenAPI first
    spec = build_service_spec_bundle(
        parsed_results=[pdf_enriched, html_enriched, md_enriched, pm_res, oa_res],
        doc_bundle_hash=compute_doc_bundle_hash(["1" * 64, "2" * 64, "3" * 64]),
        source_summary=[
            {
                "source_id": "src-html",
                "filename": "portal.html",
                "format": "html",
                "origin_kind": "url_fetch",
                "origin_url": "https://docs.gateway.test/portal.html",
            }
        ],
    )

    assert spec.title == "Unified Gateway API"
    assert spec.api_version == "2.0.0"

    # Endpoints merged without duplicate (POST /v2/charges appears once across OA, PM, PDF)
    ep_keys = [(ep.method, ep.path) for ep in spec.endpoints]
    assert ep_keys.count(("POST", "/v2/charges")) == 1
    assert ("GET", "/v2/refunds") in ep_keys
    assert ("GET", "/v2/payouts/{payoutId}") in ep_keys

    charge_ep = next(ep for ep in spec.endpoints if ep.path == "/v2/charges")
    assert charge_ep.operation_id == "createCharge"
    assert charge_ep.confidence == "documented"
    # OpenAPI schema remains authoritative (only OpenAPI `amount` integer property kept)
    assert charge_ep.request_body is not None
    assert charge_ep.request_body.schemas_by_content_type["application/json"]["required"] == [
        "amount"
    ]
    # Evidence preserved from OpenAPI, Postman, AND PDF page 1!
    ev_formats = {ev.format for ev in charge_ep.evidence}
    assert {"openapi_yaml", "postman_collection", "pdf"}.issubset(ev_formats)
    assert any(ev.page_number == 1 for ev in charge_ep.evidence if ev.format == "pdf")

    # Markdown endpoint preserves line range evidence
    payout_ep = next(ep for ep in spec.endpoints if ep.path == "/v2/payouts/{payoutId}")
    assert payout_ep.evidence[0].line_start is not None
    assert payout_ep.evidence[0].line_end is not None
    assert payout_ep.parameters[0].name == "payoutId"

    # Enriched rate limits, pagination, required headers, errors, and constraints
    assert len(spec.rate_limits) == 2
    assert spec.pagination[0].style == "cursor"
    assert any(h.name == "Idempotency-Key" for h in spec.required_headers)
    assert any("429" in ef.status_codes for ef in spec.error_formats)
    assert any(c.category == "webhook_signature" for c in spec.constraints)

    # URL provenance preserved cleanly on HTML evidence
    assert any(
        ev.format == "html"
        and ev.anchor == "auth-override"
        and ev.origin_kind == "url_fetch"
        and ev.origin_url == "https://docs.gateway.test/portal.html"
        for c in spec.constraints
        for ev in c.evidence
    )

    # Conflicts explicitly recorded instead of silently overwritten!
    conflict_fields = {c.field_path for c in spec.conflicts}
    assert "rate_limits" in conflict_fields
    assert "auth_schemes" in conflict_fields
    assert spec.precedence_rule == "OpenAPI > Postman > Markdown > HTML > PDF"

    rate_conflict = next(c for c in spec.conflicts if c.field_path == "rate_limits")
    assert "100 requests per minute" in rate_conflict.primary_value
    assert "60 requests per minute" in rate_conflict.competing_values
    assert rate_conflict.precedence_rule == "OpenAPI > Postman > Markdown > HTML > PDF"
    assert rate_conflict.resolution_reason
    assert len(rate_conflict.competing_entries) == 1
    assert rate_conflict.competing_entries[0].value == "60 requests per minute"
    assert rate_conflict.competing_entries[0].format == "pdf"
    assert rate_conflict.competing_entries[0].filename == "manual.pdf"

    auth_conflict = next(c for c in spec.conflicts if c.field_path == "auth_schemes")
    assert auth_conflict.resolution_status == "unresolved_conflict"
    assert auth_conflict.primary_format == "openapi_yaml"
    assert auth_conflict.primary_source_filename == "oa.yaml"
    assert len(auth_conflict.competing_entries) >= 1


def test_html_auth_only_enriches_auth_without_inventing_endpoints() -> None:
    auth_html = b"""<!DOCTYPE html>
<html>
  <body>
    <section id="security">
      <h1>Partner Authentication</h1>
      <p>All requests require header X-Partner-Key and Bearer token authentication.</p>
      <p>You can call our APIs once your credentials are active.</p>
    </section>
  </body>
</html>"""
    html_res = extract_html_document(auth_html, filename="auth.html")
    enriched = enrich_from_html_result(html_res, source_id="src-auth", filename="auth.html")
    assert len(enriched.auth_schemes) >= 1
    assert enriched.endpoints == []

    spec = build_service_spec_bundle(
        parsed_results=[enriched],
        doc_bundle_hash=compute_doc_bundle_hash(["a" * 64]),
    )
    assert spec.endpoints == []
    assert "endpoints" in spec.unknown_fields
    assert "base_urls" in spec.unknown_fields
    assert any(a.name == "BearerAuth" for a in spec.auth_schemes)
    assert any(a.header_or_param_name == "X-Partner-Key" for a in spec.auth_schemes)


def test_ambiguous_prose_does_not_promote_unverified_endpoints_or_upgrade_inferences() -> None:
    prose_md = b"""# Getting Started

Remember to call our payment endpoint whenever checkout succeeds.
Sometimes integrations retry POST calls on timeout errors.
"""
    md_res = extract_markdown_document(prose_md, filename="intro.md")
    enriched = enrich_from_markdown_result(md_res, source_id="src-prose", filename="intro.md")
    assert enriched.endpoints == []
    assert enriched.auth_schemes == []
    assert len(enriched.documentation_references) == 1

    # PDF facts remain `inferred` and are never silently upgraded to `documented`
    pdf_res = PdfParseResult(
        title="Guide.pdf",
        page_count=1,
        total_chars=120,
        total_alnum_chars=90,
        image_count=0,
        needs_ocr_or_manual_review=False,
        sections=[
            ParsedDocSection(
                section_order=0,
                section_key="page.1",
                heading="Orders",
                schema_path="page=1",
                page_number=1,
                content_text="GET /v1/orders returns order list.",
            )
        ],
    )
    pdf_enriched = enrich_from_pdf_result(pdf_res, source_id="src-pdf2", filename="guide.pdf")
    assert pdf_enriched.endpoints[0].confidence == "inferred"
    spec = build_service_spec_bundle(
        parsed_results=[pdf_enriched],
        doc_bundle_hash=compute_doc_bundle_hash(["b" * 64]),
    )
    assert spec.endpoints[0].confidence == "inferred"


def test_postman_plus_pdf_combination_preserves_both_provenances() -> None:
    pm = extract_postman_document(
        json.dumps(_POSTMAN_DOC).encode("utf-8"),
        source_id="src-pm2",
        filename="col.json",
    )
    pdf_res = PdfParseResult(
        title="SLA Manual",
        page_count=1,
        total_chars=120,
        total_alnum_chars=100,
        image_count=0,
        needs_ocr_or_manual_review=False,
        sections=[
            ParsedDocSection(
                section_order=0,
                section_key="page.1",
                heading="Quotas",
                schema_path="page=1",
                page_number=1,
                content_text="All API keys allow 500 requests per hour.",
            )
        ],
    )
    pdf_enriched = enrich_from_pdf_result(pdf_res, source_id="src-pdf3", filename="sla.pdf")
    spec = build_service_spec_bundle(
        parsed_results=[pdf_enriched, pm],
        doc_bundle_hash=compute_doc_bundle_hash(["c" * 64, "d" * 64]),
    )
    assert spec.title == "Gateway Postman"
    assert spec.rate_limits[0].requests == 500
    assert spec.rate_limits[0].window == "hour"
    assert spec.rate_limits[0].evidence[0].page_number == 1
    assert any(ep.evidence[0].format == "postman_collection" for ep in spec.endpoints)
