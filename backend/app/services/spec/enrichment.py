"""Deterministic, bounded fact extraction from PDF, Markdown, and HTML doc sections."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from app.core.logging import redact_string
from app.schemas.documentation import (
    ApiConstraintSpec,
    AuthSchemeSpec,
    BaseUrlSpec,
    DocSourceType,
    EndpointSpec,
    ErrorFormatSpec,
    EvidenceRef,
    FactConfidence,
    PaginationSpec,
    ParameterSpec,
    RateLimitSpec,
    RequestBodySpec,
    ResponseSpec,
)
from app.services.ingestion.html_parser import HtmlParseResult
from app.services.ingestion.markdown_parser import MarkdownParseResult
from app.services.ingestion.pdf_parser import PdfParseResult

_EXPLICIT_ENDPOINT_LINE_RE = re.compile(
    r"^\s*(?:(?:#{1,6}|[-*]|\d+\.)\s+)?`?(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+"
    r"((?:https?://[^\s`\"']+)?/[A-Za-z0-9_{}:./\-]+)`?"
    r"(?:\s+HTTP/[0-9.]+)?(?:\s+.*)?$",
    re.MULTILINE,
)
_EXPLICIT_TABLE_ENDPOINT_RE = re.compile(
    r"^\|\s*(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s*\|\s*`?(/[A-Za-z0-9_{}:./\-]+)`?\s*\|",
    re.MULTILINE | re.IGNORECASE,
)
_CURL_ENDPOINT_RE = re.compile(
    r"\bcurl\s+(?:.*?-X\s+)?(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+"
    r"['\"]?(https?://[A-Za-z0-9.\-:\[\]]+)(/[A-Za-z0-9_{}:./\-?=&%]*)['\"]?",
    re.IGNORECASE,
)
_LABELLED_BASE_URL_RE = re.compile(
    r"(?:Base\s*URL|Server\s*URL|API\s*Base|Production\s*URL|Sandbox\s*URL|Endpoint\s*Base)"
    r"\s*[:\-]\s*`?(https?://[A-Za-z0-9.\-:\[\]]+(?:/[A-Za-z0-9_.\-/]*)?)`?",
    re.IGNORECASE,
)
_RATE_LIMIT_RE = re.compile(
    r"\b(\d[\d,]*)\s*(?:requests?|req|calls?)\s*(?:per|/)\s*"
    r"(second|sec|s|minute|min|m|hour|hr|h|day|d)\b",
    re.IGNORECASE,
)
_REQUIRED_HEADER_RE = re.compile(
    r"(?:Required\s+Header\s*[:\-]\s*`?([A-Za-z][A-Za-z0-9\-_]*)`?|"
    r"`?([A-Za-z][A-Za-z0-9\-_]*)`?\s+(?:header\s+is\s+(?:required|mandatory)|"
    r"is\s+a\s+required\s+header))",
    re.IGNORECASE,
)
_TABLE_REQUIRED_HEADER_RE = re.compile(
    r"^\|\s*`?([A-Za-z][A-Za-z0-9\-_]*)`?\s*\|\s*(?:header|yes|true|required)\s*"
    r"(?:\|\s*(?:yes|true|required)\s*)?\|",
    re.MULTILINE | re.IGNORECASE,
)
_API_KEY_HEADER_RE = re.compile(
    r"\b(X-(?!Idempotency|Partition|Sort|RateLimit|Request|Correlation)[A-Za-z0-9\-]*"
    r"(?:Key|Token)|Api-Key)\b",
    re.IGNORECASE,
)
_FENCED_JSON_RE = re.compile(r"```jsonc?\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)
_STATUS_CODE_RE = re.compile(r"\b([245]\d{2})\b")
_PATH_COLON_PARAM_RE = re.compile(r":([A-Za-z_][A-Za-z0-9_]*)")
_PATH_BRACE_PARAM_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")

_WINDOW_NORMALIZATION = {
    "s": "second",
    "sec": "second",
    "second": "second",
    "m": "minute",
    "min": "minute",
    "minute": "minute",
    "h": "hour",
    "hr": "hour",
    "hour": "hour",
    "d": "day",
    "day": "day",
}

_SENSITIVE_FIELD_RE = re.compile(
    r"(password|secret|token|api[-_]?key|apikey|authorization|credential)",
    re.IGNORECASE,
)


@dataclass(slots=True)
class EnrichedTextDocResult:
    """Structured facts and full section provenance extracted from PDF/Markdown/HTML docs."""

    title: str
    api_version: str
    description: str | None
    source_format: DocSourceType
    source_id: str
    filename: str
    origin_kind: str
    origin_url: str | None = None
    base_urls: list[BaseUrlSpec] = field(default_factory=list)
    auth_schemes: list[AuthSchemeSpec] = field(default_factory=list)
    endpoints: list[EndpointSpec] = field(default_factory=list)
    required_headers: list[ParameterSpec] = field(default_factory=list)
    rate_limits: list[RateLimitSpec] = field(default_factory=list)
    pagination: list[PaginationSpec] = field(default_factory=list)
    error_formats: list[ErrorFormatSpec] = field(default_factory=list)
    constraints: list[ApiConstraintSpec] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    documentation_references: list[EvidenceRef] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _SectionInput:
    """Normalized adapter view across PDF, Markdown, and HTML parsed sections."""

    heading: str
    schema_path: str
    content_text: str
    page_number: int | None = None
    line_start: int | None = None
    line_end: int | None = None
    anchor: str | None = None


def _extraction_method_for_format(fmt: DocSourceType) -> str:
    if fmt == "pdf":
        return "pdf_text_pattern"
    if fmt == "markdown":
        return "markdown_heading_pattern"
    return "html_dom_pattern"


def _infer_json_schema_safe(value: Any, *, depth: int = 0) -> dict[str, Any]:
    if depth > 8:
        return {"type": "object"}
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, int):
        return {"type": "integer"}
    if isinstance(value, float):
        return {"type": "number"}
    if isinstance(value, str):
        return {"type": "string"}
    if isinstance(value, list):
        item_schema = _infer_json_schema_safe(value[0], depth=depth + 1) if value else {}
        return {"type": "array", "items": item_schema}
    if isinstance(value, dict):
        props: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            props[key_str] = (
                {"type": "string"}
                if _SENSITIVE_FIELD_RE.search(key_str)
                else _infer_json_schema_safe(v, depth=depth + 1)
            )
        return {"type": "object", "properties": props}
    return {"type": "string"}


def _clean_base_url(raw_url: str) -> str | None:
    split = urlsplit(redact_string(raw_url.strip().rstrip(".,;)")))
    if not split.scheme or not split.netloc:
        return None
    netloc = split.netloc.rsplit("@", 1)[-1]
    base_path = split.path.rstrip("/")
    return f"{split.scheme.lower()}://{netloc}{base_path}"


def _build_evidence_ref(
    *,
    sec: _SectionInput,
    source_id: str,
    filename: str,
    fmt: DocSourceType,
    origin_kind: str,
    origin_url: str | None,
    confidence: FactConfidence,
    excerpt: str | None = None,
) -> EvidenceRef:
    raw_excerpt = excerpt if excerpt is not None else sec.content_text
    cleaned_excerpt = redact_string(raw_excerpt).strip()[:360] or None
    return EvidenceRef(
        source_id=source_id,
        filename=filename,
        format=fmt,
        schema_path=sec.schema_path,
        page_number=sec.page_number,
        line_start=sec.line_start,
        line_end=sec.line_end,
        anchor=sec.anchor,
        heading=sec.heading,
        origin_kind=origin_kind,
        origin_url=origin_url,
        extraction_method=_extraction_method_for_format(fmt),
        confidence=confidence,
        excerpt=cleaned_excerpt,
    )


def _extract_section_endpoints(
    *,
    sec: _SectionInput,
    source_id: str,
    filename: str,
    fmt: DocSourceType,
    origin_kind: str,
    origin_url: str | None,
    default_ep_confidence: FactConfidence,
    base_urls_out: list[BaseUrlSpec],
) -> list[EndpointSpec]:
    """Extract only explicit HTTP `METHOD /path` definitions without promoting vague prose."""
    found: dict[tuple[str, str], EndpointSpec] = {}
    text = sec.content_text

    matches: list[tuple[str, str, str | None]] = []
    for m in _EXPLICIT_ENDPOINT_LINE_RE.finditer(text):
        matches.append((m.group(1).upper(), m.group(2), None))
    for m in _EXPLICIT_TABLE_ENDPOINT_RE.finditer(text):
        matches.append((m.group(1).upper(), m.group(2), None))
    for m in _CURL_ENDPOINT_RE.finditer(text):
        matches.append((m.group(1).upper(), m.group(3), m.group(2)))

    if not matches:
        return []

    # Parse fenced JSON examples in the section once (inferred schemas)
    json_schemas: list[dict[str, Any]] = []
    for jm in _FENCED_JSON_RE.finditer(text):
        try:
            loaded = json.loads(jm.group(1))
        except json.JSONDecodeError:
            continue
        if isinstance(loaded, (dict, list)):
            json_schemas.append(_infer_json_schema_safe(loaded))

    status_codes = list(dict.fromkeys(_STATUS_CODE_RE.findall(text)))

    for method, raw_target, explicit_base in matches:
        split_target = urlsplit(raw_target)
        if split_target.scheme and split_target.netloc:
            clean_srv = _clean_base_url(f"{split_target.scheme}://{split_target.netloc}")
            if clean_srv:
                base_ev = _build_evidence_ref(
                    sec=sec,
                    source_id=source_id,
                    filename=filename,
                    fmt=fmt,
                    origin_kind=origin_kind,
                    origin_url=origin_url,
                    confidence="inferred",
                    excerpt=clean_srv,
                )
                if not any(b.url == clean_srv for b in base_urls_out):
                    base_urls_out.append(
                        BaseUrlSpec(
                            url=clean_srv,
                            description=f"Observed in HTTP example ({sec.schema_path})",
                            confidence="inferred",
                            evidence=[base_ev],
                        )
                    )
        elif explicit_base:
            clean_srv = _clean_base_url(explicit_base)
            if clean_srv and not any(b.url == clean_srv for b in base_urls_out):
                base_ev = _build_evidence_ref(
                    sec=sec,
                    source_id=source_id,
                    filename=filename,
                    fmt=fmt,
                    origin_kind=origin_kind,
                    origin_url=origin_url,
                    confidence="inferred",
                    excerpt=clean_srv,
                )
                base_urls_out.append(
                    BaseUrlSpec(
                        url=clean_srv,
                        description=f"Observed in curl example ({sec.schema_path})",
                        confidence="inferred",
                        evidence=[base_ev],
                    )
                )

        path_part = split_target.path or "/"
        norm_path = _PATH_COLON_PARAM_RE.sub(r"{\1}", path_part)
        if not norm_path.startswith("/"):
            norm_path = "/" + norm_path

        params: list[ParameterSpec] = []
        seen_param_names: set[str] = set()
        for pm in _PATH_BRACE_PARAM_RE.finditer(norm_path):
            pname = pm.group(1)
            if pname not in seen_param_names:
                seen_param_names.add(pname)
                params.append(
                    ParameterSpec(
                        name=pname,
                        location="path",
                        required=True,
                        schema_def={"type": "string"},
                        confidence=default_ep_confidence,
                    )
                )

        req_body: RequestBodySpec | None = None
        if method in {"POST", "PUT", "PATCH"} and json_schemas:
            req_body = RequestBodySpec(
                required=True,
                content_types=["application/json"],
                schemas_by_content_type={"application/json": json_schemas[0]},
                description="Schema inferred from documentation JSON example (values scrubbed).",
                confidence="inferred",
            )

        responses: list[ResponseSpec] = []
        error_codes: list[str] = []
        for code in status_codes:
            is_err = code.startswith(("4", "5"))
            if is_err and code not in error_codes:
                error_codes.append(code)
            responses.append(
                ResponseSpec(
                    status_code=code,
                    is_error=is_err,
                    confidence="inferred" if fmt == "pdf" else default_ep_confidence,
                )
            )

        ev = _build_evidence_ref(
            sec=sec,
            source_id=source_id,
            filename=filename,
            fmt=fmt,
            origin_kind=origin_kind,
            origin_url=origin_url,
            confidence=default_ep_confidence,
            excerpt=f"{method} {norm_path} ({sec.heading})",
        )
        key = (method, norm_path)
        if key not in found:
            found[key] = EndpointSpec(
                method=method,
                path=norm_path,
                summary=sec.heading,
                description=redact_string(text[:400]).strip() or None,
                parameters=params,
                request_body=req_body,
                responses=responses,
                error_codes=error_codes,
                confidence=default_ep_confidence,
                evidence=[ev],
            )

    return list(found.values())


def _extract_section_auth(
    *,
    sec: _SectionInput,
    source_id: str,
    filename: str,
    fmt: DocSourceType,
    origin_kind: str,
    origin_url: str | None,
    confidence: FactConfidence,
) -> list[AuthSchemeSpec]:
    """Extract explicit authentication mechanisms described in auth-relevant sections."""
    combined = f"{sec.heading}\n{sec.content_text}"
    lowered = combined.lower()
    if not any(
        kw in lowered
        for kw in (
            "authentication",
            "authorization",
            "bearer",
            "api key",
            "api-key",
            "x-api-key",
            "x-partner-key",
            "oauth",
            "basic auth",
        )
    ):
        return []

    schemes: list[AuthSchemeSpec] = []
    ev = _build_evidence_ref(
        sec=sec,
        source_id=source_id,
        filename=filename,
        fmt=fmt,
        origin_kind=origin_kind,
        origin_url=origin_url,
        confidence=confidence,
    )

    if "bearer" in lowered or "authorization: bearer" in lowered:
        schemes.append(
            AuthSchemeSpec(
                name="BearerAuth",
                scheme_type="http",
                location="header",
                header_or_param_name="Authorization",
                scheme="bearer",
                description="Bearer token authentication extracted from documentation.",
                confidence=confidence,
                evidence=[ev],
            )
        )

    for hdr_match in _API_KEY_HEADER_RE.finditer(combined):
        hdr_name = hdr_match.group(1)
        safe_suffix = re.sub(r"[^A-Za-z0-9]+", "_", hdr_name).strip("_") or "Key"
        scheme_name = f"ApiKeyAuth_{safe_suffix}"
        if not any(s.name == scheme_name for s in schemes):
            schemes.append(
                AuthSchemeSpec(
                    name=scheme_name,
                    scheme_type="apiKey",
                    location="header",
                    header_or_param_name=hdr_name,
                    description=f"API key header authentication via '{hdr_name}'.",
                    confidence=confidence,
                    evidence=[ev],
                )
            )

    if "basic auth" in lowered or "authorization: basic" in lowered:
        schemes.append(
            AuthSchemeSpec(
                name="BasicAuth",
                scheme_type="http",
                location="header",
                header_or_param_name="Authorization",
                scheme="basic",
                description="HTTP Basic authentication extracted from documentation.",
                confidence=confidence,
                evidence=[ev],
            )
        )

    if ("oauth2" in lowered or "oauth 2" in lowered) and not any(
        s.scheme_type == "oauth2" for s in schemes
    ):
        schemes.append(
            AuthSchemeSpec(
                name="OAuth2Auth",
                scheme_type="oauth2",
                location="header",
                header_or_param_name="Authorization",
                scheme="bearer",
                description="OAuth 2.0 authentication extracted from documentation.",
                confidence=confidence,
                evidence=[ev],
            )
        )

    if ("api key" in lowered or "api-key" in lowered) and not any(
        s.scheme_type == "apiKey" for s in schemes
    ):
        schemes.append(
            AuthSchemeSpec(
                name="ApiKeyAuth",
                scheme_type="apiKey",
                location=None,
                header_or_param_name=None,
                description="API key authentication mentioned without header/param name.",
                confidence="inferred",
                evidence=[ev],
            )
        )

    return schemes


def _extract_section_rate_limits(
    *,
    sec: _SectionInput,
    source_id: str,
    filename: str,
    fmt: DocSourceType,
    origin_kind: str,
    origin_url: str | None,
    confidence: FactConfidence,
) -> list[RateLimitSpec]:
    text = sec.content_text
    limits: list[RateLimitSpec] = []
    limit_hdr: str | None = None
    if re.search(r"\bX-RateLimit-Limit\b", text, re.IGNORECASE):
        limit_hdr = "X-RateLimit-Limit"
    retry_hdr: str | None = None
    if re.search(r"\bRetry-After\b", text, re.IGNORECASE):
        retry_hdr = "Retry-After"

    for match in _RATE_LIMIT_RE.finditer(text):
        count_raw = match.group(1).replace(",", "")
        unit_raw = match.group(2).lower()
        try:
            count_val = int(count_raw)
        except ValueError:
            continue
        window = _WINDOW_NORMALIZATION.get(unit_raw, unit_raw)
        ev = _build_evidence_ref(
            sec=sec,
            source_id=source_id,
            filename=filename,
            fmt=fmt,
            origin_kind=origin_kind,
            origin_url=origin_url,
            confidence=confidence,
            excerpt=match.group(0),
        )
        limits.append(
            RateLimitSpec(
                scope="global",
                requests=count_val,
                window=window,
                limit_header=limit_hdr,
                retry_after_header=retry_hdr,
                description=f"{count_val} requests per {window}",
                confidence=confidence,
                evidence=[ev],
            )
        )

    if not limits and (limit_hdr or retry_hdr) and "rate" in text.lower():
        ev = _build_evidence_ref(
            sec=sec,
            source_id=source_id,
            filename=filename,
            fmt=fmt,
            origin_kind=origin_kind,
            origin_url=origin_url,
            confidence="inferred",
        )
        limits.append(
            RateLimitSpec(
                scope="global",
                requests=None,
                window=None,
                limit_header=limit_hdr,
                retry_after_header=retry_hdr,
                description="Rate-limit headers documented without explicit numeric quota.",
                confidence="inferred",
                evidence=[ev],
            )
        )

    return limits


def _extract_section_pagination(
    *,
    sec: _SectionInput,
    source_id: str,
    filename: str,
    fmt: DocSourceType,
    origin_kind: str,
    origin_url: str | None,
    confidence: FactConfidence,
) -> list[PaginationSpec]:
    combined = f"{sec.heading}\n{sec.content_text}"
    lowered = combined.lower()
    if "paginat" not in lowered and "cursor" not in lowered and "per_page" not in lowered:
        return []

    ev = _build_evidence_ref(
        sec=sec,
        source_id=source_id,
        filename=filename,
        fmt=fmt,
        origin_kind=origin_kind,
        origin_url=origin_url,
        confidence=confidence,
    )

    if any(tok in lowered for tok in ("cursor", "next_cursor", "starting_after")):
        cursor_p = "starting_after" if "starting_after" in lowered else "cursor"
        next_f = "next_cursor" if "next_cursor" in lowered else None
        limit_p = "limit" if "limit" in lowered else None
        return [
            PaginationSpec(
                style="cursor",
                cursor_param=cursor_p,
                limit_param=limit_p,
                next_field=next_f,
                description="Cursor-based pagination documented.",
                confidence=confidence,
                evidence=[ev],
            )
        ]

    if "per_page" in lowered or ("page" in lowered and "limit" in lowered):
        return [
            PaginationSpec(
                style="page_number",
                page_param="page",
                limit_param="per_page" if "per_page" in lowered else "limit",
                description="Page-number pagination documented.",
                confidence=confidence,
                evidence=[ev],
            )
        ]

    if "offset" in lowered and "limit" in lowered:
        return [
            PaginationSpec(
                style="offset",
                page_param="offset",
                limit_param="limit",
                description="Offset/limit pagination documented.",
                confidence=confidence,
                evidence=[ev],
            )
        ]

    return []


def _extract_section_errors(
    *,
    sec: _SectionInput,
    source_id: str,
    filename: str,
    fmt: DocSourceType,
    origin_kind: str,
    origin_url: str | None,
    confidence: FactConfidence,
) -> list[ErrorFormatSpec]:
    combined = f"{sec.heading}\n{sec.content_text}"
    lowered = combined.lower()
    error_codes = [
        code for code in dict.fromkeys(_STATUS_CODE_RE.findall(sec.content_text))
        if code.startswith(("4", "5"))
    ]
    if "error" not in lowered and not error_codes:
        return []

    fields: list[str] = []
    for jm in _FENCED_JSON_RE.finditer(sec.content_text):
        try:
            loaded = json.loads(jm.group(1))
        except json.JSONDecodeError:
            continue
        if isinstance(loaded, dict) and any(
            k in loaded for k in ("error", "errors", "code", "message", "detail", "title")
        ):
            for k in loaded:
                if str(k) not in fields:
                    fields.append(str(k))

    if not error_codes and not fields:
        return []

    ev = _build_evidence_ref(
        sec=sec,
        source_id=source_id,
        filename=filename,
        fmt=fmt,
        origin_kind=origin_kind,
        origin_url=origin_url,
        confidence=confidence,
    )
    return [
        ErrorFormatSpec(
            status_codes=error_codes,
            format_type="json" if fields else None,
            fields=fields,
            description=(
                f"Documented HTTP errors ({', '.join(error_codes)})"
                if error_codes
                else "Documented JSON error payload"
            ),
            confidence=confidence,
            evidence=[ev],
        )
    ]


def _extract_section_constraints(
    *,
    sec: _SectionInput,
    source_id: str,
    filename: str,
    fmt: DocSourceType,
    origin_kind: str,
    origin_url: str | None,
    confidence: FactConfidence,
) -> tuple[list[ParameterSpec], list[ApiConstraintSpec]]:
    text = sec.content_text
    lowered = text.lower()
    req_headers: list[ParameterSpec] = []
    seen_hdrs: set[str] = set()
    constraints: list[ApiConstraintSpec] = []

    for hm in _REQUIRED_HEADER_RE.finditer(text):
        hdr = hm.group(1) or hm.group(2)
        if hdr and hdr.lower() not in seen_hdrs:
            seen_hdrs.add(hdr.lower())
            req_headers.append(
                ParameterSpec(
                    name=hdr,
                    location="header",
                    required=True,
                    schema_def={"type": "string"},
                    description="Required header stated in documentation.",
                    confidence=confidence,
                )
            )
    for hm in _TABLE_REQUIRED_HEADER_RE.finditer(text):
        hdr = hm.group(1)
        if hdr and hdr.lower() not in seen_hdrs:
            seen_hdrs.add(hdr.lower())
            req_headers.append(
                ParameterSpec(
                    name=hdr,
                    location="header",
                    required=True,
                    schema_def={"type": "string"},
                    description="Required header declared in documentation table.",
                    confidence=confidence,
                )
            )

    ev = _build_evidence_ref(
        sec=sec,
        source_id=source_id,
        filename=filename,
        fmt=fmt,
        origin_kind=origin_kind,
        origin_url=origin_url,
        confidence=confidence,
    )

    if any(k in lowered for k in ("hmac-sha256", "hmac sha256", "webhook signature")):
        constraints.append(
            ApiConstraintSpec(
                category="webhook_signature",
                summary="Webhook payloads require HMAC-SHA256 signature verification.",
                confidence=confidence,
                evidence=[ev],
            )
        )
    if "idempotency-key" in lowered:
        constraints.append(
            ApiConstraintSpec(
                category="idempotency",
                summary="Mutating requests reference Idempotency-Key header.",
                confidence=confidence,
                evidence=[ev],
            )
        )
    if "https required" in lowered or "tls 1.2" in lowered:
        constraints.append(
            ApiConstraintSpec(
                category="transport_security",
                summary="HTTPS / TLS transport required.",
                confidence=confidence,
                evidence=[ev],
            )
        )

    return req_headers, constraints


def extract_facts_from_sections(
    *,
    title: str,
    source_format: DocSourceType,
    source_id: str,
    filename: str,
    origin_kind: str,
    origin_url: str | None,
    sections: list[_SectionInput],
    warnings: list[str],
) -> EnrichedTextDocResult:
    """Extract evidence-backed API facts deterministically across semi-structured sections."""
    # PDF extraction relies on layout text heuristics so facts default to `inferred`,
    # whereas explicit Markdown/HTML definitions carry higher structural confidence.
    default_conf: FactConfidence = "inferred" if source_format == "pdf" else "documented"

    result = EnrichedTextDocResult(
        title=title,
        api_version="unknown",
        description=None,
        source_format=source_format,
        source_id=source_id,
        filename=filename,
        origin_kind=origin_kind,
        origin_url=origin_url,
        warnings=[
            w
            for w in warnings
            if not w.startswith(("markdown_sections_only:", "html_sections_only:"))
        ],
    )

    base_urls_seen: set[str] = set()
    auth_seen: set[str] = set()
    ep_seen: set[tuple[str, str]] = set()
    hdr_seen: set[str] = set()
    constraint_seen: set[str] = set()

    for sec in sections:
        ref = _build_evidence_ref(
            sec=sec,
            source_id=source_id,
            filename=filename,
            fmt=source_format,
            origin_kind=origin_kind,
            origin_url=origin_url,
            confidence=default_conf,
        )
        result.documentation_references.append(ref)

        for bm in _LABELLED_BASE_URL_RE.finditer(sec.content_text):
            cleaned = _clean_base_url(bm.group(1))
            if cleaned and cleaned not in base_urls_seen:
                base_urls_seen.add(cleaned)
                b_ev = _build_evidence_ref(
                    sec=sec,
                    source_id=source_id,
                    filename=filename,
                    fmt=source_format,
                    origin_kind=origin_kind,
                    origin_url=origin_url,
                    confidence=default_conf,
                    excerpt=cleaned,
                )
                result.base_urls.append(
                    BaseUrlSpec(
                        url=cleaned,
                        description=f"Extracted from {source_format} ({sec.schema_path})",
                        confidence=default_conf,
                        evidence=[b_ev],
                    )
                )

        for ep in _extract_section_endpoints(
            sec=sec,
            source_id=source_id,
            filename=filename,
            fmt=source_format,
            origin_kind=origin_kind,
            origin_url=origin_url,
            default_ep_confidence=default_conf,
            base_urls_out=result.base_urls,
        ):
            base_urls_seen.update(b.url for b in result.base_urls)
            key = (ep.method.upper(), ep.path)
            if key not in ep_seen:
                ep_seen.add(key)
                result.endpoints.append(ep)

        for auth in _extract_section_auth(
            sec=sec,
            source_id=source_id,
            filename=filename,
            fmt=source_format,
            origin_kind=origin_kind,
            origin_url=origin_url,
            confidence=default_conf,
        ):
            if auth.name not in auth_seen:
                auth_seen.add(auth.name)
                result.auth_schemes.append(auth)

        result.rate_limits.extend(
            _extract_section_rate_limits(
                sec=sec,
                source_id=source_id,
                filename=filename,
                fmt=source_format,
                origin_kind=origin_kind,
                origin_url=origin_url,
                confidence=default_conf,
            )
        )
        result.pagination.extend(
            _extract_section_pagination(
                sec=sec,
                source_id=source_id,
                filename=filename,
                fmt=source_format,
                origin_kind=origin_kind,
                origin_url=origin_url,
                confidence=default_conf,
            )
        )
        result.error_formats.extend(
            _extract_section_errors(
                sec=sec,
                source_id=source_id,
                filename=filename,
                fmt=source_format,
                origin_kind=origin_kind,
                origin_url=origin_url,
                confidence=default_conf,
            )
        )

        sec_hdrs, sec_constraints = _extract_section_constraints(
            sec=sec,
            source_id=source_id,
            filename=filename,
            fmt=source_format,
            origin_kind=origin_kind,
            origin_url=origin_url,
            confidence=default_conf,
        )
        for hdr in sec_hdrs:
            if hdr.name.lower() not in hdr_seen:
                hdr_seen.add(hdr.name.lower())
                result.required_headers.append(hdr)
        for c in sec_constraints:
            c_key = f"{c.category}:{c.summary}"
            if c_key not in constraint_seen:
                constraint_seen.add(c_key)
                result.constraints.append(c)

    return result


def enrich_from_pdf_result(
    pdf_res: PdfParseResult,
    *,
    source_id: str,
    filename: str,
    origin_kind: str = "upload",
    origin_url: str | None = None,
) -> EnrichedTextDocResult:
    """Adapt parsed PDF sections into deterministic, evidence-backed API facts."""
    adapted = [
        _SectionInput(
            heading=sec.heading,
            schema_path=sec.schema_path,
            content_text=sec.content_text,
            page_number=sec.page_number,
        )
        for sec in pdf_res.sections
    ]
    return extract_facts_from_sections(
        title=pdf_res.title,
        source_format="pdf",
        source_id=source_id,
        filename=filename,
        origin_kind=origin_kind,
        origin_url=origin_url,
        sections=adapted,
        warnings=pdf_res.warnings,
    )


def enrich_from_markdown_result(
    md_res: MarkdownParseResult,
    *,
    source_id: str,
    filename: str,
    origin_kind: str = "upload",
    origin_url: str | None = None,
) -> EnrichedTextDocResult:
    """Adapt parsed Markdown line-indexed sections into evidence-backed API facts."""
    adapted = [
        _SectionInput(
            heading=meta.section.heading,
            schema_path=meta.section.schema_path,
            content_text=meta.section.content_text,
            line_start=meta.line_start,
            line_end=meta.line_end,
        )
        for meta in md_res.sections
    ]
    return extract_facts_from_sections(
        title=md_res.title,
        source_format="markdown",
        source_id=source_id,
        filename=filename,
        origin_kind=origin_kind,
        origin_url=origin_url,
        sections=adapted,
        warnings=md_res.warnings,
    )


def enrich_from_html_result(
    html_res: HtmlParseResult,
    *,
    source_id: str,
    filename: str,
    origin_kind: str = "upload",
    origin_url: str | None = None,
) -> EnrichedTextDocResult:
    """Adapt sanitized BeautifulSoup HTML sections into evidence-backed API facts."""
    adapted = [
        _SectionInput(
            heading=meta.section.heading,
            schema_path=meta.section.schema_path,
            content_text=meta.section.content_text,
            anchor=meta.anchor_id,
        )
        for meta in html_res.sections
    ]
    return extract_facts_from_sections(
        title=html_res.title,
        source_format="html",
        source_id=source_id,
        filename=filename,
        origin_kind=origin_kind,
        origin_url=origin_url,
        sections=adapted,
        warnings=html_res.warnings,
    )
