"""Safe worker-side PDF text, heading, table, and scanned-doc detector using pdfplumber."""

from __future__ import annotations

import io
import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pdfplumber
from pdfminer.pdfdocument import PDFEncryptionError, PDFPasswordIncorrect
from pdfminer.pdfparser import PDFSyntaxError
from pdfplumber.utils.exceptions import PdfminerException

from app.core.errors import ValidationDomainError
from app.services.ingestion.openapi_parser import ParsedDocSection

_MAX_MAGIC_SCAN_BYTES = 1024
_MONO_FONT_HINTS = ("courier", "mono", "consolas", "menlo", "code", "fixed")


@dataclass(slots=True)
class PdfParseResult:
    """Deterministic extraction summary produced from a single uploaded PDF document."""

    title: str
    page_count: int
    total_chars: int
    total_alnum_chars: int
    image_count: int
    needs_ocr_or_manual_review: bool
    sections: list[ParsedDocSection] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def looks_like_pdf_bytes(raw_bytes: bytes) -> bool:
    """Sniff PDF magic header safely within leading whitespace."""
    head = raw_bytes[:_MAX_MAGIC_SCAN_BYTES].lstrip()
    return head.startswith(b"%PDF-")


def validate_pdf_magic_bytes(raw_bytes: bytes, *, max_bytes: int) -> None:
    """Validate uploaded bytes strictly as a bounded, non-empty PDF stream."""
    if not raw_bytes:
        raise ValidationDomainError("Uploaded PDF file is empty.")
    if len(raw_bytes) > max_bytes:
        raise ValidationDomainError(
            f"Uploaded PDF exceeds maximum allowed size of {max_bytes} bytes."
        )
    if not looks_like_pdf_bytes(raw_bytes):
        raise ValidationDomainError(
            "Invalid PDF content: file header does not match '%PDF-' signature."
        )


def _group_words_into_lines(words: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    if not words:
        return []
    ordered = sorted(
        words,
        key=lambda w: (round(float(w.get("top", 0.0)), 1), float(w.get("x0", 0.0))),
    )
    lines: list[list[dict[str, Any]]] = []
    current_line: list[dict[str, Any]] = []
    current_top: float | None = None
    for word in ordered:
        top = float(word.get("top", 0.0))
        if current_top is None or abs(top - current_top) <= 3.0:
            current_line.append(word)
            if current_top is None:
                current_top = top
        else:
            lines.append(sorted(current_line, key=lambda w: float(w.get("x0", 0.0))))
            current_line = [word]
            current_top = top
    if current_line:
        lines.append(sorted(current_line, key=lambda w: float(w.get("x0", 0.0))))
    return lines


def _extract_heading_and_formatted_text(
    page: Any,
    *,
    page_number: int,
) -> tuple[str, str]:
    """Extract readable text preserving headings, monospace code blocks, and tables."""
    words_raw = page.extract_words(extra_attrs=["size", "fontname"]) or []
    sizes = [float(w["size"]) for w in words_raw if isinstance(w.get("size"), int | float)]
    median_size = statistics.median(sizes) if sizes else 0.0

    heading: str | None = None
    body_lines: list[str] = []

    if words_raw:
        grouped_lines = _group_words_into_lines(words_raw)
        in_code_block = False
        for line_words in grouped_lines:
            text_line = " ".join(str(w.get("text", "")).strip() for w in line_words).strip()
            if not text_line:
                continue

            line_sizes = [
                float(w["size"]) for w in line_words if isinstance(w.get("size"), int | float)
            ]
            avg_line_size = sum(line_sizes) / len(line_sizes) if line_sizes else 0.0
            fonts = [str(w.get("fontname", "")).lower() for w in line_words]
            is_mono = bool(fonts) and all(
                any(hint in font for hint in _MONO_FONT_HINTS) for font in fonts
            )

            is_large_heading = (
                median_size > 0
                and avg_line_size >= median_size * 1.18
                and len(text_line) <= 140
            )
            if is_large_heading:
                if in_code_block:
                    body_lines.append("```")
                    in_code_block = False
                if heading is None:
                    heading = text_line
                body_lines.append(f"## {text_line}")
            elif is_mono:
                if not in_code_block:
                    body_lines.append("```")
                    in_code_block = True
                body_lines.append(text_line)
            else:
                if in_code_block:
                    body_lines.append("```")
                    in_code_block = False
                body_lines.append(text_line)

        if in_code_block:
            body_lines.append("```")
    else:
        raw_text = page.extract_text() or ""
        for raw_line in raw_text.splitlines():
            cleaned = raw_line.strip()
            if cleaned:
                body_lines.append(cleaned)

    tables_markdown = _format_tables_markdown(page.extract_tables() or [])
    if tables_markdown:
        body_lines.extend(tables_markdown)

    if heading is None:
        heading = f"Page {page_number}"
        if body_lines:
            first_candidate = body_lines[0].lstrip("#").strip()
            if 3 <= len(first_candidate) <= 100 and not first_candidate.startswith(("```", "|")):
                heading = first_candidate

    return heading[:480], "\n".join(body_lines).strip()


def _format_tables_markdown(tables: list[list[list[str | None]]]) -> list[str]:
    """Convert extracted PDF tables into deterministic Markdown pipe tables."""
    lines: list[str] = []
    for table in tables:
        cleaned_rows: list[list[str]] = []
        for row in table:
            if not row:
                continue
            cells = [" ".join(str(cell or "").split()) for cell in row]
            if any(cells):
                cleaned_rows.append(cells)
        if not cleaned_rows:
            continue
        col_count = max(len(r) for r in cleaned_rows)
        padded = [r + [""] * (col_count - len(r)) for r in cleaned_rows]
        lines.append("")
        lines.append("| " + " | ".join(padded[0]) + " |")
        lines.append("| " + " | ".join(["---"] * col_count) + " |")
        for data_row in padded[1:]:
            lines.append("| " + " | ".join(data_row) + " |")
    return lines


def extract_pdf_document(
    raw_bytes: bytes,
    *,
    source_id: str,
    filename: str,
    max_pdf_bytes: int,
    max_pages: int,
    max_page_chars: int,
    max_total_chars: int,
    timeout_seconds: float,
    scanned_min_chars_per_page: int,
    abort_check: Callable[[], None] | None = None,
) -> PdfParseResult:
    """Parse a PDF safely page-by-page inside the worker with strict resource bounds."""
    del source_id
    validate_pdf_magic_bytes(raw_bytes, max_bytes=max_pdf_bytes)
    started = time.monotonic()

    try:
        with pdfplumber.open(io.BytesIO(raw_bytes)) as pdf:
            page_count = len(pdf.pages)
            if page_count == 0:
                raise ValidationDomainError("PDF document contains zero pages.")
            if page_count > max_pages:
                raise ValidationDomainError(
                    f"PDF page count ({page_count}) exceeds maximum allowed ({max_pages})."
                )

            sections: list[ParsedDocSection] = []
            warnings: list[str] = []
            total_chars = 0
            total_alnum_chars = 0
            total_images = 0

            for idx, page in enumerate(pdf.pages):
                if abort_check is not None:
                    abort_check()
                if (time.monotonic() - started) >= timeout_seconds:
                    raise ValidationDomainError(
                        f"PDF parsing exceeded time limit ({timeout_seconds:.1f}s)."
                    )

                page_number = idx + 1
                total_images += len(page.images or [])
                heading, page_text = _extract_heading_and_formatted_text(
                    page,
                    page_number=page_number,
                )

                if len(page_text) > max_page_chars:
                    raise ValidationDomainError(
                        f"PDF page {page_number} extracted text exceeds limit "
                        f"({max_page_chars} characters)."
                    )
                total_chars += len(page_text)
                if total_chars > max_total_chars:
                    raise ValidationDomainError(
                        f"PDF total extracted text exceeds limit ({max_total_chars} characters)."
                    )

                page_alnum = sum(1 for ch in page_text if ch.isalnum())
                total_alnum_chars += page_alnum

                if page_text:
                    sections.append(
                        ParsedDocSection(
                            section_order=len(sections),
                            section_key=f"page.{page_number}",
                            heading=heading,
                            schema_path=f"page={page_number}",
                            page_number=page_number,
                            content_text=page_text,
                        )
                    )
    except ValidationDomainError:
        raise
    except (PDFPasswordIncorrect, PDFEncryptionError) as exc:
        raise ValidationDomainError(
            "Encrypted or password-protected PDFs cannot be parsed."
        ) from exc
    except PdfminerException as exc:
        inner = exc.args[0] if exc.args else exc.__cause__
        if isinstance(inner, (PDFPasswordIncorrect, PDFEncryptionError)):
            raise ValidationDomainError(
                "Encrypted or password-protected PDFs cannot be parsed."
            ) from exc
        raise ValidationDomainError(
            f"Malformed or unreadable PDF document: {inner or exc}"
        ) from exc
    except (PDFSyntaxError, ValueError, TypeError, KeyError, RuntimeError, OSError) as exc:
        raise ValidationDomainError(f"Malformed or unreadable PDF document: {exc}") from exc

    avg_alnum_per_page = total_alnum_chars / page_count
    needs_ocr = total_alnum_chars == 0 or avg_alnum_per_page < scanned_min_chars_per_page
    if needs_ocr:
        warnings.append(
            "needs_ocr_or_manual_review: Little or no extractable text found; "
            "PDF appears scanned or image-only (OCR not enabled in Milestone 2.2)."
        )

    doc_title = sections[0].heading if sections else filename
    return PdfParseResult(
        title=doc_title,
        page_count=page_count,
        total_chars=total_chars,
        total_alnum_chars=total_alnum_chars,
        image_count=total_images,
        needs_ocr_or_manual_review=needs_ocr,
        sections=sections,
        warnings=warnings,
    )
