"""Deterministic Markdown documentation parser with line ranges, tables, and examples."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from app.core.errors import ValidationDomainError
from app.core.logging import redact_string
from app.services.ingestion.openapi_parser import ParsedDocSection

_ATX_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)(?:\s+#+)?\s*$")
_FENCE_OPEN_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})\s*([A-Za-z0-9_.\-]*)\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$")
_ENDPOINT_HINT_RE = re.compile(
    r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+((?:https?://[^\s`\"']+)?/[A-Za-z0-9_{}:./\-]*)",
    re.IGNORECASE,
)
_AUTH_HINT_RE = re.compile(
    r"\b(authentication|authorization|bearer|api[-_\s]?key|oauth|hmac|signature|x-api-key)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class MarkdownSectionMeta:
    """Line range, heading hierarchy, and extracted signal metadata for one Markdown section."""

    section: ParsedDocSection
    line_start: int
    line_end: int
    heading_path: list[str]
    code_languages: list[str]
    json_examples_count: int
    http_examples: list[str]
    has_tables: bool
    endpoint_hints: list[str]
    auth_hints: list[str]


@dataclass(slots=True)
class MarkdownParseResult:
    """Extracted Markdown sections and deterministic documentation warnings."""

    title: str
    total_lines: int
    sections: list[MarkdownSectionMeta] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def looks_like_html_document(text: str) -> bool:
    """Return True if text appears to be an HTML document rather than Markdown."""
    head = text.lstrip()[:512].lower()
    return head.startswith(("<!doctype html", "<html", "<head", "<body"))


def detect_and_validate_markdown_bytes(
    raw_bytes: bytes,
    *,
    max_chars: int = 1_000_000,
) -> str:
    """Validate uploaded or fetched bytes as bounded UTF-8 Markdown text."""
    if not raw_bytes:
        raise ValidationDomainError("Uploaded Markdown file is empty.")
    if b"\x00" in raw_bytes:
        raise ValidationDomainError("Markdown file contains null bytes and cannot be binary.")

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationDomainError("Markdown file must be valid UTF-8 text.") from exc

    if not text.strip():
        raise ValidationDomainError("Uploaded Markdown file contains only whitespace.")
    if len(text) > max_chars:
        raise ValidationDomainError(
            f"Markdown document exceeds maximum length of {max_chars} characters."
        )
    if looks_like_html_document(text):
        raise ValidationDomainError(
            "Markdown upload appears to be an HTML document; upload as '.html' instead."
        )
    return text


def _analyze_section_signals(
    lines: list[str],
    *,
    section_line_start: int,
    warnings: list[str],
) -> tuple[str, list[str], int, list[str], bool, list[str], list[str]]:
    """Inspect static section lines for code blocks, JSON, HTTP calls, tables, and hints."""
    sanitized_lines: list[str] = []
    code_langs: list[str] = []
    json_examples_count = 0
    http_examples: list[str] = []
    endpoint_hints: list[str] = []
    auth_hints: list[str] = []
    has_tables = False

    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_lang = ""
    fence_buffer: list[str] = []

    for idx, raw_line in enumerate(lines):
        if not in_fence:
            open_match = _FENCE_OPEN_RE.match(raw_line)
            if open_match:
                in_fence = True
                fence_token = open_match.group(1)
                fence_char = fence_token[0]
                fence_len = len(fence_token)
                fence_lang = open_match.group(2).strip().lower()
                if fence_lang and fence_lang not in code_langs:
                    code_langs.append(fence_lang)
                fence_buffer = []
                sanitized_lines.append(raw_line)
                continue

            if _TABLE_SEP_RE.match(raw_line) and idx > 0 and "|" in lines[idx - 1]:
                has_tables = True

            safe_line = redact_string(raw_line)
            sanitized_lines.append(safe_line)
            for ep_m in _ENDPOINT_HINT_RE.finditer(safe_line):
                ep = f"{ep_m.group(1).upper()} {ep_m.group(2)}"
                if ep not in endpoint_hints:
                    endpoint_hints.append(ep)
            for auth_m in _AUTH_HINT_RE.finditer(safe_line):
                hint = auth_m.group(1).lower()
                if hint not in auth_hints:
                    auth_hints.append(hint)
        else:
            stripped = raw_line.strip()
            is_closing = (
                bool(stripped)
                and set(stripped) == {fence_char}
                and len(stripped) >= fence_len
            )
            if is_closing:
                in_fence = False
                block_text = redact_string("\n".join(fence_buffer))
                if fence_lang in {"json", "jsonc"} or (
                    not fence_lang and block_text.lstrip().startswith(("{", "["))
                ):
                    try:
                        json.loads("\n".join(fence_buffer))
                        json_examples_count += 1
                    except json.JSONDecodeError:
                        pass
                if fence_lang in {"http", "bash", "sh", "shell", "curl"} or any(
                    kw in block_text for kw in ("curl ", "HTTP/1.", "GET ", "POST ", "PUT ")
                ):
                    first_sig = next(
                        (ln.strip() for ln in block_text.splitlines() if ln.strip()),
                        "",
                    )
                    if first_sig and first_sig not in http_examples:
                        http_examples.append(first_sig[:180])
                for ep_m in _ENDPOINT_HINT_RE.finditer(block_text):
                    ep = f"{ep_m.group(1).upper()} {ep_m.group(2)}"
                    if ep not in endpoint_hints:
                        endpoint_hints.append(ep)
                for auth_m in _AUTH_HINT_RE.finditer(block_text):
                    hint = auth_m.group(1).lower()
                    if hint not in auth_hints:
                        auth_hints.append(hint)
                sanitized_lines.append(raw_line)
            else:
                fence_buffer.append(raw_line)
                sanitized_lines.append(redact_string(raw_line))

    if in_fence:
        warnings.append(
            f"Unclosed fenced code block detected in section starting at line "
            f"{section_line_start}; treated as literal non-executable text."
        )

    return (
        "\n".join(sanitized_lines).strip(),
        code_langs,
        json_examples_count,
        http_examples,
        has_tables,
        endpoint_hints,
        auth_hints,
    )


def extract_markdown_document(
    raw_bytes: bytes,
    *,
    filename: str,
    max_chars: int = 1_000_000,
) -> MarkdownParseResult:
    """Parse Markdown bytes deterministically into heading- and line-indexed sections."""
    text = detect_and_validate_markdown_bytes(raw_bytes, max_chars=max_chars)
    lines = text.splitlines()
    warnings: list[str] = [
        "markdown_sections_only: Markdown content is indexed by heading and line range; "
        "unified ServiceSpec enrichment is deferred until multi-source enrichment."
    ]

    heading_stack: list[tuple[int, str]] = []
    current_path: list[str] = [filename]
    current_start = 1
    current_lines: list[str] = []
    doc_title: str | None = None
    sections: list[MarkdownSectionMeta] = []

    in_fence = False
    fence_char = ""
    fence_len = 0

    def _flush_section(end_line: int) -> None:
        if end_line < current_start:
            return
        if not any(ln.strip() for ln in current_lines):
            return
        (
            cleaned_text,
            code_langs,
            json_count,
            http_examples,
            has_tables,
            ep_hints,
            auth_hints,
        ) = _analyze_section_signals(
            current_lines,
            section_line_start=current_start,
            warnings=warnings,
        )
        if not cleaned_text:
            return
        heading_label = " / ".join(current_path)
        pointer_str = f"lines:{current_start}-{end_line}"
        parsed_sec = ParsedDocSection(
            section_order=len(sections),
            section_key=f"md.L{current_start}-L{end_line}",
            heading=heading_label[:500],
            schema_path=pointer_str,
            content_text=cleaned_text,
        )
        sections.append(
            MarkdownSectionMeta(
                section=parsed_sec,
                line_start=current_start,
                line_end=end_line,
                heading_path=list(current_path),
                code_languages=code_langs,
                json_examples_count=json_count,
                http_examples=http_examples,
                has_tables=has_tables,
                endpoint_hints=ep_hints,
                auth_hints=auth_hints,
            )
        )

    for idx, line in enumerate(lines, start=1):
        if not in_fence:
            open_match = _FENCE_OPEN_RE.match(line)
            if open_match:
                in_fence = True
                token = open_match.group(1)
                fence_char = token[0]
                fence_len = len(token)
                current_lines.append(line)
                continue

            heading_match = _ATX_HEADING_RE.match(line)
            if heading_match:
                _flush_section(idx - 1)
                level = len(heading_match.group(1))
                clean_title = redact_string(heading_match.group(2).strip())
                if doc_title is None and clean_title:
                    doc_title = clean_title
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                heading_stack.append((level, clean_title or f"Section {len(sections) + 1}"))
                current_path = [entry[1] for entry in heading_stack]
                current_start = idx
                current_lines = [line]
                continue
        else:
            stripped = line.strip()
            if bool(stripped) and set(stripped) == {fence_char} and len(stripped) >= fence_len:
                in_fence = False

        current_lines.append(line)

    _flush_section(len(lines))

    if not sections:
        raise ValidationDomainError("Markdown document contains no extractable sections.")

    return MarkdownParseResult(
        title=doc_title or filename,
        total_lines=len(lines),
        sections=sections,
        warnings=warnings,
    )
