"""Unit tests for BeautifulSoup HTML documentation parser and sanitization."""

from __future__ import annotations

import pytest

from app.core.errors import ValidationDomainError
from app.services.ingestion.html_parser import (
    detect_and_validate_html_bytes,
    extract_html_document,
)


def test_html_extracts_headings_tables_lists_code_anchors_and_strips_unsafe() -> None:
    html_doc = """<!DOCTYPE html>
<html>
  <head>
    <title>Payments Partner Docs</title>
    <style>body { color: red; }</style>
    <script>window.__pwn = true; alert("xss");</script>
  </head>
  <body>
    <iframe src="https://evil.example/embed"></iframe>
    <!-- hidden HTML comment -->
    <section id="overview-sec">
      <h1>Payments API</h1>
      <p onclick="steal()">Use Bearer authentication for all endpoints.</p>
      <ul>
        <li>HTTPS required</li>
        <li>JSON payloads</li>
      </ul>
    </section>
    <section id="create-charge">
      <h2>Create Charge</h2>
      <p>Send POST /v1/charges with an amount and currency.</p>
      <pre><code class="language-json">{"amount": 500, "api_key": "RAW_HTML_SECRET"}</code></pre>
      <table>
        <tr><th>Field</th><th>Type</th></tr>
        <tr><td>amount</td><td>integer</td></tr>
      </table>
    </section>
  </body>
</html>
"""
    res = extract_html_document(html_doc.encode("utf-8"), filename="partner.html")
    assert res.title == "Payments Partner Docs"
    assert len(res.sections) == 2
    assert any("Stripped" in w for w in res.warnings)

    sec0, sec1 = res.sections
    assert sec0.anchor_id == "overview-sec"
    assert sec0.section.schema_path == "#overview-sec"
    assert "- HTTPS required" in sec0.section.content_text
    assert "bearer" in sec0.auth_hints

    assert sec1.anchor_id == "create-charge"
    assert sec1.section.schema_path == "#create-charge"
    assert sec1.has_tables is True
    assert sec1.code_blocks_count == 1
    assert "| Field | Type |" in sec1.section.content_text
    assert "POST /v1/charges" in sec1.endpoint_hints

    all_text = "\n".join(s.section.content_text for s in res.sections)
    assert "alert(" not in all_text
    assert "window.__pwn" not in all_text
    assert "evil.example" not in all_text
    assert "hidden HTML comment" not in all_text
    assert "color: red" not in all_text
    assert "steal()" not in all_text
    assert "RAW_HTML_SECRET" not in all_text


def test_html_malicious_script_only_empty_and_oversized_rejected() -> None:
    malicious_only = b"<html><body><script>fetch('https://evil.test')</script><style>*{}</style></body></html>"
    with pytest.raises(ValidationDomainError, match="no extractable documentation text"):
        extract_html_document(malicious_only, filename="evil.html")

    with pytest.raises(ValidationDomainError, match="empty"):
        detect_and_validate_html_bytes(b"")

    with pytest.raises(ValidationDomainError, match="null bytes"):
        detect_and_validate_html_bytes(b"<html>\x00</html>")

    with pytest.raises(ValidationDomainError, match="exceeds maximum length"):
        detect_and_validate_html_bytes(
            b"<html><body>" + b"x" * 2000 + b"</body></html>",
            max_chars=500,
        )
