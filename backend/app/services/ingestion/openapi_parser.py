"""Safe OpenAPI 3.x (JSON/YAML) parser and deterministic section/fact extractor."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote

import yaml

from app.core.errors import ValidationDomainError
from app.schemas.documentation import (
    ApiConstraintSpec,
    AuthSchemeSpec,
    BaseUrlSpec,
    DocSourceType,
    EndpointSpec,
    EvidenceRef,
    ParameterSpec,
    RequestBodySpec,
    ResponseSpec,
)

_HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options", "trace")
_MAX_NESTING_DEPTH = 40
_MAX_REF_DEPTH = 16
_MAX_YAML_ALIASES = 100


class _BoundedAliasSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader that caps alias expansions to defend against YAML bombs."""

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._alias_count = 0

    def fetch_alias(self) -> Any:
        self._alias_count += 1
        if self._alias_count > _MAX_YAML_ALIASES:
            raise ValidationDomainError(
                f"YAML document exceeds maximum alias limit ({_MAX_YAML_ALIASES})."
            )
        return super().fetch_alias()  # type: ignore[no-untyped-call]


@dataclass(frozen=True, slots=True)
class ParsedDocSection:
    """Intermediate extracted documentation section ready for DB persistence & FTS."""

    section_order: int
    section_key: str
    heading: str
    schema_path: str
    content_text: str
    page_number: int | None = None


@dataclass(slots=True)
class OpenApiParseResult:
    """Structured facts and sections extracted deterministically from one OpenAPI 3.x doc."""

    title: str
    api_version: str
    description: str | None
    base_urls: list[BaseUrlSpec] = field(default_factory=list)
    auth_schemes: list[AuthSchemeSpec] = field(default_factory=list)
    endpoints: list[EndpointSpec] = field(default_factory=list)
    sections: list[ParsedDocSection] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    constraints: list[ApiConstraintSpec] = field(default_factory=list)


def _check_max_depth(value: Any, *, depth: int = 0) -> None:
    if depth > _MAX_NESTING_DEPTH:
        raise ValidationDomainError(
            f"Document nesting exceeds maximum allowed depth ({_MAX_NESTING_DEPTH})."
        )
    if isinstance(value, dict):
        for child in value.values():
            _check_max_depth(child, depth=depth + 1)
    elif isinstance(value, list):
        for item in value:
            _check_max_depth(item, depth=depth + 1)


def _unescape_json_pointer(token: str) -> str:
    return unquote(token).replace("~1", "/").replace("~0", "~")


def _lookup_json_pointer(root: dict[str, Any], ref: str) -> Any:
    if not ref.startswith("#/"):
        raise ValidationDomainError(
            f"External or non-internal $ref target is not allowed: {ref!r}."
        )
    parts = [_unescape_json_pointer(part) for part in ref[2:].split("/")]
    current: Any = root
    for part in parts:
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list):
            try:
                idx = int(part)
                current = current[idx]
            except (ValueError, IndexError) as exc:
                raise ValidationDomainError(
                    f"Unresolvable internal $ref pointer: {ref!r}."
                ) from exc
        else:
            raise ValidationDomainError(f"Unresolvable internal $ref pointer: {ref!r}.")
    return current


def _resolve_internal_refs(
    node: Any,
    *,
    root: dict[str, Any],
    warnings: list[str],
    seen_refs: frozenset[str] = frozenset(),
    depth: int = 0,
    ref_depth: int = 0,
    budget: list[int] | None = None,
) -> Any:
    """Resolve `#/...` JSON Pointers safely while preserving cycle structure and bounds."""
    if budget is None:
        budget = [100_000]
    budget[0] -= 1
    if budget[0] < 0:
        raise ValidationDomainError("OpenAPI operation exceeded the reference expansion budget.")
    if depth > _MAX_NESTING_DEPTH:
        raise ValidationDomainError("Expanded schema exceeds the safe nesting depth.")
    if ref_depth > _MAX_REF_DEPTH:
        msg = f"Stopped $ref resolution at max reference depth ({_MAX_REF_DEPTH})."
        if msg not in warnings:
            warnings.append(msg)
        return node

    if isinstance(node, list):
        return [
            _resolve_internal_refs(
                item,
                root=root,
                warnings=warnings,
                budget=budget, seen_refs=seen_refs,
                depth=depth + 1,
                ref_depth=ref_depth,
            )
            for item in node
        ]

    if not isinstance(node, dict):
        return node

    ref_val = node.get("$ref")
    if isinstance(ref_val, str):
        if not ref_val.startswith("#/"):
            raise ValidationDomainError(
                f"External or unsafe $ref target is not permitted: {ref_val!r}."
            )
        target = _lookup_json_pointer(root, ref_val)
        if ref_val in seen_refs:
            msg = f"Detected cyclic $ref '{ref_val}'; preserved circular marker."
            if msg not in warnings:
                warnings.append(msg)
            marker: dict[str, Any] = {"$circular_ref": ref_val}
            if isinstance(target, dict) and isinstance(target.get("type"), str):
                marker["type"] = target["type"]
            return marker
        resolved_target = _resolve_internal_refs(
            target,
            root=root,
            warnings=warnings,
            budget=budget, seen_refs=seen_refs | {ref_val},
            depth=depth + 1,
            ref_depth=ref_depth + 1,
        )
        if isinstance(resolved_target, dict) and len(node) > 1:
            merged = dict(resolved_target)
            for key, val in node.items():
                if key != "$ref":
                    merged[key] = _resolve_internal_refs(
                        val,
                        root=root,
                        warnings=warnings,
                        budget=budget, seen_refs=seen_refs,
                        depth=depth + 1,
                        ref_depth=ref_depth,
                    )
            return merged
        return resolved_target

    return {
        str(k): _resolve_internal_refs(
            v,
            root=root,
            warnings=warnings,
            budget=budget, seen_refs=seen_refs,
            depth=depth + 1,
            ref_depth=ref_depth,
        )
        for k, v in node.items()
    }


def _scan_for_external_refs(node: Any) -> None:
    """Validate that no external or unsafe `$ref` exists anywhere in the document."""
    if isinstance(node, dict):
        ref_val = node.get("$ref")
        if isinstance(ref_val, str) and not ref_val.startswith("#/"):
            raise ValidationDomainError(
                f"External or unsafe $ref target is not permitted: {ref_val!r}."
            )
        for child in node.values():
            _scan_for_external_refs(child)
    elif isinstance(node, list):
        for item in node:
            _scan_for_external_refs(item)


def _decode_and_load_dict(
    raw_bytes: bytes,
    *,
    filename: str,
) -> tuple[DocSourceType, dict[str, Any]]:
    if not raw_bytes:
        raise ValidationDomainError("Uploaded documentation file is empty.")
    if b"\x00" in raw_bytes:
        raise ValidationDomainError("Uploaded file contains null bytes and cannot be binary.")

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValidationDomainError("Documentation file must be valid UTF-8 text.") from exc

    stripped = text.lstrip()
    if not stripped:
        raise ValidationDomainError("Uploaded documentation file contains only whitespace.")

    lower_name = filename.lower()
    is_json_hint = lower_name.endswith(".json") or stripped.startswith("{")

    parsed: Any
    source_type: DocSourceType
    if is_json_hint:
        source_type = "openapi_json"
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            if not lower_name.endswith(".json") and not lower_name.endswith((".yaml", ".yml")):
                raise ValidationDomainError(
                    "Invalid OpenAPI document; expected valid JSON or YAML."
                ) from exc
            if lower_name.endswith(".json"):
                raise ValidationDomainError(f"Invalid JSON syntax: {exc.msg}") from exc
            source_type = "openapi_yaml"
            parsed = _safe_load_yaml(text)
    else:
        source_type = "openapi_yaml"
        parsed = _safe_load_yaml(text)

    if not isinstance(parsed, dict):
        raise ValidationDomainError("OpenAPI root document must be a JSON/YAML object.")

    _check_max_depth(parsed)
    return source_type, parsed


def _safe_load_yaml(text: str) -> Any:
    loader = _BoundedAliasSafeLoader(text)
    try:
        return loader.get_single_data()
    except ValidationDomainError:
        raise
    except yaml.YAMLError as exc:
        raise ValidationDomainError(f"Invalid or unsafe YAML content: {exc}") from exc
    finally:
        loader.dispose()  # type: ignore[no-untyped-call]


def _validate_openapi_3_root(doc: dict[str, Any]) -> None:
    version = doc.get("openapi")
    if not isinstance(version, str) or not version.strip().startswith("3."):
        swagger_ver = doc.get("swagger")
        if isinstance(swagger_ver, str):
            raise ValidationDomainError(
                f"Unsupported Swagger version '{swagger_ver}'. OpenAPI 3.x is required."
            )
        raise ValidationDomainError(
            "Missing or unsupported 'openapi' field; expected OpenAPI 3.x specification."
        )
    info = doc.get("info")
    if not isinstance(info, dict) or not isinstance(info.get("title"), str):
        raise ValidationDomainError("OpenAPI document must define 'info.title'.")
    paths = doc.get("paths")
    components = doc.get("components")
    if paths is not None and not isinstance(paths, dict):
        raise ValidationDomainError("OpenAPI 'paths' field must be an object when provided.")
    if components is not None and not isinstance(components, dict):
        raise ValidationDomainError("OpenAPI 'components' field must be an object when provided.")
    if paths is None and components is None:
        raise ValidationDomainError("OpenAPI document must define 'paths' or 'components'.")
    _scan_for_external_refs(doc)


def detect_and_validate_openapi_bytes(
    raw_bytes: bytes,
    *,
    filename: str,
) -> tuple[DocSourceType, dict[str, Any]]:
    """Decode, safely parse, and validate OpenAPI 3.x structure during intake."""
    source_type, doc = _decode_and_load_dict(raw_bytes, filename=filename)
    _validate_openapi_3_root(doc)
    return source_type, doc


def _expand_server_url(server: dict[str, Any]) -> str:
    raw_url = str(server.get("url") or "").strip()
    variables = server.get("variables")
    if isinstance(variables, dict):
        for var_name, var_meta in variables.items():
            if isinstance(var_meta, dict) and "default" in var_meta:
                raw_url = raw_url.replace(f"{{{var_name}}}", str(var_meta["default"]))
    return raw_url


def _extract_security_names(security_list: Any) -> list[str]:
    names: list[str] = []
    if not isinstance(security_list, list):
        return names
    for req in security_list:
        if isinstance(req, dict):
            for scheme_name in req:
                s_name = str(scheme_name)
                if s_name not in names:
                    names.append(s_name)
    return names


def extract_openapi_document(
    raw_bytes: bytes,
    *,
    source_id: str,
    filename: str,
) -> tuple[DocSourceType, OpenApiParseResult]:
    """Parse OpenAPI 3.x bytes into sections and normalized ServiceSpec fragments."""
    source_type, doc = detect_and_validate_openapi_bytes(raw_bytes, filename=filename)
    warnings: list[str] = []

    info = doc["info"]
    title = str(info.get("title") or "Untitled API").strip()
    api_version = str(info.get("version") or "unknown").strip()
    description_raw = info.get("description")
    description = str(description_raw).strip() if isinstance(description_raw, str) else None

    result = OpenApiParseResult(
        title=title,
        api_version=api_version,
        description=description,
        warnings=warnings,
    )
    sections: list[ParsedDocSection] = []

    info_text = f"Service: {title} (version {api_version})"
    if description:
        info_text = f"{info_text}\n{description}"
    sections.append(
        ParsedDocSection(
            section_order=len(sections),
            section_key="info",
            heading=f"{title} ({api_version})",
            schema_path="info",
            content_text=info_text,
        )
    )

    # Servers / Base URLs
    raw_servers = doc.get("servers")
    if isinstance(raw_servers, list) and raw_servers:
        server_lines: list[str] = []
        for idx, srv in enumerate(raw_servers):
            if not isinstance(srv, dict):
                continue
            url = _expand_server_url(srv)
            if not url:
                continue
            raw_desc = srv.get("description")
            desc = str(raw_desc).strip() if isinstance(raw_desc, str) else None
            ev = EvidenceRef(
                source_id=source_id,
                filename=filename,
                format=source_type,
                schema_path=f"servers[{idx}]",
                excerpt=f"{url}" + (f" ({desc})" if desc else ""),
            )
            result.base_urls.append(
                BaseUrlSpec(url=url, description=desc, confidence="documented", evidence=[ev])
            )
            server_lines.append(ev.excerpt or url)
        if server_lines:
            sections.append(
                ParsedDocSection(
                    section_order=len(sections),
                    section_key="servers",
                    heading="Base URLs & Environments",
                    schema_path="servers",
                    content_text="\n".join(server_lines),
                )
            )
    else:
        warnings.append("No 'servers' array defined in OpenAPI document; base URLs unknown.")

    # Security Schemes
    components = doc.get("components")
    raw_schemes = components.get("securitySchemes") if isinstance(components, dict) else None
    if isinstance(raw_schemes, dict):
        for scheme_name, scheme_obj in raw_schemes.items():
            resolved_scheme = _resolve_internal_refs(scheme_obj, root=doc, warnings=warnings)
            if not isinstance(resolved_scheme, dict):
                continue
            s_name = str(scheme_name)
            s_type = str(resolved_scheme.get("type") or "unknown")
            s_loc = (
                str(resolved_scheme["in"])
                if isinstance(resolved_scheme.get("in"), str)
                else ("header" if s_type == "http" else None)
            )
            s_header = (
                str(resolved_scheme["name"])
                if isinstance(resolved_scheme.get("name"), str)
                else ("Authorization" if s_type == "http" else None)
            )
            s_scheme = (
                str(resolved_scheme["scheme"])
                if isinstance(resolved_scheme.get("scheme"), str)
                else None
            )
            s_bearer = (
                str(resolved_scheme["bearerFormat"])
                if isinstance(resolved_scheme.get("bearerFormat"), str)
                else None
            )
            s_desc = (
                str(resolved_scheme["description"]).strip()
                if isinstance(resolved_scheme.get("description"), str)
                else None
            )
            schema_path = f"components.securitySchemes.{s_name}"
            ev = EvidenceRef(
                source_id=source_id,
                filename=filename,
                format=source_type,
                schema_path=schema_path,
                excerpt=f"{s_name}: type={s_type}"
                + (f", scheme={s_scheme}" if s_scheme else "")
                + (f", in={s_loc}, name={s_header}" if s_header else ""),
            )
            result.auth_schemes.append(
                AuthSchemeSpec(
                    name=s_name,
                    scheme_type=s_type,
                    location=s_loc,
                    header_or_param_name=s_header,
                    scheme=s_scheme,
                    bearer_format=s_bearer,
                    description=s_desc,
                    confidence="documented",
                    evidence=[ev],
                )
            )
            sections.append(
                ParsedDocSection(
                    section_order=len(sections),
                    section_key=schema_path,
                    heading=f"Auth Scheme: {s_name}",
                    schema_path=schema_path,
                    content_text=ev.excerpt or s_name,
                )
            )

    root_security_names = _extract_security_names(doc.get("security"))

    # Paths & Operations
    raw_paths = doc.get("paths")
    if isinstance(raw_paths, dict):
        for raw_path, raw_path_item in raw_paths.items():
            if not isinstance(raw_path_item, dict):
                continue
            path_item = raw_path_item
            if isinstance(path_item.get("$ref"), str):
                resolved_pi = _resolve_internal_refs(
                    {"$ref": path_item["$ref"]}, root=doc, warnings=warnings
                )
                if not isinstance(resolved_pi, dict):
                    continue
                path_item = resolved_pi

            raw_path_params = path_item.get("parameters")
            path_params: list[Any] = (
                _resolve_internal_refs(raw_path_params, root=doc, warnings=warnings)
                if isinstance(raw_path_params, list)
                else []
            )
            for method in _HTTP_METHODS:
                op_raw = path_item.get(method)
                if not isinstance(op_raw, dict):
                    continue
                op = _resolve_internal_refs(op_raw, root=doc, warnings=warnings)
                if not isinstance(op, dict):
                    continue

                schema_path = f"paths.{raw_path}.{method}"
                raw_op_params = op.get("parameters")
                op_params: list[Any] = raw_op_params if isinstance(raw_op_params, list) else []
                merged_params = _merge_parameters(
                    path_params,
                    op_params,
                    source_id=source_id,
                    filename=filename,
                    source_type=source_type,
                    path=f"paths.{raw_path}",
                    operation=schema_path,
                )

                if "security" in op:
                    auth_names = _extract_security_names(op.get("security"))
                else:
                    auth_names = list(root_security_names)

                req_body = _extract_request_body(op.get("requestBody"))
                responses, error_codes = _extract_responses(op.get("responses"))

                raw_summary = op.get("summary")
                summary = str(raw_summary).strip() if isinstance(raw_summary, str) else None
                op_desc = (
                    str(op.get("description")).strip()
                    if isinstance(op.get("description"), str)
                    else None
                )
                tags = (
                    [str(t) for t in op.get("tags", []) if isinstance(t, str)]
                    if isinstance(op.get("tags"), list)
                    else []
                )
                operation_id = (
                    str(op["operationId"]).strip()
                    if isinstance(op.get("operationId"), str)
                    else None
                )

                ev = EvidenceRef(
                    source_id=source_id,
                    filename=filename,
                    format=source_type,
                    schema_path=schema_path,
                    excerpt=f"{method.upper()} {raw_path}" + (f" — {summary}" if summary else ""),
                )

                callbacks = op.get("callbacks")
                if isinstance(callbacks, dict):
                    for key, callback in callbacks.items():
                        # Callback expressions can contain credentials or user-controlled URLs.
                        # Never resolve, render or follow them. Preserve the schema anchor.
                        if not isinstance(key, str) or not re.fullmatch(r"[\w.-]{1,80}", key):
                            result.warnings.append("Unresolved callback name. Review manually.")
                            continue
                        methods: set[str] = set()
                        fields: set[str] = set()
                        if isinstance(callback, dict):
                            for resource in callback.values():
                                if not isinstance(resource, dict):
                                    continue
                                for verb in _HTTP_METHODS:
                                    handler = resource.get(verb)
                                    if not isinstance(handler, dict):
                                        continue
                                    methods.add(verb.upper())
                                    body = _extract_request_body(handler.get("requestBody"))
                                    if body:
                                        for shape in body.schemas_by_content_type.values():
                                            required = shape.get("required")
                                            if isinstance(required, list):
                                                fields.update(
                                                    k for k in required if isinstance(k, str)
                                                    and re.fullmatch(r"[\w.-]{1,64}", k)
                                                )
                        summary_text = (
                            f"{method.upper()} {raw_path} callback {key}. "
                            f"Methods: {', '.join(sorted(methods)) or 'unresolved'}. "
                            f"Required fields: {', '.join(sorted(fields)) or 'unresolved'}."
                        )
                        result.constraints.append(ApiConstraintSpec(
                            category="callback",
                            summary=summary_text,
                            evidence=[ev.model_copy(update={
                                "schema_path": f"{schema_path}.callbacks.{key}",
                                "excerpt": summary_text[:240],
                            })],
                        ))

                servers = op.get("servers", path_item.get("servers"))
                urls = (
                    [_expand_server_url(s) for s in servers if isinstance(s, dict)]
                    if isinstance(servers, list)
                    else [server.url for server in result.base_urls]
                )
                endpoint = EndpointSpec(
                    server_urls=list(dict.fromkeys(url for url in urls if url)),
                    operation_id=operation_id,
                    method=method.upper(),
                    path=str(raw_path),
                    summary=summary,
                    description=op_desc,
                    tags=tags,
                    auth_scheme_names=auth_names,
                    parameters=merged_params,
                    request_body=req_body,
                    responses=responses,
                    error_codes=error_codes,
                    confidence="documented",
                    evidence=[ev],
                )
                result.endpoints.append(endpoint)

                param_summary = ", ".join(
                    f"{p.name} ({p.location}{' required' if p.required else ''})"
                    for p in merged_params
                )
                section_parts = [f"{method.upper()} {raw_path}"]
                if operation_id:
                    section_parts.append(f"operationId: {operation_id}")
                if summary:
                    section_parts.append(summary)
                if op_desc:
                    section_parts.append(op_desc)
                if param_summary:
                    section_parts.append(f"Parameters: {param_summary}")
                if error_codes:
                    section_parts.append(f"Error codes: {', '.join(error_codes)}")

                sections.append(
                    ParsedDocSection(
                        section_order=len(sections),
                        section_key=schema_path,
                        heading=f"{method.upper()} {raw_path}",
                        schema_path=schema_path,
                        content_text="\n".join(section_parts),
                    )
                )

    result.sections = sections
    return source_type, result


def _merge_parameters(
    path_params: list[Any],
    op_params: list[Any],
    *,
    source_id: str,
    filename: str,
    source_type: DocSourceType,
    path: str,
    operation: str,
) -> list[ParameterSpec]:
    combined: dict[tuple[str, str], ParameterSpec] = {}
    located = [(f"{path}.parameters[{i}]", p) for i, p in enumerate(path_params)]
    located.extend((f"{operation}.parameters[{i}]", p) for i, p in enumerate(op_params))
    for pointer, raw in located:
        if not isinstance(raw, dict):
            continue
        name = raw.get("name")
        loc = raw.get("in")
        if not isinstance(name, str) or not isinstance(loc, str):
            continue
        schema_def = raw["schema"] if isinstance(raw.get("schema"), dict) else {}
        desc = str(raw["description"]).strip() if isinstance(raw.get("description"), str) else None
        combined[(name, loc)] = ParameterSpec(
            name=name,
            location=loc,
            form_csv=(raw.get("style", "form") == "form" and raw.get("explode") is False)
            if loc == "query" and schema_def.get("type") == "array" else None,
            evidence=[
                EvidenceRef(
                    source_id=source_id,
                    filename=filename,
                    format=source_type,
                    schema_path=pointer,
                    excerpt=f"{loc} {name} (required={bool(raw.get('required') or loc == 'path')})",
                )
            ],
            required=bool(raw.get("required", False) or loc == "path"),
            schema_def=schema_def,
            description=desc,
            confidence="documented",
        )
    return list(combined.values())


def _compose_schema(node: dict[str, Any]) -> dict[str, Any]:
    """Flatten compatible object intersections. Preserve incompatible branches for review."""
    out = dict(node)
    if isinstance(node.get("properties"), dict):
        out["properties"] = {
            key: _compose_schema(value) if isinstance(value, dict) else value
            for key, value in node["properties"].items()
        }
    if isinstance(node.get("items"), dict):
        out["items"] = _compose_schema(node["items"])
    parts = node.get("allOf")
    if not isinstance(parts, list) or not parts:
        return out
    # Never synthesize a union of alternative schemas or overwrite competing constraints.
    combined = {k:v for k,v in out.items() if k != "allOf"}
    for child in parts:
        if not isinstance(child, dict):
            return out
        for key, val in _compose_schema(child).items():
            if key == "required" and isinstance(val, list):
                prior = combined.get(key, [])
                if not isinstance(prior, list) or not all(isinstance(s,str) for s in prior+val):
                    return out
                combined[key] = list(dict.fromkeys(prior+val))
            elif key == "properties" and isinstance(val, dict):
                props = combined.get(key, {})
                if not isinstance(props, dict) or any(
                    k in props and props[k] != v for k,v in val.items()
                ):
                    return out
                combined[key] = {**props, **val}
            elif key in combined and combined[key] != val:
                return out
            else:
                combined[key] = val
    return combined


def _extract_request_body(raw_body: Any) -> RequestBodySpec | None:
    if not isinstance(raw_body, dict):
        return None
    content = raw_body.get("content")
    schemas: dict[str, dict[str, Any]] = {}
    content_types: list[str] = []
    if isinstance(content, dict):
        for ctype, media_obj in content.items():
            ct_str = str(ctype)
            content_types.append(ct_str)
            if isinstance(media_obj, dict) and isinstance(media_obj.get("schema"), dict):
                schemas[ct_str] = _compose_schema(media_obj["schema"])
    desc = (
        str(raw_body["description"]).strip()
        if isinstance(raw_body.get("description"), str)
        else None
    )
    return RequestBodySpec(
        required=bool(raw_body.get("required", False)),
        content_types=content_types,
        schemas_by_content_type=schemas,
        description=desc,
        confidence="documented",
    )


def _extract_responses(raw_responses: Any) -> tuple[list[ResponseSpec], list[str]]:
    if not isinstance(raw_responses, dict):
        return [], []
    responses: list[ResponseSpec] = []
    error_codes: list[str] = []
    for raw_code, resp_obj in raw_responses.items():
        if not isinstance(resp_obj, dict):
            continue
        code = str(raw_code)
        is_error = code == "default" or code.startswith(("4", "5"))
        if is_error and code not in error_codes:
            error_codes.append(code)
        content = resp_obj.get("content")
        schemas: dict[str, dict[str, Any]] = {}
        content_types: list[str] = []
        if isinstance(content, dict):
            for ctype, media_obj in content.items():
                ct_str = str(ctype)
                content_types.append(ct_str)
                if isinstance(media_obj, dict) and isinstance(media_obj.get("schema"), dict):
                    schemas[ct_str] = _compose_schema(media_obj["schema"])
        desc = (
            str(resp_obj["description"]).strip()
            if isinstance(resp_obj.get("description"), str)
            else None
        )
        responses.append(
            ResponseSpec(
                status_code=code,
                description=desc,
                content_types=content_types,
                schemas_by_content_type=schemas,
                is_error=is_error,
                confidence="documented",
            )
        )
    return responses, error_codes
