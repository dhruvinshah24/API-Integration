"""Unit tests for safe PDF extraction, heading/table formatting, scanned detection, and limits."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.errors import ValidationDomainError
from app.services.ingestion.pdf_parser import (
    extract_pdf_document,
    looks_like_pdf_bytes,
    validate_pdf_magic_bytes,
)


def _escape_pdf_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_synthetic_pdf(
    pages_ops: list[str],
    *,
    encrypt_dict: bool = False,
) -> bytes:
    """Build a valid deterministic PDF 1.4 byte stream from per-page content streams."""
    # Objects:
    # 1: Catalog, 2: Pages, 3: Helvetica (/F1), 4: Courier (/F2),
    # optional last obj: /Encrypt dict if encrypt_dict=True,
    # followed by (Page i, Content i) pairs.
    objects: list[bytes] = []

    page_obj_start = 5
    page_ids = [page_obj_start + i * 2 for i in range(len(pages_ops))]
    kids_str = " ".join(f"{pid} 0 R" for pid in page_ids)

    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    pages_obj = f"<< /Type /Pages /Count {len(pages_ops)} /Kids [ {kids_str} ] >>"
    objects.append(pages_obj.encode("ascii"))
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>")

    for i, stream_src in enumerate(pages_ops):
        content_id = page_obj_start + i * 2 + 1
        page_dict = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> "
            f"/Contents {content_id} 0 R >>"
        ).encode("ascii")
        stream_bytes = stream_src.encode("latin-1")
        content_obj = (
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream"
        )
        objects.append(page_dict)
        objects.append(content_obj)

    encrypt_obj_id: int | None = None
    if encrypt_dict:
        encrypt_obj_id = len(objects) + 1
        # Standard RC4/AES-like Encrypt dictionary markers triggering pdfminer PDFPasswordIncorrect
        objects.append(
            b"<< /Filter /Standard /V 2 /R 3 /Length 128 /P -4 "
            b"/O <0123456789ABCDEF0123456789ABCDEF0123456789ABCDEF0123456789ABCDEF> "
            b"/U <FEDCBA9876543210FEDCBA9876543210FEDCBA9876543210FEDCBA9876543210> >>"
        )

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for obj_id, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{obj_id} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    encrypt_ref = f" /Encrypt {encrypt_obj_id} 0 R" if encrypt_obj_id is not None else ""
    out.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R"
            f" /ID [<0011223344556677> <0011223344556677>]{encrypt_ref} >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(out)


def _page_with_text_and_table() -> str:
    heading = _escape_pdf_text("Authentication Overview")
    body = _escape_pdf_text("Send API requests using Bearer tokens over HTTPS.")
    code = _escape_pdf_text('curl -H "Authorization: Bearer tok_test" https://api.mock/v1')
    # Draw bordered 2x2 table grid so the PDF parser detects cell boundaries
    ops = [
        f"BT /F1 18 Tf 50 740 Td ({heading}) Tj ET",
        f"BT /F1 11 Tf 50 705 Td ({body}) Tj ET",
        f"BT /F2 10 Tf 50 680 Td ({code}) Tj ET",
        # Outer & inner grid lines from x=[50,200,400], y=[640,615,590]
        "1 w 50 590 350 50 re S",
        "200 590 m 200 640 l S",
        "50 615 m 400 615 l S",
        f"BT /F1 10 Tf 58 623 Td ({_escape_pdf_text('Header')}) Tj ET",
        f"BT /F1 10 Tf 208 623 Td ({_escape_pdf_text('Requirement')}) Tj ET",
        f"BT /F1 10 Tf 58 598 Td ({_escape_pdf_text('X-API-Key')}) Tj ET",
        f"BT /F1 10 Tf 208 598 Td ({_escape_pdf_text('Required')}) Tj ET",
    ]
    return "\n".join(ops)


def test_extracts_multipage_pdf_headings_code_and_tables() -> None:
    page1 = _page_with_text_and_table()
    page2 = "\n".join(
        [
            f"BT /F1 18 Tf 50 740 Td ({_escape_pdf_text('Charges Endpoint')}) Tj ET",
            "BT /F1 11 Tf 50 705 Td "
            f"({_escape_pdf_text('POST /v1/charges creates a payment ledger entry cleanly.')}) "
            "Tj ET",
        ]
    )
    pdf_bytes = build_synthetic_pdf([page1, page2])

    res = extract_pdf_document(
        pdf_bytes,
        source_id="src-pdf-1",
        filename="billing-guide.pdf",
        max_pdf_bytes=1_000_000,
        max_pages=250,
        max_page_chars=50_000,
        max_total_chars=500_000,
        timeout_seconds=15.0,
        scanned_min_chars_per_page=20,
    )

    assert res.page_count == 2
    assert res.needs_ocr_or_manual_review is False
    assert res.warnings == []
    assert len(res.sections) == 2

    sec1, sec2 = res.sections
    assert sec1.page_number == 1
    assert sec1.schema_path == "page=1"
    assert sec1.heading == "Authentication Overview"
    assert "```" in sec1.content_text
    assert "| Header | Requirement |" in sec1.content_text
    assert "| X-API-Key | Required |" in sec1.content_text

    assert sec2.page_number == 2
    assert sec2.schema_path == "page=2"
    assert sec2.heading == "Charges Endpoint"
    assert "POST /v1/charges" in sec2.content_text


def test_detects_scanned_image_only_pdf_without_inventing_content() -> None:
    scanned_bytes = build_synthetic_pdf([
        "q 400 0 0 400 0 0 cm BI /W 1 /H 1 /CS /RGB /BPC 8 /F /ASCIIHexDecode "
        "ID FFFFFF> EI Q"
    ])

    res = extract_pdf_document(
        scanned_bytes,
        source_id="src-scan",
        filename="scanned-api.pdf",
        max_pdf_bytes=1_000_000,
        max_pages=250,
        max_page_chars=50_000,
        max_total_chars=500_000,
        timeout_seconds=15.0,
        scanned_min_chars_per_page=30,
    )

    assert res.page_count == 1
    assert res.total_alnum_chars == 0
    assert res.needs_ocr_or_manual_review is True
    assert res.sections == []
    assert any("needs_ocr_or_manual_review" in w for w in res.warnings)


def test_rejects_empty_zero_page_malformed_disguised_and_encrypted_pdfs() -> None:
    # Empty 0-page PDF
    empty_pdf = build_synthetic_pdf([])
    with pytest.raises(ValidationDomainError, match="zero pages"):
        extract_pdf_document(
            empty_pdf,
            source_id="s1",
            filename="empty.pdf",
            max_pdf_bytes=1_000_000,
            max_pages=250,
            max_page_chars=50_000,
            max_total_chars=500_000,
            timeout_seconds=10.0,
            scanned_min_chars_per_page=20,
        )

    # Disguised HTML pretending to be PDF
    assert looks_like_pdf_bytes(b"<html><body>not pdf</body></html>") is False
    with pytest.raises(ValidationDomainError, match="%PDF-"):
        validate_pdf_magic_bytes(b"<html>fake</html>", max_bytes=100_000)

    # Malformed PDF body
    with pytest.raises(ValidationDomainError, match="Malformed or unreadable PDF"):
        extract_pdf_document(
            b"%PDF-1.4\n1 0 obj\n<< /Broken",
            source_id="s2",
            filename="bad.pdf",
            max_pdf_bytes=1_000_000,
            max_pages=250,
            max_page_chars=50_000,
            max_total_chars=500_000,
            timeout_seconds=10.0,
            scanned_min_chars_per_page=20,
        )

    # Encrypted / password-protected PDF
    encrypted_pdf = build_synthetic_pdf(
        [f"BT /F1 12 Tf 50 700 Td ({_escape_pdf_text('Secret')}) Tj ET"],
        encrypt_dict=True,
    )
    with pytest.raises(ValidationDomainError, match="Encrypted or password-protected"):
        extract_pdf_document(
            encrypted_pdf,
            source_id="s3",
            filename="locked.pdf",
            max_pdf_bytes=1_000_000,
            max_pages=250,
            max_page_chars=50_000,
            max_total_chars=500_000,
            timeout_seconds=10.0,
            scanned_min_chars_per_page=20,
        )


def test_enforces_size_page_count_char_and_timeout_limits(tmp_path: Path) -> None:
    del tmp_path
    pages = [
        f"BT /F1 11 Tf 50 700 Td ({_escape_pdf_text('Sample API page line content ' * 3)}) Tj ET"
        for _ in range(4)
    ]
    four_page_pdf = build_synthetic_pdf(pages)

    # Oversized bytes
    with pytest.raises(ValidationDomainError, match="maximum allowed size"):
        extract_pdf_document(
            four_page_pdf,
            source_id="s",
            filename="big.pdf",
            max_pdf_bytes=100,
            max_pages=250,
            max_page_chars=50_000,
            max_total_chars=500_000,
            timeout_seconds=10.0,
            scanned_min_chars_per_page=10,
        )

    # Exceeds max_pages
    with pytest.raises(ValidationDomainError, match="page count"):
        extract_pdf_document(
            four_page_pdf,
            source_id="s",
            filename="many.pdf",
            max_pdf_bytes=1_000_000,
            max_pages=3,
            max_page_chars=50_000,
            max_total_chars=500_000,
            timeout_seconds=10.0,
            scanned_min_chars_per_page=10,
        )

    # Exceeds per-page character cap
    with pytest.raises(ValidationDomainError, match="page 1 extracted text exceeds"):
        extract_pdf_document(
            four_page_pdf,
            source_id="s",
            filename="dense.pdf",
            max_pdf_bytes=1_000_000,
            max_pages=10,
            max_page_chars=25,
            max_total_chars=500_000,
            timeout_seconds=10.0,
            scanned_min_chars_per_page=10,
        )

    # Exceeds total character cap across pages
    with pytest.raises(ValidationDomainError, match="total extracted text exceeds"):
        extract_pdf_document(
            four_page_pdf,
            source_id="s",
            filename="long.pdf",
            max_pdf_bytes=1_000_000,
            max_pages=10,
            max_page_chars=500,
            max_total_chars=150,
            timeout_seconds=10.0,
            scanned_min_chars_per_page=10,
        )

    # Exceeds timeout_seconds
    with pytest.raises(ValidationDomainError, match="time limit"):
        extract_pdf_document(
            four_page_pdf,
            source_id="s",
            filename="slow.pdf",
            max_pdf_bytes=1_000_000,
            max_pages=10,
            max_page_chars=50_000,
            max_total_chars=500_000,
            timeout_seconds=0.0,
            scanned_min_chars_per_page=10,
        )


def test_ruled_pdf_keeps_separate_tables_and_discards_borderless_rows() -> None:
    raw = build_synthetic_pdf(["\n".join([
        "10 700 100 20 re S", "110 700 100 20 re S",
        "10 600 100 20 re S", "110 600 100 20 re S",
        "BT /F1 10 Tf 14 706 Td (First) Tj ET",
        "BT /F1 10 Tf 114 706 Td (One) Tj ET",
        "BT /F1 10 Tf 14 656 Td (Between) Tj ET",
        "BT /F1 10 Tf 14 606 Td (Second) Tj ET",
        "BT /F1 10 Tf 114 606 Td (Two) Tj ET",
    ])])
    result = extract_pdf_document(
        raw, source_id="sample", filename="tables.pdf", max_pdf_bytes=50000,
        max_pages=1, max_page_chars=500, max_total_chars=500,
        timeout_seconds=10, scanned_min_chars_per_page=1,
    )
    content = result.sections[0].content_text
    assert "| First | One |" in content and "| Second | Two |" in content
    assert "Between" in content and "| Between" not in content
    assert content.count("| --- | --- |") == 2
