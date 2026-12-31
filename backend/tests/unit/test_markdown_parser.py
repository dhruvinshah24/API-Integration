"""Unit tests for deterministic Markdown documentation ingestion."""

from __future__ import annotations

import pytest

from app.core.errors import ValidationDomainError
from app.services.ingestion.markdown_parser import (
    detect_and_validate_markdown_bytes,
    extract_markdown_document,
)


def test_markdown_extracts_headings_line_ranges_code_tables_and_hints() -> None:
    md_doc = """# Billing Docs

Overview paragraph referencing POST /v1/charges and Bearer authentication.

## Authentication {#auth}

Use header `Authorization: Bearer MY_DOC_SECRET_TOKEN_999` or API key.

```http
POST https://api.billing.test/v1/charges HTTP/1.1
Authorization: Bearer SECRET_IN_HTTP_BLOCK_123
```

### Error Codes

| Code | Meaning |
| --- | --- |
| 400 | Bad Request |
| 401 | Unauthorized |

```json
{
  "amount": 1000,
  "currency": "USD"
}
```

```bash
# Not a Markdown heading inside bash block!
curl -X GET https://api.billing.test/v1/invoices
```
"""
    res = extract_markdown_document(md_doc.encode("utf-8"), filename="billing.md")
    assert res.title == "Billing Docs"
    assert len(res.sections) == 3

    sec0, sec1, sec2 = res.sections
    assert sec0.heading_path == ["Billing Docs"]
    assert sec0.line_start == 1
    assert sec0.line_end == 4
    assert sec0.section.schema_path == "lines:1-4"
    assert "POST /v1/charges" in sec0.endpoint_hints

    assert sec1.heading_path == ["Billing Docs", "Authentication {#auth}"]
    assert sec1.line_start == 5
    assert "http" in sec1.code_languages
    assert sec1.http_examples
    assert "bearer" in sec1.auth_hints

    assert sec2.heading_path == ["Billing Docs", "Authentication {#auth}", "Error Codes"]
    assert sec2.has_tables is True
    assert sec2.json_examples_count == 1
    assert "bash" in sec2.code_languages
    # Comment inside bash fence must NOT become a new heading section
    assert "Not a Markdown heading" in sec2.section.content_text

    # Inline secrets in Markdown snippets must be redacted cleanly
    joined = "\n".join(s.section.content_text for s in res.sections)
    assert "MY_DOC_SECRET_TOKEN_999" not in joined
    assert "SECRET_IN_HTTP_BLOCK_123" not in joined


def test_markdown_unclosed_code_fence_warns_safely() -> None:
    md_doc = "# Partial Guide\n\n```json\n{\"status\": \"ok\"}\n"
    res = extract_markdown_document(md_doc.encode("utf-8"), filename="partial.md")
    assert len(res.sections) == 1
    assert any("Unclosed fenced code block" in w for w in res.warnings)


def test_markdown_rejects_empty_binary_html_disguised_and_oversized() -> None:
    with pytest.raises(ValidationDomainError, match="empty"):
        detect_and_validate_markdown_bytes(b"")

    with pytest.raises(ValidationDomainError, match="whitespace"):
        detect_and_validate_markdown_bytes(b"   \n\t  ")

    with pytest.raises(ValidationDomainError, match="null bytes"):
        detect_and_validate_markdown_bytes(b"# Title\x00binary")

    with pytest.raises(ValidationDomainError, match="UTF-8"):
        detect_and_validate_markdown_bytes(b"\xff\xfe# Title")

    with pytest.raises(ValidationDomainError, match="HTML document"):
        detect_and_validate_markdown_bytes(b"<!DOCTYPE html><html><body>Hi</body></html>")

    with pytest.raises(ValidationDomainError, match="exceeds maximum length"):
        detect_and_validate_markdown_bytes(b"# Hello\n" + (b"a" * 2000), max_chars=500)
