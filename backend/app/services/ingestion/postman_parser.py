"""Safe deterministic Postman Collection v2.0 / v2.1 parser and secret scrubber."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from app.core.errors import ValidationDomainError
from app.core.logging import redact_string
from app.schemas.documentation import (
    AuthSchemeSpec,
    BaseUrlSpec,
    EndpointSpec,
    EvidenceRef,
    FactConfidence,
    ParameterSpec,
    RequestBodySpec,
    ResponseSpec,
)
from app.services.ingestion.openapi_parser import ParsedDocSection

_SUPPORTED_SCHEMAS: dict[str, str] = {
    "https://schema.getpostman.com/json/collection/v2.0.0/collection.json": "2.0.0",
    "http://schema.getpostman.com/json/collection/v2.0.0/collection.json": "2.0.0",
    "https://schema.getpostman.com/json/collection/v2.0/collection.json": "2.0.0",
    "http://schema.getpostman.com/json/collection/v2.0/collection.json": "2.0.0",
    "https://schema.getpostman.com/json/collection/v2.1.0/collection.json": "2.1.0",
    "http://schema.getpostman.com/json/collection/v2.1.0/collection.json": "2.1.0",
    "https://schema.getpostman.com/json/collection/v2.1/collection.json": "2.1.0",
    "http://schema.getpostman.com/json/collection/v2.1/collection.json": "2.1.0",
}

_STANDARD_HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE"}
_MAX_JSON_DEPTH = 100
_VAR_REF_RE = re.compile(r"\{\{([A-Za-z0-9_.\-]+)\}\}")
_VAR_ONLY_RE = re.compile(r"^\{\{[A-Za-z0-9_.\-]+\}\}$")
_PATH_COLON_PARAM_RE = re.compile(r":([A-Za-z_][A-Za-z0-9_]*)")
_SENSITIVE_FIELD_RE = re.compile(
    r"(password|passwd|passphrase|secret|token|authorization|proxy[-_]?authorization|"
    r"cookie|set[-_]?cookie|api[-_]?key|apikey|credential|private[-_]?key|"
    r"client[-_]?secret|session[-_]?id|signature|bearer)",
    re.IGNORECASE,
)
_SUPPORTED_JSON_SCHEMA_MAX_DEPTH = 12


@dataclass(slots=True)
class PostmanParseResult:
    """Structured API facts and sections extracted deterministically from a Postman collection."""

    title: str
    api_version: str
    collection_schema_version: str
    description: str | None
    base_urls: list[BaseUrlSpec] = field(default_factory=list)
    auth_schemes: list[AuthSchemeSpec] = field(default_factory=list)
    endpoints: list[EndpointSpec] = field(default_factory=list)
    sections: list[ParsedDocSection] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    referenced_variables: list[str] = field(default_factory=list)
    unresolved_variables: list[str] = field(default_factory=list)


def _check_json_depth(node: Any, *, depth: int = 0) -> None:
    if depth > _MAX_JSON_DEPTH:
        raise ValidationDomainError(
            f"Postman collection JSON nesting exceeds maximum allowed depth ({_MAX_JSON_DEPTH})."
        )
    if isinstance(node, dict):
        for child in node.values():
            _check_json_depth(child, depth=depth + 1)
    elif isinstance(node, list):
        for item in node:
            _check_json_depth(item, depth=depth + 1)


def looks_like_postman_dict(doc: dict[str, Any]) -> bool:
    """Return True when a parsed JSON object appears to be a Postman Collection."""
    if "openapi" in doc or "swagger" in doc:
        return False
    info = doc.get("info")
    if isinstance(info, dict):
        schema_val = info.get("schema")
        if isinstance(schema_val, str) and "getpostman.com" in schema_val.lower():
            return True
        if "_postman_id" in info:
            return True
        if isinstance(info.get("name"), str) and "item" in doc:
            return True
    return False


def _validate_postman_root(doc: dict[str, Any]) -> str:
    """Validate Postman Collection v2.0/v2.1 root structure and return schema version."""
    info = doc.get("info")
    if not isinstance(info, dict):
        raise ValidationDomainError("Postman collection must define an 'info' object.")
    name = info.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValidationDomainError("Postman collection must define a non-empty 'info.name'.")
    schema_url = info.get("schema")
    if not isinstance(schema_url, str) or not schema_url.strip():
        raise ValidationDomainError(
            "Postman collection must define 'info.schema' for v2.0 or v2.1 validation."
        )
    normalized_schema = schema_url.strip().lower()
    schema_version = _SUPPORTED_SCHEMAS.get(normalized_schema)
    if schema_version is None:
        raise ValidationDomainError(
            f"Unsupported Postman collection schema version: {redact_string(schema_url)!r}. "
            "Only Postman Collection v2.0 and v2.1 are supported."
        )
    if not isinstance(doc.get("item"), list):
        raise ValidationDomainError("Postman collection must define an 'item' array.")
    return schema_version


def detect_and_validate_postman_bytes(
    raw_bytes: bytes,
) -> tuple[str, dict[str, Any]]:
    """Decode, safely parse JSON, and validate Postman v2.0/v2.1 collection root."""
    if not raw_bytes:
        raise ValidationDomainError("Uploaded Postman collection file is empty.")
    if b"\x00" in raw_bytes:
        raise ValidationDomainError("Uploaded file contains null bytes and cannot be binary.")

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationDomainError("Postman collection file must be valid UTF-8 JSON.") from exc

    stripped = text.lstrip()
    if not stripped:
        raise ValidationDomainError("Uploaded Postman collection file contains only whitespace.")

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValidationDomainError(
            f"Invalid JSON syntax in Postman collection: {redact_string(exc.msg)}"
        ) from exc

    if not isinstance(parsed, dict):
        raise ValidationDomainError("Postman collection root must be a JSON object.")

    _check_json_depth(parsed)
    schema_version = _validate_postman_root(parsed)
    return schema_version, parsed


def _is_pure_template(value: str) -> str | None:
    """Return preserved safe template when value only references a `{{var}}`, else None."""
    stripped = value.strip()
    if _VAR_ONLY_RE.match(stripped):
        return stripped
    for prefix in ("Bearer ", "Basic ", "Token "):
        if stripped.lower().startswith(prefix.lower()):
            tail = stripped[len(prefix) :].strip()
            if _VAR_ONLY_RE.match(tail):
                canonical_prefix = prefix.strip().capitalize() + " "
                return f"{canonical_prefix}{tail}"
    return None


def _sanitize_named_scalar(name: str, raw_value: Any) -> str | None:
    """Redact literal values of sensitive fields while preserving pure `{{var}}` templates."""
    if raw_value is None:
        return None
    text = str(raw_value).strip()
    if not text:
        return ""
    if _SENSITIVE_FIELD_RE.search(name):
        pure_tpl = _is_pure_template(text)
        if pure_tpl is not None:
            return pure_tpl
        return "[REDACTED]"
    return redact_string(text)


def _sanitize_free_text(text: str) -> str:
    """Redact URL credentials and inline secrets from free-form text/descriptions."""
    return redact_string(text.strip())


def _extract_description_text(raw_desc: Any) -> str | None:
    """Normalize Postman description string or `{content, type}` object."""
    if isinstance(raw_desc, str):
        cleaned = _sanitize_free_text(raw_desc)
        return cleaned or None
    if isinstance(raw_desc, dict):
        content = raw_desc.get("content")
        if isinstance(content, str):
            cleaned = _sanitize_free_text(content)
            return cleaned or None
    return None


def _collect_var_names(text: str, sink: set[str]) -> None:
    for match in _VAR_REF_RE.finditer(text):
        sink.add(match.group(1))


def _scan_events(events: Any, *, pointer: str, warnings: list[str]) -> None:
    """Record untrusted script blocks cleanly without executing or echoing script code."""
    if not isinstance(events, list):
        return
    for idx, ev in enumerate(events):
        if not isinstance(ev, dict):
            continue
        listen = str(ev.get("listen") or "unknown").strip() or "unknown"
        script = ev.get("script")
        has_script = isinstance(script, dict) and bool(script.get("exec"))
        if has_script or listen:
            msg = (
                f"Ignored untrusted Postman '{listen}' script at '{pointer}.event[{idx}]' "
                "(script execution is disabled)."
            )
            if msg not in warnings:
                warnings.append(msg)


def _parse_auth_params(auth_obj: dict[str, Any], auth_type: str) -> dict[str, str]:
    """Extract auth parameter key/value pairs from both v2.0 (dict) and v2.1 (list)."""
    raw_params = auth_obj.get(auth_type)
    params: dict[str, str] = {}
    if isinstance(raw_params, dict):
        for k, v in raw_params.items():
            if v is not None:
                params[str(k)] = str(v)
    elif isinstance(raw_params, list):
        for entry in raw_params:
            if not isinstance(entry, dict):
                continue
            key = entry.get("key")
            val = entry.get("value")
            if isinstance(key, str) and key.strip() and val is not None:
                params[key.strip()] = str(val)
    return params


def _normalize_postman_auth(
    auth_raw: Any,
    *,
    source_id: str,
    filename: str,
    pointer: str,
    heading: str | None,
    warnings: list[str],
    referenced_vars: set[str],
) -> tuple[bool, AuthSchemeSpec | None]:
    """Parse a Postman auth object with strict credential redaction.

    Returns `(explicitly_declared, AuthSchemeSpec | None)`.
    When `type == 'noauth'`, returns `(True, None)` so nested scopes clear inherited auth.
    """
    if not isinstance(auth_raw, dict):
        return False, None

    auth_type_raw = auth_raw.get("type")
    if not isinstance(auth_type_raw, str) or not auth_type_raw.strip():
        return False, None

    auth_type = auth_type_raw.strip().lower()
    if auth_type == "noauth":
        return True, None

    params = _parse_auth_params(auth_raw, auth_type)
    for val in params.values():
        _collect_var_names(val, referenced_vars)

    ev = EvidenceRef(
        source_id=source_id,
        filename=filename,
        format="postman_collection",
        schema_path=pointer,
        heading=heading,
        excerpt=f"Postman auth type={auth_type} at {pointer}",
    )

    if auth_type == "bearer":
        token_raw = params.get("token", "")
        token_tpl = _is_pure_template(token_raw) if token_raw else None
        desc = (
            f"HTTP Bearer authentication (uses variable {token_tpl}; raw tokens redacted)."
            if token_tpl
            else "HTTP Bearer authentication (credentials redacted)."
        )
        return True, AuthSchemeSpec(
            name="BearerAuth",
            scheme_type="http",
            location="header",
            header_or_param_name="Authorization",
            scheme="bearer",
            description=desc,
            confidence="documented",
            evidence=[ev],
        )

    if auth_type == "apikey":
        key_name = params.get("key", "").strip()
        in_loc = params.get("in", "").strip().lower()
        val_raw = params.get("value", "")
        val_tpl = _is_pure_template(val_raw) if val_raw else None

        confidence: FactConfidence = "documented"
        if in_loc not in {"header", "query"}:
            in_loc = "header"
            confidence = "inferred"
            warnings.append(
                f"Postman apikey auth at '{pointer}' omitted 'in' location; inferred 'header'."
            )
        if not key_name:
            confidence = "unknown"
            warnings.append(
                f"Postman apikey auth at '{pointer}' omitted header/parameter name ('key')."
            )
            scheme_name = "ApiKeyAuth"
            header_or_param: str | None = None
        else:
            safe_suffix = re.sub(r"[^A-Za-z0-9]+", "_", key_name).strip("_") or "Key"
            scheme_name = f"ApiKeyAuth_{safe_suffix}"
            header_or_param = _sanitize_free_text(key_name)

        desc = (
            f"API key authentication in {in_loc} (uses variable {val_tpl}; raw key redacted)."
            if val_tpl
            else f"API key authentication in {in_loc} (secret value redacted)."
        )
        return True, AuthSchemeSpec(
            name=scheme_name,
            scheme_type="apiKey",
            location=in_loc,
            header_or_param_name=header_or_param,
            scheme=None,
            description=desc,
            confidence=confidence,
            evidence=[ev],
        )

    if auth_type == "basic":
        user_tpl = _is_pure_template(params.get("username", ""))
        pass_tpl = _is_pure_template(params.get("password", ""))
        notes: list[str] = ["HTTP Basic authentication (credentials redacted)."]
        if user_tpl or pass_tpl:
            vars_used = [v for v in (user_tpl, pass_tpl) if v]
            notes.append(f"Variable references: {', '.join(vars_used)}.")
        return True, AuthSchemeSpec(
            name="BasicAuth",
            scheme_type="http",
            location="header",
            header_or_param_name="Authorization",
            scheme="basic",
            description=" ".join(notes),
            confidence="documented",
            evidence=[ev],
        )

    if auth_type == "oauth2":
        return True, AuthSchemeSpec(
            name="OAuth2Auth",
            scheme_type="oauth2",
            location="header",
            header_or_param_name="Authorization",
            scheme="bearer",
            description="OAuth 2.0 authentication defined in Postman (tokens/secrets redacted).",
            confidence="inferred",
            evidence=[ev],
        )

    warnings.append(
        f"Unsupported or partial Postman auth type '{auth_type}' at '{pointer}'; "
        "manual review required."
    )
    return True, AuthSchemeSpec(
        name=f"PostmanAuth_{auth_type}",
        scheme_type=auth_type,
        location=None,
        header_or_param_name=None,
        scheme=auth_type,
        description=(
            f"Unsupported Postman auth type '{auth_type}' preserved with credentials redacted."
        ),
        confidence="unknown",
        evidence=[ev],
    )


def _extract_collection_variables(
    raw_vars: Any,
    *,
    warnings: list[str],
) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """Collect variable definitions cleanly while redacting all secret variable values."""
    var_map: dict[str, str] = {}
    display_rows: list[tuple[str, str]] = []
    if not isinstance(raw_vars, list):
        return var_map, display_rows

    for idx, entry in enumerate(raw_vars):
        if not isinstance(entry, dict):
            continue
        if entry.get("disabled") is True:
            continue
        key = entry.get("key")
        if not isinstance(key, str) or not key.strip():
            warnings.append(f"Skipped unnamed Postman collection variable at 'variable[{idx}]'.")
            continue
        clean_key = key.strip()
        raw_val = entry.get("value")
        sanitized = _sanitize_named_scalar(clean_key, raw_val)
        safe_val = sanitized if sanitized is not None else ""
        var_map[clean_key] = safe_val
        display_rows.append((clean_key, safe_val or "[UNSET]"))
    return var_map, display_rows


def _parse_postman_url(
    raw_url: Any,
    *,
    pointer: str,
    heading: str,
    source_id: str,
    filename: str,
    collection_vars: dict[str, str],
    referenced_vars: set[str],
    unresolved_vars: set[str],
    warnings: list[str],
) -> tuple[BaseUrlSpec | None, str, list[ParameterSpec], str]:
    """Parse Postman URL string or v2.1 object into BaseUrlSpec, normalized path, and params."""
    if isinstance(raw_url, str):
        raw_str = raw_url.strip()
        url_obj: dict[str, Any] = {"raw": raw_str}
    elif isinstance(raw_url, dict):
        url_obj = raw_url
        raw_str = str(url_obj.get("raw") or "").strip()
    else:
        raise ValidationDomainError(
            f"Malformed Postman request at '{pointer}': missing or invalid 'url'."
        )

    if not raw_str and not url_obj.get("path") and not url_obj.get("host"):
        raise ValidationDomainError(
            f"Malformed Postman request at '{pointer}': request URL is empty."
        )

    safe_raw = redact_string(raw_str)
    _collect_var_names(safe_raw, referenced_vars)

    base_url_spec: BaseUrlSpec | None = None
    path_str = ""
    raw_query_pairs: list[tuple[str, str]] = []

    if raw_str:
        # Handle leading {{var}} base URL placeholders before urlsplit
        leading_var_match = re.match(r"^\{\{([A-Za-z0-9_.\-]+)\}\}(.*)$", raw_str)
        if leading_var_match:
            var_name = leading_var_match.group(1)
            remainder = leading_var_match.group(2)
            referenced_vars.add(var_name)
            resolved_var = collection_vars.get(var_name, "")
            ev = EvidenceRef(
                source_id=source_id,
                filename=filename,
                format="postman_collection",
                schema_path=f"{pointer}.url",
                heading=heading,
                excerpt=f"Base URL variable '{{{{{var_name}}}}}'",
            )
            if resolved_var and resolved_var != "[REDACTED]" and "://" in resolved_var:
                split_var = urlsplit(redact_string(resolved_var))
                clean_base = f"{split_var.scheme}://{split_var.netloc}"
                if split_var.netloc.find("@") != -1:
                    host_only = split_var.netloc.rsplit("@", 1)[-1]
                    clean_base = f"{split_var.scheme}://{host_only}"
                base_prefix_path = split_var.path.rstrip("/")
                base_url_spec = BaseUrlSpec(
                    url=f"{clean_base}{base_prefix_path}",
                    description=f"Resolved from Postman variable '{{{{{var_name}}}}}'",
                    confidence="inferred",
                    evidence=[ev],
                )
            else:
                unresolved_vars.add(var_name)
                base_url_spec = BaseUrlSpec(
                    url=f"{{{{{var_name}}}}}",
                    description=f"Unresolved Postman URL variable '{{{{{var_name}}}}}'",
                    confidence="unknown",
                    evidence=[ev],
                )
            split_rem = urlsplit(remainder or "/")
            path_str = split_rem.path or "/"
            raw_query_pairs = parse_qsl(split_rem.query, keep_blank_values=True)
        else:
            split_url = urlsplit(raw_str)
            if split_url.scheme and split_url.netloc:
                netloc = split_url.netloc
                if "@" in netloc:
                    netloc = netloc.rsplit("@", 1)[-1]
                clean_base = f"{split_url.scheme}://{netloc}"
                ev = EvidenceRef(
                    source_id=source_id,
                    filename=filename,
                    format="postman_collection",
                    schema_path=f"{pointer}.url",
                    heading=heading,
                    excerpt=clean_base,
                )
                base_url_spec = BaseUrlSpec(
                    url=clean_base,
                    confidence="documented",
                    evidence=[ev],
                )
                path_str = split_url.path or "/"
            else:
                path_str = split_url.path or "/"
            raw_query_pairs = parse_qsl(split_url.query, keep_blank_values=True)
    else:
        # Construct from structured host + path arrays
        host_raw = url_obj.get("host")
        protocol = str(url_obj.get("protocol") or "https").strip()
        if isinstance(host_raw, list) and host_raw:
            host_joined = ".".join(str(part).strip() for part in host_raw if str(part).strip())
        elif isinstance(host_raw, str):
            host_joined = host_raw.strip()
        else:
            host_joined = ""

        if host_joined:
            _collect_var_names(host_joined, referenced_vars)
            ev = EvidenceRef(
                source_id=source_id,
                filename=filename,
                format="postman_collection",
                schema_path=f"{pointer}.url",
                heading=heading,
                excerpt=redact_string(host_joined),
            )
            var_only = re.match(r"^\{\{([A-Za-z0-9_.\-]+)\}\}$", host_joined)
            if var_only:
                vname = var_only.group(1)
                resolved_v = collection_vars.get(vname, "")
                if resolved_v and resolved_v != "[REDACTED]":
                    base_url_spec = BaseUrlSpec(
                        url=redact_string(resolved_v),
                        description=f"Resolved from Postman variable '{{{{{vname}}}}}'",
                        confidence="inferred",
                        evidence=[ev],
                    )
                else:
                    unresolved_vars.add(vname)
                    base_url_spec = BaseUrlSpec(
                        url=host_joined,
                        description=f"Unresolved Postman host variable '{{{{{vname}}}}}'",
                        confidence="unknown",
                        evidence=[ev],
                    )
            else:
                clean_host = redact_string(host_joined)
                base_url_spec = BaseUrlSpec(
                    url=f"{protocol}://{clean_host}",
                    confidence="documented",
                    evidence=[ev],
                )

        path_raw = url_obj.get("path")
        if isinstance(path_raw, list):
            segments = [str(seg).strip("/") for seg in path_raw if str(seg).strip("/")]
            path_str = "/" + "/".join(segments) if segments else "/"
        elif isinstance(path_raw, str):
            path_str = "/" + path_raw.lstrip("/")
        else:
            path_str = "/"

    if not path_str.startswith("/"):
        path_str = "/" + path_str

    # A whole path segment such as {{order_id}} is a route parameter. Preserve
    # the original request URL for evidence and variable tracking.
    _collect_var_names(path_str, referenced_vars)
    path_templates = re.compile(r"(?<=/)\{\{([A-Za-z_][A-Za-z0-9_.-]*)\}\}(?=/|$)")
    path_str = path_templates.sub(r"{\1}", path_str)

    # Collect path parameters (`url.variable` + `:param` in path + `{param}`)
    params_by_key: dict[tuple[str, str], ParameterSpec] = {}
    url_variables = url_obj.get("variable")
    if isinstance(url_variables, list):
        for var_item in url_variables:
            if not isinstance(var_item, dict):
                continue
            v_key = var_item.get("key")
            if not isinstance(v_key, str) or not v_key.strip():
                continue
            clean_name = v_key.strip()
            v_desc = _extract_description_text(var_item.get("description"))
            v_val = _sanitize_named_scalar(clean_name, var_item.get("value"))
            if isinstance(var_item.get("value"), str):
                _collect_var_names(var_item["value"], referenced_vars)
            desc_parts = [p for p in [v_desc, f"example={v_val}" if v_val else None] if p]
            params_by_key[(clean_name, "path")] = ParameterSpec(
                name=clean_name,
                location="path",
                required=True,
                schema_def={"type": "string"},
                description="; ".join(desc_parts) if desc_parts else None,
                confidence="documented",
            )

    normalized_path = _PATH_COLON_PARAM_RE.sub(r"{\1}", path_str)
    for match in re.finditer(r"(?<=/)\{([A-Za-z_][A-Za-z0-9_.-]*)\}(?=/|$)", normalized_path):
        pname = match.group(1)
        if (pname, "path") not in params_by_key:
            params_by_key[(pname, "path")] = ParameterSpec(
                name=pname,
                location="path",
                required=True,
                schema_def={"type": "string"},
                confidence="documented",
            )

    _collect_var_names(normalized_path, referenced_vars)

    # Collect query parameters (`url.query`, falling back to `raw` query string)
    raw_query_list = url_obj.get("query")
    if isinstance(raw_query_list, list):
        for q_item in raw_query_list:
            if not isinstance(q_item, dict) or q_item.get("disabled") is True:
                continue
            q_key = q_item.get("key")
            if not isinstance(q_key, str) or not q_key.strip():
                continue
            clean_q = q_key.strip()
            q_desc = _extract_description_text(q_item.get("description"))
            if isinstance(q_item.get("value"), str):
                _collect_var_names(q_item["value"], referenced_vars)
            q_val = _sanitize_named_scalar(clean_q, q_item.get("value"))
            desc_parts = [p for p in [q_desc, f"example={q_val}" if q_val else None] if p]
            params_by_key[(clean_q, "query")] = ParameterSpec(
                name=clean_q,
                location="query",
                required=False,
                schema_def={"type": "string"},
                description="; ".join(desc_parts) if desc_parts else None,
                confidence="documented",
            )
    else:
        for q_key, q_raw_val in raw_query_pairs:
            clean_q = q_key.strip()
            if not clean_q:
                continue
            _collect_var_names(q_raw_val, referenced_vars)
            q_val = _sanitize_named_scalar(clean_q, q_raw_val)
            params_by_key[(clean_q, "query")] = ParameterSpec(
                name=clean_q,
                location="query",
                required=False,
                schema_def={"type": "string"},
                description=f"example={q_val}" if q_val else None,
                confidence="documented",
            )

    if safe_raw:
        display_url = safe_raw
    else:
        display_url = (
            f"{base_url_spec.url}{normalized_path}" if base_url_spec else normalized_path
        )
    # Also ensure any remaining URL vars not defined in collection_vars are tracked
    for vname in list(referenced_vars):
        if vname not in collection_vars:
            unresolved_vars.add(vname)

    return base_url_spec, normalized_path, list(params_by_key.values()), display_url


def _sanitize_json_value(value: Any, *, depth: int = 0) -> Any:
    """Recursively sanitize parsed JSON sample data to eliminate credential leakage."""
    if depth > _SUPPORTED_JSON_SCHEMA_MAX_DEPTH:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if _SENSITIVE_FIELD_RE.search(key_str) and not isinstance(v, (dict, list)):
                sanitized[key_str] = _sanitize_named_scalar(key_str, v)
            else:
                sanitized[key_str] = _sanitize_json_value(v, depth=depth + 1)
        return sanitized
    if isinstance(value, list):
        return [_sanitize_json_value(item, depth=depth + 1) for item in value[:20]]
    if isinstance(value, str):
        return redact_string(value)
    return value


def _infer_json_schema(value: Any, *, depth: int = 0) -> dict[str, Any]:
    """Infer structural JSON Schema types from a JSON sample without embedding secrets."""
    if depth > _SUPPORTED_JSON_SCHEMA_MAX_DEPTH:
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
        item_schema = _infer_json_schema(value[0], depth=depth + 1) if value else {}
        return {"type": "array", "items": item_schema}
    if isinstance(value, dict):
        props: dict[str, Any] = {}
        for k, v in value.items():
            props[str(k)] = _infer_json_schema(v, depth=depth + 1)
        return {"type": "object", "properties": props}
    return {"type": "string"}


def _parse_headers(
    raw_headers: Any,
    *,
    referenced_vars: set[str],
) -> tuple[list[ParameterSpec], str | None]:
    """Extract sanitized request headers and return `(ParameterSpec list, content_type)`."""
    if not isinstance(raw_headers, list):
        return [], None

    headers: list[ParameterSpec] = []
    detected_ct: str | None = None
    for entry in raw_headers:
        if not isinstance(entry, dict) or entry.get("disabled") is True:
            continue
        key = entry.get("key")
        if not isinstance(key, str) or not key.strip():
            continue
        clean_key = key.strip()
        raw_val = entry.get("value")
        if isinstance(raw_val, str):
            _collect_var_names(raw_val, referenced_vars)
            if clean_key.lower() == "content-type" and not detected_ct:
                detected_ct = raw_val.split(";", 1)[0].strip() or None
        safe_val = _sanitize_named_scalar(clean_key, raw_val)
        h_desc = _extract_description_text(entry.get("description"))
        desc_parts = [p for p in [h_desc, f"example={safe_val}" if safe_val else None] if p]
        headers.append(
            ParameterSpec(
                name=clean_key,
                location="header",
                required=False,
                schema_def={"type": "string"},
                description="; ".join(desc_parts) if desc_parts else None,
                confidence="documented",
            )
        )
    return headers, detected_ct


def _parse_postman_body(
    raw_body: Any,
    *,
    header_content_type: str | None,
    pointer: str,
    referenced_vars: set[str],
    warnings: list[str],
) -> RequestBodySpec | None:
    """Extract Postman request body (`raw` JSON/text, `urlencoded`, `formdata`)."""
    if not isinstance(raw_body, dict):
        return None
    if raw_body.get("disabled") is True:
        return None

    mode = str(raw_body.get("mode") or "").strip().lower()
    if not mode:
        return None

    if mode == "raw":
        raw_text = raw_body.get("raw")
        if not isinstance(raw_text, str):
            return None
        _collect_var_names(raw_text, referenced_vars)
        options = raw_body.get("options")
        raw_lang = ""
        if isinstance(options, dict) and isinstance(options.get("raw"), dict):
            raw_lang = str(options["raw"].get("language") or "").strip().lower()

        is_json = (
            raw_lang == "json"
            or (header_content_type and "json" in header_content_type.lower())
            or raw_text.lstrip().startswith(("{", "["))
        )
        if is_json:
            try:
                parsed_json = json.loads(raw_text)
                schema = _infer_json_schema(parsed_json)
                _mark_uri_templates(parsed_json, schema)
                return RequestBodySpec(
                    required=True,
                    content_types=[header_content_type or "application/json"],
                    schemas_by_content_type={header_content_type or "application/json": schema},
                    description=(
                        "Schema inferred from Postman raw JSON body sample "
                        "(secret values scrubbed)."
                    ),
                    confidence="inferred",
                )
            except json.JSONDecodeError:
                warnings.append(
                    f"Malformed JSON in Postman raw body at '{pointer}.body'; "
                    "preserved as text/plain."
                )

        content_type = header_content_type or "text/plain"
        return RequestBodySpec(
            required=True,
            content_types=[content_type],
            schemas_by_content_type={content_type: {"type": "string"}},
            description=f"Raw {raw_lang or 'text'} request body (sensitive values scrubbed).",
            confidence="documented",
        )

    if mode == "urlencoded":
        entries = raw_body.get("urlencoded")
        props: dict[str, Any] = {}
        if isinstance(entries, list):
            for entry in entries:
                if not isinstance(entry, dict) or entry.get("disabled") is True:
                    continue
                k = entry.get("key")
                if not isinstance(k, str) or not k.strip():
                    continue
                if isinstance(entry.get("value"), str):
                    _collect_var_names(entry["value"], referenced_vars)
                props[k.strip()] = {"type": "string"}
        return RequestBodySpec(
            required=bool(props),
            content_types=["application/x-www-form-urlencoded"],
            schemas_by_content_type={
                "application/x-www-form-urlencoded": {"type": "object", "properties": props}
            },
            description="URL-encoded form fields extracted from Postman (values scrubbed).",
            confidence="documented",
        )

    if mode == "formdata":
        entries = raw_body.get("formdata")
        props = {}
        if isinstance(entries, list):
            for entry in entries:
                if not isinstance(entry, dict) or entry.get("disabled") is True:
                    continue
                k = entry.get("key")
                if not isinstance(k, str) or not k.strip():
                    continue
                ftype = str(entry.get("type") or "text").strip().lower()
                if isinstance(entry.get("value"), str):
                    _collect_var_names(entry["value"], referenced_vars)
                if ftype == "file":
                    props[k.strip()] = {"type": "string", "format": "binary"}
                else:
                    props[k.strip()] = {"type": "string"}
        return RequestBodySpec(
            required=bool(props),
            content_types=["multipart/form-data"],
            schemas_by_content_type={
                "multipart/form-data": {"type": "object", "properties": props}
            },
            description="Multipart form-data fields extracted from Postman (values scrubbed).",
            confidence="documented",
        )

    warnings.append(
        f"Unsupported Postman request body mode '{mode}' at '{pointer}.body'; "
        "manual review required."
    )
    return RequestBodySpec(
        required=False,
        content_types=[],
        schemas_by_content_type={},
        description=f"Unsupported Postman body mode '{mode}'.",
        confidence="unknown",
    )


def _parse_postman_responses(
    raw_responses: Any,
    *,
    warnings: list[str],
    pointer: str,
) -> tuple[list[ResponseSpec], list[str]]:
    """Extract Postman example responses (`code`, content types, inferred JSON schema)."""
    if not isinstance(raw_responses, list):
        return [], []

    by_code: dict[str, ResponseSpec] = {}
    error_codes: list[str] = []

    for idx, resp in enumerate(raw_responses):
        if not isinstance(resp, dict):
            continue
        code_raw = resp.get("code")
        if code_raw is None:
            warnings.append(
                f"Postman response example at '{pointer}.response[{idx}]' omitted status code."
            )
            continue
        code_str = str(code_raw).strip()
        if not code_str.isdigit():
            continue
        is_error = code_str.startswith(("4", "5"))
        if is_error and code_str not in error_codes:
            error_codes.append(code_str)

        resp_name = str(resp.get("name") or resp.get("status") or "").strip() or None
        if resp_name:
            resp_name = _sanitize_free_text(resp_name)

        resp_ct: str | None = None
        raw_resp_headers = resp.get("header")
        if isinstance(raw_resp_headers, list):
            for h in raw_resp_headers:
                if (
                    isinstance(h, dict)
                    and str(h.get("key") or "").strip().lower() == "content-type"
                ):
                    val = str(h.get("value") or "").split(";", 1)[0].strip()
                    if val:
                        resp_ct = val
                        break

        body_raw = resp.get("body")
        schemas: dict[str, dict[str, Any]] = {}
        content_types: list[str] = []
        confidence: FactConfidence = "documented"

        if isinstance(body_raw, str) and body_raw.strip():
            stripped = body_raw.lstrip()
            looks_json = (resp_ct and "json" in resp_ct.lower()) or stripped.startswith(("{", "["))
            if looks_json:
                try:
                    parsed_resp = json.loads(body_raw)
                    _ = _sanitize_json_value(parsed_resp)
                    ct = resp_ct or "application/json"
                    content_types = [ct]
                    schemas[ct] = _infer_json_schema(parsed_resp)
                    confidence = "inferred"
                except json.JSONDecodeError:
                    ct = resp_ct or "text/plain"
                    content_types = [ct]
                    schemas[ct] = {"type": "string"}
            else:
                ct = resp_ct or "text/plain"
                content_types = [ct]
                schemas[ct] = {"type": "string"}
        elif resp_ct:
            content_types = [resp_ct]

        if code_str not in by_code:
            by_code[code_str] = ResponseSpec(
                status_code=code_str,
                description=resp_name,
                content_types=content_types,
                schemas_by_content_type=schemas,
                is_error=is_error,
                confidence=confidence,
            )

    return list(by_code.values()), error_codes


def _mark_uri_templates(sample: Any, schema: dict[str, Any]) -> None:
    """Preserve only named request templates. Never retain literal file bytes."""
    if isinstance(sample, dict):
        for name, prop in schema.get("properties", {}).items():
            if not _SENSITIVE_FIELD_RE.search(name):
                _mark_uri_templates(sample[name], prop)
    elif isinstance(sample, list) and sample and "items" in schema:
        _mark_uri_templates(sample[0], schema["items"])
    elif isinstance(sample, str) and re.fullmatch(
        r"\{\{[A-Za-z_]\w{0,48}DataUri\}\}", sample, re.ASCII | re.I
    ):
        schema["x-postman-placeholder"] = sample


def _test_binding(events: Any, responses: list[ResponseSpec]) -> str | None:
    """Recognize a direct JSON property assignment without evaluating JavaScript."""
    if not isinstance(events, list) or len(events) != 1 or not isinstance(events[0], dict):
        return None
    event = events[0]
    if event.get("listen") != "test" or not isinstance(event.get("script"), dict):
        return None
    lines = event["script"].get("exec")
    if not isinstance(lines, list) or not all(isinstance(s, str) for s in lines):
        return None
    if len(lines) > 32 or sum(map(len, lines)) > 4096:
        return None
    match = re.fullmatch(
        r"""(?:const|let|var)\s+(\w{1,64})\s*=\s*pm\.response\.json\(\);\s*"""
        r"""pm\.collectionVariables\.set\((["'])([A-Za-z_]\w{0,63})\2,\s*\1\.(\w{1,64})\);?""",
        "\n".join(lines).strip(),
        re.ASCII,
    )
    if match and any(
        match[4] in schema.get("properties", {})
        for response in responses if response.status_code.startswith("2")
        for schema in response.schemas_by_content_type.values()
    ):
        return f"Static test mapping only: response.{match[4]} -> variable {match[3]}."
    return None


def _table_notes(
    text: str, body: RequestBodySpec | None, responses: list[ResponseSpec],
    errors: list[str], warnings: list[str], source: str,
) -> list[str]:
    """Use explicit table rows only. Do not infer requiredness from a sample."""
    fields: dict[str, list[dict[str, Any]]] = {}

    def index(node: dict[str, Any]) -> None:
        for key, value in node.get("properties", {}).items():
            fields.setdefault(key, []).append(node)
            index(value)
        if "items" in node:
            index(node["items"])

    if body:
        for schema in body.schemas_by_content_type.values():
            index(schema)
    notes: list[str] = []
    levels: dict[str, set[str]] = {}
    media: dict[str, set[str]] = {}
    numbers: set[str] = set()
    constraints: dict[str, set[str]] = {}
    header: list[str] = []
    for line in text[:32768].splitlines():
        if not line.strip().startswith("|"):
            header = []
            continue
        raw_cells = line.strip().strip("|").split("|")
        cells = [c.strip(" *\x60") for c in raw_cells]
        if not header:
            header = [c.lower() for c in cells]
            continue
        if len(cells) != len(header):
            continue
        name = cells[0]
        if header[0] in ("response code", "status code") and re.fullmatch("[1-5][0-9]{2}", name):
            if not any(r.status_code == name for r in responses):
                responses.append(ResponseSpec(status_code=name, is_error=name[0] in "45"))
                if name[0] in "45" and name not in errors:
                    errors.append(name)
            notes.append(f"HTTP {name} documented.")
        if header[0] != "parameter" or "required" not in header:
            continue
        if not re.fullmatch(r"[A-Za-z_]\w{0,63}", name, re.ASCII):
            continue
        level = cells[header.index("required")].lower().replace("\x60", "")
        if level in {"yes", "no", "optional", "conditional", "required"} or re.fullmatch(
            r"either \w{1,64} or \w{1,64}", level, re.ASCII
        ):
            levels.setdefault(name, set()).add(level)
            if "type" in header and cells[header.index("type")].lower() == "number":
                numbers.add(name)
            if "description" in header:
                description = raw_cells[header.index("description")].strip()
                # Retain only explicit, bounded contract labels, never arbitrary table prose.
                rules = constraints.setdefault(name, set())
                if "YYYY-MM-DD" in description:
                    rules.add("YYYY-MM-DD")
                if values := re.fullmatch(
                    r".*?Possible values:\s*(?:<br>)?\s*((?:\x60[A-Z][A-Z0-9_-]{0,31}\x60"
                    r",\s*){1,15}\x60[A-Z][A-Z0-9_-]{0,31}\x60)\.?", description
                ):
                    rules.add("one of " + values[1].replace("\x60", ""))
                if condition := re.search(
                    r"Mandatory if\s+(\w{1,48}) is '([A-Z][A-Z0-9_-]{0,31})'",
                    description.replace("*", "").replace("\x60", ""), re.ASCII,
                ):
                    rules.add(f"mandatory if {condition[1]} = {condition[2]}")
                media.setdefault(name, set()).update(re.findall(
                    r"data:([a-z0-9.+-]+/[a-z0-9.+-]+);base64,",
                    cells[header.index("description")], re.I,
                ))
    for name, choices in levels.items():
        parents = fields.get(name, [])
        if not parents:
            for key in fields:
                if key.replace("_", "") == name.replace("_", ""):
                    warnings.append(f"{source}: table '{name}' vs sample '{key}'. Verify spelling.")
                    if choices == {"optional"}:
                        notes.append(f"Table field {name} optional. Sample spelling unverified.")
            continue
        if len(parents) != 1 or len(choices) != 1:
            warnings.append(f"{source}: ambiguous requirement for '{name}'. Verify mapping.")
            continue
        parent = parents[0]
        prop = parent["properties"][name]
        level = next(iter(choices))
        prop["x-postman-requirement"] = level
        if len(constraints.get(name, set())) == 1:
            prop["x-postman-condition"] = next(iter(constraints[name]))
        if level in {"yes", "required"}:
            parent.setdefault("required", []).append(name)
        if name in numbers and prop["type"] == "integer":
            prop["type"] = "number"
        if len(media.get(name, set())) == 1 and prop.get("type") == "string":
            prop["x-postman-data-uri-prefix"] = f"data:{next(iter(media[name]))};base64,"
        notes.append(f"{name} ({level}).")
    clean = text[:32768].replace("*", "")
    if expiry := re.search(
        r"(?:token\b|bearer \[REDACTED\])[^\n.]{0,90}valid for up\s*to (\d{1,4} hours?)\b",
        clean, re.I,
    ):
        notes.append(f"Documented token validity up to {expiry[1]}.")
    if limit := re.search(r"total request size limit is (\d{1,5} [KM]B)\b", clean, re.I):
        notes.append(f"Total request size limit {limit[1]}.")
    return notes


def extract_postman_document(
    raw_bytes: bytes,
    *,
    source_id: str,
    filename: str,
    max_folder_depth: int = 16,
    max_items: int = 2000,
) -> PostmanParseResult:
    """Parse a Postman Collection v2.0/v2.1 document into ServiceSpec fragments & sections."""
    schema_version, doc = detect_and_validate_postman_bytes(raw_bytes)
    warnings: list[str] = []
    referenced_vars: set[str] = set()
    unresolved_vars: set[str] = set()

    info = doc["info"]
    title = _sanitize_free_text(str(info.get("name") or "Untitled Collection"))
    api_version_raw = info.get("version")
    api_version = (
        str(api_version_raw).strip()
        if isinstance(api_version_raw, str) and api_version_raw.strip()
        else f"postman-v{schema_version}"
    )
    description = _extract_description_text(info.get("description"))

    _scan_events(doc.get("event"), pointer="collection", warnings=warnings)
    collection_vars, var_display_rows = _extract_collection_variables(
        doc.get("variable"),
        warnings=warnings,
    )

    auth_schemes_by_name: dict[str, AuthSchemeSpec] = {}
    base_urls_by_url: dict[str, BaseUrlSpec] = {}
    endpoints: list[EndpointSpec] = []
    sections: list[ParsedDocSection] = []

    root_auth_declared, root_auth = _normalize_postman_auth(
        doc.get("auth"),
        source_id=source_id,
        filename=filename,
        pointer="auth",
        heading=title,
        warnings=warnings,
        referenced_vars=referenced_vars,
    )
    if root_auth_declared and root_auth is not None:
        auth_schemes_by_name[root_auth.name] = root_auth

    overview_lines = [
        f"Collection: {title} (Postman schema v{schema_version})",
    ]
    if description:
        overview_lines.append(description)
    if root_auth is not None:
        overview_lines.append(f"Collection auth: {root_auth.name} ({root_auth.scheme_type})")
    if var_display_rows:
        var_summary = ", ".join(f"{k}={v}" for k, v in var_display_rows)
        overview_lines.append(f"Variables: {var_summary}")

    sections.append(
        ParsedDocSection(
            section_order=len(sections),
            section_key="info",
            heading=f"{title} (Postman v{schema_version})",
            schema_path="info",
            content_text="\n".join(overview_lines),
        )
    )

    seen_items = 0

    def _walk_items(
        items: list[Any],
        *,
        pointer_prefix: str,
        folder_path: list[str],
        inherited_auth: AuthSchemeSpec | None,
        folder_depth: int,
        folder_doc: tuple[str, str] | None = None,
    ) -> None:
        nonlocal seen_items
        if folder_depth > max_folder_depth:
            raise ValidationDomainError(
                f"Postman folder nesting exceeds maximum allowed depth ({max_folder_depth})."
            )

        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                raise ValidationDomainError(
                    f"Malformed Postman item at '{pointer_prefix}[{idx}]': expected object."
                )
            seen_items += 1
            if seen_items > max_items:
                raise ValidationDomainError(
                    f"Postman collection exceeds maximum allowed items ({max_items})."
                )

            item_pointer = f"{pointer_prefix}[{idx}]"
            item_name = _sanitize_free_text(str(item.get("name") or f"Item {idx}"))
            _scan_events(item.get("event"), pointer=item_pointer, warnings=warnings)

            # Determine item-scoped auth inheritance (if this node sets auth or noauth)
            has_item_auth, item_auth = _normalize_postman_auth(
                item.get("auth"),
                source_id=source_id,
                filename=filename,
                pointer=f"{item_pointer}.auth",
                heading=" / ".join([*folder_path, item_name]),
                warnings=warnings,
                referenced_vars=referenced_vars,
            )
            effective_folder_auth = item_auth if has_item_auth else inherited_auth
            if (
                has_item_auth
                and item_auth is not None
                and item_auth.name not in auth_schemes_by_name
            ):
                auth_schemes_by_name[item_auth.name] = item_auth

            sub_items = item.get("item")
            if isinstance(sub_items, list):
                _walk_items(
                    sub_items,
                    pointer_prefix=f"{item_pointer}.item",
                    folder_path=[*folder_path, item_name],
                    inherited_auth=effective_folder_auth,
                    folder_depth=folder_depth + 1,
                    folder_doc=(
                        (f"{item_pointer}.description",
                         _extract_description_text(item.get("description")) or "")
                        if len(sub_items) == 1 else None
                    ),
                )
                continue

            if "request" not in item:
                warnings.append(
                    f"Skipped Postman item '{item_name}' at '{item_pointer}' without 'request' "
                    "or child 'item' array."
                )
                continue

            req_pointer = f"{item_pointer}.request"
            req_raw = item.get("request")
            if not isinstance(req_raw, dict):
                raise ValidationDomainError(
                    f"Malformed Postman request at '{req_pointer}': expected object."
                )

            method_raw = req_raw.get("method")
            if not isinstance(method_raw, str) or not method_raw.strip():
                raise ValidationDomainError(
                    f"Malformed Postman request at '{req_pointer}': missing HTTP 'method'."
                )
            method = method_raw.strip().upper()
            if method not in _STANDARD_HTTP_METHODS:
                warnings.append(
                    f"Non-standard HTTP method '{method}' at '{req_pointer}'; review manually."
                )

            req_heading = " / ".join([*folder_path, item_name])
            has_req_auth, req_auth = _normalize_postman_auth(
                req_raw.get("auth"),
                source_id=source_id,
                filename=filename,
                pointer=f"{req_pointer}.auth",
                heading=req_heading,
                warnings=warnings,
                referenced_vars=referenced_vars,
            )
            effective_auth = req_auth if has_req_auth else effective_folder_auth
            if has_req_auth and req_auth is not None and req_auth.name not in auth_schemes_by_name:
                auth_schemes_by_name[req_auth.name] = req_auth

            base_url_spec, norm_path, url_params, display_url = _parse_postman_url(
                req_raw.get("url"),
                pointer=req_pointer,
                heading=req_heading,
                source_id=source_id,
                filename=filename,
                collection_vars=collection_vars,
                referenced_vars=referenced_vars,
                unresolved_vars=unresolved_vars,
                warnings=warnings,
            )
            if base_url_spec is not None and base_url_spec.url not in base_urls_by_url:
                base_urls_by_url[base_url_spec.url] = base_url_spec

            header_params, header_ct = _parse_headers(
                req_raw.get("header"),
                referenced_vars=referenced_vars,
            )
            all_params = [*url_params, *header_params]

            req_body = _parse_postman_body(
                req_raw.get("body"),
                header_content_type=header_ct,
                pointer=req_pointer,
                referenced_vars=referenced_vars,
                warnings=warnings,
            )
            responses, error_codes = _parse_postman_responses(
                item.get("response"),
                warnings=warnings,
                pointer=item_pointer,
            )
            req_desc = _extract_description_text(req_raw.get("description"))

            auth_names = [effective_auth.name] if effective_auth is not None else []
            ev = EvidenceRef(
                source_id=source_id,
                filename=filename,
                format="postman_collection",
                schema_path=req_pointer,
                heading=req_heading,
                excerpt=f"{method} {norm_path} — {item_name}",
            )

            refs = [ev]
            if folder_doc and folder_doc[1]:
                location, text = folder_doc
                notes = _table_notes(text, req_body, responses, error_codes, warnings, location)
                if notes:
                    summary = " ".join(notes)
                    req_desc = " ".join(filter(None, [req_desc, summary]))
                    refs.append(ev.model_copy(update={
                        "schema_path": location, "excerpt": summary[:240],
                    }))
            if effective_auth and effective_auth.scheme == "bearer":
                origin = "explicit" if has_req_auth else "inherited"
                scheme = auth_schemes_by_name[effective_auth.name]
                if effective_auth.description != scheme.description:
                    origin = "distinct"
                    warnings.append(
                        f"{req_pointer}: distinct Bearer binding. Verify token routing."
                    )
                refs.append(ev.model_copy(update={
                    "schema_path": req_pointer + ".auth" if has_req_auth else req_pointer,
                    "excerpt": f"Postman Bearer source {origin}.",
                }))
            if binding := _test_binding(item.get("event"), responses):
                req_desc = " ".join(filter(None, [req_desc, binding]))
                refs.append(ev.model_copy(update={
                    "schema_path": f"{item_pointer}.event[0]", "excerpt": binding,
                }))
            ep_confidence: FactConfidence = (
                "inferred"
                if base_url_spec and base_url_spec.confidence == "unknown"
                else "documented"
            )
            endpoints.append(
                EndpointSpec(
                    operation_id=None,
                    method=method,
                    path=norm_path,
                    summary=item_name,
                    description=req_desc,
                    tags=list(folder_path),
                    auth_scheme_names=auth_names,
                    parameters=all_params,
                    request_body=req_body,
                    responses=responses,
                    error_codes=error_codes,
                    confidence=ep_confidence,
                    evidence=refs,
                )
            )

            section_lines = [
                f"{method} {norm_path}",
                f"Collection item: {req_heading} ({req_pointer})",
                f"URL: {display_url}",
            ]
            if req_desc:
                section_lines.append(req_desc)
            if auth_names:
                section_lines.append(f"Auth: {', '.join(auth_names)}")
            if all_params:
                param_summary = ", ".join(
                    f"{p.name} ({p.location}{' required' if p.required else ''})"
                    for p in all_params
                )
                section_lines.append(f"Parameters: {param_summary}")
            if req_body and req_body.content_types:
                section_lines.append(f"Request Body: {', '.join(req_body.content_types)}")
            if responses:
                resp_summary = ", ".join(r.status_code for r in responses)
                section_lines.append(f"Example Responses: {resp_summary}")

            sections.append(
                ParsedDocSection(
                    section_order=len(sections),
                    section_key=req_pointer,
                    heading=f"{req_heading} — {method} {norm_path}",
                    schema_path=req_pointer,
                    content_text="\n".join(section_lines),
                )
            )

    _walk_items(
        doc["item"],
        pointer_prefix="item",
        folder_path=[],
        inherited_auth=root_auth,
        folder_depth=1,
    )

    # Check unresolved variables across the entire collection
    for vname in sorted(referenced_vars):
        if vname not in collection_vars:
            unresolved_vars.add(vname)
    for vname in sorted(unresolved_vars):
        msg = f"Unresolved Postman variable '{{{{{vname}}}}}' referenced in collection."
        if msg not in warnings:
            warnings.append(msg)

    if not endpoints:
        warnings.append("Postman collection contains no request items; endpoints unknown.")

    return PostmanParseResult(
        title=title,
        api_version=api_version,
        collection_schema_version=schema_version,
        description=description,
        base_urls=list(base_urls_by_url.values()),
        auth_schemes=list(auth_schemes_by_name.values()),
        endpoints=endpoints,
        sections=sections,
        warnings=warnings,
        referenced_variables=sorted(referenced_vars),
        unresolved_variables=sorted(unresolved_vars),
    )
