"""Safe deterministic HTML documentation parser built on BeautifulSoup html.parser."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup, Comment, Tag

from app.core.errors import ValidationDomainError
from app.core.logging import redact_string
from app.services.ingestion.openapi_parser import ParsedDocSection

_UNSAFE_TAGS = (
    "script",
    "style",
    "iframe",
    "object",
    "embed",
    "applet",
    "noscript",
    "svg",
    "canvas",
    "template",
    "form",
    "link",
    "meta",
    "base",
)
_HEADING_TAGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
_SAFE_ANCHOR_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")
_ENDPOINT_HINT_RE = re.compile(
    r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+((?:https?://[^\s`\"']+)?/[A-Za-z0-9_{}:./\-]*)",
    re.IGNORECASE,
)
_AUTH_HINT_RE = re.compile(
    r"\b(authentication|authorization|bearer|api[-_\s]?key|oauth|hmac|signature|x-api-key)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class HtmlSectionMeta:
    """Extracted HTML documentation section with heading path and optional anchor ID."""

    section: ParsedDocSection
    anchor_id: str | None
    heading_path: list[str]
    has_tables: bool
    code_blocks_count: int
    endpoint_hints: list[str]
    auth_hints: list[str]


@dataclass(slots=True)
class HtmlParseResult:
    """Extracted HTML sections and deterministic warnings."""

    title: str
    sections: list[HtmlSectionMeta] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def detect_and_validate_html_bytes(
    raw_bytes: bytes,
    *,
    max_chars: int = 2_000_000,
) -> str:
    """Validate uploaded or fetched bytes as bounded UTF-8 HTML text."""
    if not raw_bytes:
        raise ValidationDomainError("Uploaded HTML file is empty.")
    if b"\x00" in raw_bytes:
        raise ValidationDomainError("HTML file contains null bytes and cannot be binary.")

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationDomainError("HTML file must be valid UTF-8 text.") from exc

    if not text.strip():
        raise ValidationDomainError("Uploaded HTML file contains only whitespace.")
    if len(text) > max_chars:
        raise ValidationDomainError(
            f"HTML document exceeds maximum length of {max_chars} characters."
        )
    return text


def _clean_anchor(raw_id: object) -> str | None:
    if isinstance(raw_id, str):
        candidate = raw_id.strip()
        if candidate and len(candidate) <= 120 and _SAFE_ANCHOR_RE.match(candidate):
            return candidate
    return None


def _nearest_anchor(tag: Tag) -> str | None:
    anchor = _clean_anchor(tag.get("id"))
    if anchor:
        return anchor
    for parent in tag.parents:
        if isinstance(parent, Tag) and parent.name in {"section", "article", "main", "div"}:
            parent_anchor = _clean_anchor(parent.get("id"))
            if parent_anchor:
                return parent_anchor
    return None


def _format_html_table(table: Tag) -> str:
    rows_out: list[list[str]] = []
    for tr in table.find_all("tr"):
        cells = [
            " ".join(cell.get_text(" ", strip=True).split())
            for cell in tr.find_all(["th", "td"], recursive=False)
        ]
        if not cells:
            cells = [
                " ".join(cell.get_text(" ", strip=True).split())
                for cell in tr.find_all(["th", "td"])
            ]
        if any(cells):
            rows_out.append(cells)

    if not rows_out:
        return ""

    col_count = max(len(r) for r in rows_out)
    normalized = [r + [""] * (col_count - len(r)) for r in rows_out]
    header = "| " + " | ".join(normalized[0]) + " |"
    separator = "| " + " | ".join(["---"] * col_count) + " |"
    body = ["| " + " | ".join(row) + " |" for row in normalized[1:]]
    return "\n".join([header, separator, *body])


def _format_html_list(list_tag: Tag, *, ordered: bool) -> str:
    lines: list[str] = []
    idx = 0
    for li in list_tag.find_all("li", recursive=False):
        idx += 1
        item_text = " ".join(li.get_text(" ", strip=True).split())
        if not item_text:
            continue
        prefix = f"{idx}." if ordered else "-"
        lines.append(f"{prefix} {item_text}")
    return "\n".join(lines)


def _format_pre_block(pre_tag: Tag) -> str:
    code_child = pre_tag.find("code")
    lang = ""
    if isinstance(code_child, Tag):
        classes = code_child.get("class")
        if isinstance(classes, list):
            for cls in classes:
                cls_str = str(cls)
                if cls_str.startswith("language-"):
                    lang = cls_str.removeprefix("language-").strip().lower()
                    break
    raw_code = pre_tag.get_text("\n", strip=False).strip("\r\n")
    return f"```{lang}\n{raw_code}\n```"


def extract_html_document(
    raw_bytes: bytes,
    *,
    filename: str,
    max_chars: int = 2_000_000,
) -> HtmlParseResult:
    """Safely parse static HTML using `html.parser` with scripts/styles/iframes stripped."""
    html_text = detect_and_validate_html_bytes(raw_bytes, max_chars=max_chars)
    soup = BeautifulSoup(html_text, "html.parser")

    stripped_unsafe_count = 0
    for comment in soup.find_all(string=lambda node: isinstance(node, Comment)):
        comment.extract()

    for unsafe in soup.find_all(list(_UNSAFE_TAGS)):
        stripped_unsafe_count += 1
        unsafe.decompose()

    title_tag = soup.find("title")
    title_text = title_tag.get_text(" ", strip=True) if isinstance(title_tag, Tag) else ""
    if title_tag is not None and isinstance(title_tag, Tag):
        title_tag.decompose()

    warnings: list[str] = [
        "html_sections_only: HTML documentation is extracted into anchor-indexed sections "
        "without executing scripts; unified ServiceSpec enrichment is deferred."
    ]
    if stripped_unsafe_count > 0:
        warnings.append(
            f"Stripped {stripped_unsafe_count} unsafe or non-documentation HTML element(s) "
            "(script/style/iframe/etc.)."
        )

    root: Tag = soup.body if isinstance(soup.body, Tag) else soup

    heading_stack: list[tuple[int, str]] = []
    current_path: list[str] = [title_text or filename]
    current_anchor: str | None = None
    current_blocks: list[str] = []
    current_has_tables = False
    current_code_count = 0
    first_h1: str | None = None
    sections: list[HtmlSectionMeta] = []

    def _flush() -> None:
        nonlocal current_has_tables, current_code_count
        if not current_blocks:
            return
        joined = redact_string("\n\n".join(current_blocks)).strip()
        if not joined:
            current_blocks.clear()
            current_has_tables = False
            current_code_count = 0
            return

        ep_hints: list[str] = []
        auth_hints: list[str] = []
        for match in _ENDPOINT_HINT_RE.finditer(joined):
            ep = f"{match.group(1).upper()} {match.group(2)}"
            if ep not in ep_hints:
                ep_hints.append(ep)
        for match in _AUTH_HINT_RE.finditer(joined):
            hint = match.group(1).lower()
            if hint not in auth_hints:
                auth_hints.append(hint)

        idx = len(sections)
        pointer_str = f"#{current_anchor}" if current_anchor else f"section[{idx}]"
        sec = ParsedDocSection(
            section_order=idx,
            section_key=f"html.{current_anchor or idx}",
            heading=" / ".join(current_path)[:500],
            schema_path=pointer_str,
            content_text=joined,
        )
        sections.append(
            HtmlSectionMeta(
                section=sec,
                anchor_id=current_anchor,
                heading_path=list(current_path),
                has_tables=current_has_tables,
                code_blocks_count=current_code_count,
                endpoint_hints=ep_hints,
                auth_hints=auth_hints,
            )
        )
        current_blocks.clear()
        current_has_tables = False
        current_code_count = 0

    block_tags = ("h1", "h2", "h3", "h4", "h5", "h6", "p", "pre", "table", "ul", "ol", "blockquote")
    for el in root.find_all(list(block_tags)):
        if not isinstance(el, Tag):
            continue
        # Skip nested elements already handled by an outer pre/table/ul/ol
        if any(
            isinstance(p, Tag) and p.name in {"pre", "table", "ul", "ol"}
            for p in el.parents
        ):
            continue

        tag_name = el.name.lower()
        if tag_name in _HEADING_TAGS:
            heading_txt = " ".join(el.get_text(" ", strip=True).split())
            if not heading_txt:
                continue
            _flush()
            level = _HEADING_TAGS[tag_name]
            if tag_name == "h1" and first_h1 is None:
                first_h1 = heading_txt
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, redact_string(heading_txt)))
            current_path = [item[1] for item in heading_stack]
            current_anchor = _nearest_anchor(el)
            current_blocks.append(f"{'#' * level} {heading_txt}")
        elif tag_name == "pre":
            block = _format_pre_block(el)
            if block.strip():
                if current_anchor is None:
                    current_anchor = _nearest_anchor(el)
                current_blocks.append(block)
                current_code_count += 1
        elif tag_name == "table":
            table_md = _format_html_table(el)
            if table_md:
                if current_anchor is None:
                    current_anchor = _nearest_anchor(el)
                current_blocks.append(table_md)
                current_has_tables = True
        elif tag_name in {"ul", "ol"}:
            list_md = _format_html_list(el, ordered=(tag_name == "ol"))
            if list_md:
                if current_anchor is None:
                    current_anchor = _nearest_anchor(el)
                current_blocks.append(list_md)
        else:
            txt = " ".join(el.get_text(" ", strip=True).split())
            if txt:
                if current_anchor is None:
                    current_anchor = _nearest_anchor(el)
                current_blocks.append(txt)

    _flush()

    if not sections:
        fallback_txt = redact_string(" ".join(root.get_text(" ", strip=True).split()))
        if not fallback_txt:
            raise ValidationDomainError(
                "HTML document contains no extractable documentation text "
                "after stripping unsafe elements."
            )
        sections.append(
            HtmlSectionMeta(
                section=ParsedDocSection(
                    section_order=0,
                    section_key="html.0",
                    heading=(title_text or filename)[:500],
                    schema_path="section[0]",
                    content_text=fallback_txt,
                ),
                anchor_id=None,
                heading_path=[title_text or filename],
                has_tables=False,
                code_blocks_count=0,
                endpoint_hints=[],
                auth_hints=[],
            )
        )

    doc_title = title_text or first_h1 or filename
    return HtmlParseResult(
        title=redact_string(doc_title),
        sections=sections,
        warnings=warnings,
    )
