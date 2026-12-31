"""Normalize and merge multi-source documentation results into a unified ServiceSpec."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import Any

from app.schemas.documentation import (
    ApiConstraintSpec,
    AuthSchemeSpec,
    BaseUrlSpec,
    ConflictAlternativeEntry,
    ConflictRecord,
    DocSourceType,
    EndpointSpec,
    ErrorFormatSpec,
    EvidenceRef,
    PaginationSpec,
    ParameterSpec,
    RateLimitSpec,
    ServiceSpec,
)
from app.services.ingestion.openapi_parser import OpenApiParseResult
from app.services.ingestion.postman_parser import PostmanParseResult
from app.services.spec.enrichment import EnrichedTextDocResult

StructuredApiParseResult = OpenApiParseResult | PostmanParseResult | EnrichedTextDocResult
SOURCE_PRECEDENCE_RULE = "OpenAPI > Postman > Markdown > HTML > PDF"


def summarize_parse_result_contributions(res: StructuredApiParseResult) -> dict[str, int]:
    """Extract factual per-source contribution counts for ServiceSpec.source_summary."""
    if isinstance(res, EnrichedTextDocResult):
        req_headers_count = len(res.required_headers)
        error_formats_count = len(res.error_formats)
        rate_limits_count = len(res.rate_limits)
        pagination_count = len(res.pagination)
        constraints_count = len(res.constraints)
    else:
        req_headers_count = sum(
            1
            for ep in res.endpoints
            for p in ep.parameters
            if p.location == "header" and p.required
        )
        error_formats_count = sum(
            bool(schema)
            for ep in res.endpoints
            for response in ep.responses
            if response.is_error
            for schema in response.schemas_by_content_type.values()
        )
        rate_limits_count = 0
        pagination_count = 0
        constraints_count = len(res.constraints) if isinstance(res, OpenApiParseResult) else 0

    return {
        "endpoints_count": len(res.endpoints),
        "auth_schemes_count": len(res.auth_schemes),
        "required_headers_count": req_headers_count,
        "error_formats_count": error_formats_count,
        "base_urls_count": len(res.base_urls),
        "rate_limits_count": rate_limits_count,
        "pagination_count": pagination_count,
        "constraints_count": constraints_count,
        "warnings_count": len(res.warnings),
    }


def compute_doc_bundle_hash(source_hashes: Sequence[str]) -> str:
    """Compute a deterministic SHA-256 digest over sorted source SHA-256 hashes."""
    joined = "|".join(sorted(source_hashes))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def _source_precedence(res: StructuredApiParseResult) -> int:
    """Return merge authority rank (lower is higher precedence)."""
    if isinstance(res, OpenApiParseResult):
        return 0
    if isinstance(res, PostmanParseResult):
        return 1
    if res.source_format == "markdown":
        return 2
    if res.source_format == "html":
        return 3
    return 4


def _uses_bearer_header(auth: AuthSchemeSpec) -> bool:
    return (
        auth.scheme_type.lower() == "http"
        and (auth.scheme or "").lower() == "bearer"
        and (auth.location or "header").lower() == "header"
        and (auth.header_or_param_name or "Authorization").lower() == "authorization"
    )


def _result_format(res: StructuredApiParseResult) -> DocSourceType:
    if isinstance(res, OpenApiParseResult):
        for ep in res.endpoints:
            if ep.evidence:
                return ep.evidence[0].format
        for auth in res.auth_schemes:
            if auth.evidence:
                return auth.evidence[0].format
        for base in res.base_urls:
            if base.evidence:
                return base.evidence[0].format
        return "openapi_yaml"
    if isinstance(res, PostmanParseResult):
        return "postman_collection"
    return res.source_format


def _annotate_evidence(
    evidence_list: Sequence[EvidenceRef],
    *,
    extraction_method: str,
    default_confidence: str,
    origin_meta: dict[str, tuple[str, str | None]],
) -> list[EvidenceRef]:
    annotated: list[EvidenceRef] = []
    for ev in evidence_list:
        meta = origin_meta.get(ev.source_id)
        updates: dict[str, Any] = {}
        if ev.extraction_method is None:
            updates["extraction_method"] = extraction_method
        if ev.confidence is None:
            updates["confidence"] = default_confidence
        if meta is not None:
            if ev.origin_kind is None:
                updates["origin_kind"] = meta[0]
            if ev.origin_url is None and meta[1] is not None:
                updates["origin_url"] = meta[1]
        annotated.append(ev.model_copy(update=updates) if updates else ev)
    return annotated


def _merge_evidence(existing: list[EvidenceRef], incoming: Sequence[EvidenceRef]) -> None:
    seen = {
        (ev.source_id, ev.schema_path, ev.page_number, ev.line_start, ev.anchor) for ev in existing
    }
    for ev in incoming:
        key = (ev.source_id, ev.schema_path, ev.page_number, ev.line_start, ev.anchor)
        if key not in seen:
            existing.append(ev)
            seen.add(key)


def _extraction_method_for_res(res: StructuredApiParseResult) -> str:
    if isinstance(res, OpenApiParseResult):
        return "openapi_schema"
    if isinstance(res, PostmanParseResult):
        return "postman_collection"
    if res.source_format == "markdown":
        return "markdown_heading_pattern"
    if res.source_format == "html":
        return "html_dom_pattern"
    return "pdf_text_pattern"


def build_service_spec_bundle(
    *,
    parsed_results: Sequence[StructuredApiParseResult],
    doc_bundle_hash: str,
    documentation_references: Sequence[EvidenceRef] = (),
    extra_warnings: Sequence[str] = (),
    source_summary: Sequence[dict[str, Any]] = (),
) -> ServiceSpec:
    """Merge multi-source documentation results into one evidence-backed `ServiceSpec`."""
    if not parsed_results:
        raise ValueError("Cannot build ServiceSpec without parsed documentation results.")

    # Build origin & filename lookups from source_summary so provenance flows cleanly.
    origin_meta: dict[str, tuple[str, str | None]] = {}
    filename_by_source_id: dict[str, str] = {}
    for entry in source_summary:
        sid = entry.get("source_id")
        okind = entry.get("origin_kind")
        ourl = entry.get("origin_url")
        fname = entry.get("filename")
        if isinstance(sid, str) and isinstance(okind, str):
            origin_meta[sid] = (okind, ourl if isinstance(ourl, str) else None)
        if isinstance(sid, str) and isinstance(fname, str) and fname:
            filename_by_source_id[sid] = fname

    ordered_results = sorted(parsed_results, key=_source_precedence)
    primary = ordered_results[0]

    base_urls_by_url: dict[str, BaseUrlSpec] = {}
    auth_by_name: dict[str, AuthSchemeSpec] = {}
    endpoints_by_key: dict[tuple[str, str], EndpointSpec] = {}
    endpoint_precedence_by_key: dict[tuple[str, str], int] = {}
    required_headers_by_name: dict[str, ParameterSpec] = {}
    rate_limits_by_key: dict[tuple[str, int | None, str | None], RateLimitSpec] = {}
    pagination_by_key: dict[tuple[str, str | None, str | None], PaginationSpec] = {}
    error_formats_by_key: dict[tuple[tuple[str, ...], str | None], ErrorFormatSpec] = {}
    constraints_by_key: dict[tuple[str, str], ApiConstraintSpec] = {}
    conflicts: list[ConflictRecord] = []
    conflict_keys: set[tuple[str, str]] = set()
    warnings: list[str] = []
    all_doc_refs: list[EvidenceRef] = list(documentation_references)

    primary_auth_names_by_source: list[tuple[DocSourceType, set[str], list[EvidenceRef]]] = []

    def _enrich_conflict_record(record: ConflictRecord) -> ConflictRecord:
        primary_ev = next(
            (
                ev
                for ev in record.evidence
                if record.primary_format and ev.format == record.primary_format
            ),
            record.evidence[0] if record.evidence else None,
        )
        primary_source_id = record.primary_source_id or (
            primary_ev.source_id if primary_ev else None
        )
        primary_filename = record.primary_source_filename or (
            primary_ev.filename if primary_ev else None
        )
        if not primary_filename and primary_source_id:
            primary_filename = filename_by_source_id.get(primary_source_id)

        competing_entries = list(record.competing_entries)
        if not competing_entries and record.competing_values:
            non_primary_evs = [
                ev
                for ev in record.evidence
                if (
                    (primary_source_id and ev.source_id != primary_source_id)
                    or (record.primary_format and ev.format != record.primary_format)
                )
            ]
            fallback_evs = non_primary_evs or list(record.evidence)
            for idx, comp_val in enumerate(record.competing_values):
                matched_ev = next(
                    (
                        ev
                        for ev in fallback_evs
                        if comp_val.lower().startswith(f"{ev.format.lower()}:")
                    ),
                    fallback_evs[min(idx, len(fallback_evs) - 1)] if fallback_evs else None,
                )
                comp_src_id = matched_ev.source_id if matched_ev else None
                comp_filename = matched_ev.filename if matched_ev else None
                if not comp_filename and comp_src_id:
                    comp_filename = filename_by_source_id.get(comp_src_id)
                competing_entries.append(
                    ConflictAlternativeEntry(
                        value=comp_val,
                        source_id=comp_src_id,
                        filename=comp_filename,
                        format=matched_ev.format if matched_ev else None,
                    )
                )

        if record.resolution_reason:
            resolution_reason = record.resolution_reason
        elif record.resolution_status == "unresolved_conflict":
            resolution_reason = (
                "Conflicting values across documentation sources require developer verification; "
                "competing candidates are preserved without picking an unverified default."
            )
        else:
            fmt_label = (record.primary_format or "primary source").upper()
            src_label = f" ({primary_filename})" if primary_filename else ""
            resolution_reason = (
                f"Retained value from {fmt_label}{src_label} per backend source precedence; "
                "alternative value(s) preserved for traceability."
            )

        return record.model_copy(
            update={
                "primary_source_id": primary_source_id,
                "primary_source_filename": primary_filename,
                "precedence_rule": record.precedence_rule or SOURCE_PRECEDENCE_RULE,
                "resolution_reason": resolution_reason,
                "competing_entries": competing_entries,
            }
        )

    def _add_conflict(record: ConflictRecord) -> None:
        key = (record.field_path, record.fact_key)
        if key not in conflict_keys:
            conflict_keys.add(key)
            enriched = _enrich_conflict_record(record)
            conflicts.append(enriched)
            warn_msg = f"Conflict detected at '{enriched.field_path}': {enriched.summary}"
            if warn_msg not in warnings:
                warnings.append(warn_msg)

    for res in ordered_results:
        res_fmt = _result_format(res)
        method_tag = _extraction_method_for_res(res)

        if isinstance(res, EnrichedTextDocResult):
            enriched_refs = _annotate_evidence(
                res.documentation_references,
                extraction_method=method_tag,
                default_confidence="inferred" if res.source_format == "pdf" else "documented",
                origin_meta=origin_meta,
            )
            _merge_evidence(all_doc_refs, enriched_refs)

        # 1. Base URLs
        for base in res.base_urls:
            norm_url = base.url.rstrip("/")
            annotated_ev = _annotate_evidence(
                base.evidence,
                extraction_method=method_tag,
                default_confidence=base.confidence,
                origin_meta=origin_meta,
            )
            existing_base = base_urls_by_url.get(norm_url)
            if existing_base is None:
                base_urls_by_url[norm_url] = base.model_copy(update={"evidence": annotated_ev})
            else:
                _merge_evidence(existing_base.evidence, annotated_ev)

        # 2. Authentication Schemes
        source_auth_names: set[str] = set()
        source_auth_evs: list[EvidenceRef] = []
        auth_aliases: dict[str, str] = {}
        for auth in res.auth_schemes:
            annotated_ev = _annotate_evidence(
                auth.evidence,
                extraction_method=method_tag,
                default_confidence=auth.confidence,
                origin_meta=origin_meta,
            )
            canonical_name = auth.name
            if isinstance(res, PostmanParseResult) and _uses_bearer_header(auth):
                canonical_bearer = [
                    other.name
                    for other in auth_by_name.values()
                    if _uses_bearer_header(other)
                    and other.evidence
                    and other.evidence[0].format in {"openapi_json", "openapi_yaml"}
                    and (
                        not (other.bearer_format and auth.bearer_format)
                        or other.bearer_format == auth.bearer_format
                    )
                ]
                if len(canonical_bearer) == 1:
                    canonical_name = canonical_bearer[0]
            auth_aliases[auth.name] = canonical_name
            source_auth_names.add(canonical_name)
            source_auth_evs.extend(annotated_ev)

            existing_auth = auth_by_name.get(canonical_name)
            if existing_auth is None:
                auth_by_name[auth.name] = auth.model_copy(update={"evidence": annotated_ev})
            else:
                _merge_evidence(existing_auth.evidence, annotated_ev)
                if (
                    existing_auth.location
                    and auth.location
                    and existing_auth.location != auth.location
                ) or (
                    existing_auth.header_or_param_name
                    and auth.header_or_param_name
                    and existing_auth.header_or_param_name.lower()
                    != auth.header_or_param_name.lower()
                ):
                    _add_conflict(
                        ConflictRecord(
                            field_path=f"auth_schemes.{auth.name}",
                            fact_key=auth.name,
                            summary=(
                                f"Scheme '{auth.name}' has conflicting location/header settings "
                                f"({existing_auth.location}:{existing_auth.header_or_param_name} "
                                f"vs {auth.location}:{auth.header_or_param_name})."
                            ),
                            primary_value=(
                                f"{existing_auth.scheme_type} in {existing_auth.location} "
                                f"({existing_auth.header_or_param_name})"
                            ),
                            competing_values=[
                                f"{auth.scheme_type} in {auth.location} "
                                f"({auth.header_or_param_name})"
                            ],
                            primary_format=(
                                existing_auth.evidence[0].format if existing_auth.evidence else None
                            ),
                            resolution_status="primary_retained_with_alternatives",
                            evidence=[*existing_auth.evidence, *annotated_ev],
                        )
                    )

        if source_auth_names:
            primary_auth_names_by_source.append((res_fmt, source_auth_names, source_auth_evs))

        # 3. Endpoints (merge matching METHOD + path, never duplicate)
        res_rank = _source_precedence(res)
        for ep in res.endpoints:
            canonical_auth = list(
                dict.fromkeys(auth_aliases.get(name, name) for name in ep.auth_scheme_names)
            )
            if canonical_auth != ep.auth_scheme_names:
                ep = ep.model_copy(update={"auth_scheme_names": canonical_auth})
            annotated_ev = _annotate_evidence(
                ep.evidence,
                extraction_method=method_tag,
                default_confidence=ep.confidence,
                origin_meta=origin_meta,
            )
            method_u = ep.method.upper()
            key = (method_u, ep.path)
            existing_ep = endpoints_by_key.get(key)
            if existing_ep is None:
                # Detect legacy singular/plural sibling path from lower-precedence source
                # (e.g. /refund vs /refunds)
                norm_ep_path = ep.path.rstrip("/") or "/"
                legacy_sibling_key = next(
                    (
                        ekey
                        for ekey, erank in endpoint_precedence_by_key.items()
                        if ekey[0] == method_u
                        and erank < res_rank
                        and (
                            ekey[1].rstrip("/") == f"{norm_ep_path}s"
                            or f"{ekey[1].rstrip('/')}s" == norm_ep_path
                        )
                    ),
                    None,
                )
                if legacy_sibling_key is not None:
                    canonical_ep = endpoints_by_key[legacy_sibling_key]
                    _merge_evidence(canonical_ep.evidence, annotated_ev)
                    _add_conflict(
                        ConflictRecord(
                            field_path=f"endpoints[{method_u} {canonical_ep.path}]",
                            fact_key=f"{method_u} {canonical_ep.path}",
                            summary=(
                                f"Legacy {res_fmt} documentation references '{method_u} {ep.path}' "
                                f"instead of canonical '{method_u} {canonical_ep.path}'."
                            ),
                            primary_value=f"{method_u} {canonical_ep.path}",
                            competing_values=[f"{method_u} {ep.path}"],
                            primary_format=(
                                canonical_ep.evidence[0].format if canonical_ep.evidence else None
                            ),
                            resolution_status="primary_retained_with_alternatives",
                            evidence=[*canonical_ep.evidence, *annotated_ev],
                        )
                    )
                    continue

                cloned_ep = ep.model_copy(
                    deep=True,
                    update={"evidence": annotated_ev},
                )
                endpoints_by_key[key] = cloned_ep
                endpoint_precedence_by_key[key] = res_rank
            else:
                # Different OpenAPI sources may use the same route for different providers.
                if isinstance(res, OpenApiParseResult) and endpoint_precedence_by_key[key] == 0:
                    differences = []
                    if existing_ep.server_urls and ep.server_urls and (
                        set(existing_ep.server_urls).isdisjoint(ep.server_urls)
                    ):
                        differences.append("servers")
                    if existing_ep.request_body and ep.request_body and (
                        existing_ep.request_body.schemas_by_content_type
                        != ep.request_body.schemas_by_content_type
                        or existing_ep.request_body.required != ep.request_body.required
                    ):
                        differences.append("request body")
                    for old in existing_ep.responses:
                        for new in ep.responses:
                            if old.status_code == new.status_code and (
                                old.schemas_by_content_type != new.schemas_by_content_type
                            ):
                                differences.append(f"response {old.status_code}")
                    prior_params = {(p.location,p.name):p for p in existing_ep.parameters}
                    for p in ep.parameters:
                        prior = prior_params.get((p.location,p.name))
                        if prior and (prior.required,prior.schema_def)!=(p.required,p.schema_def):
                            differences.append(f"{p.location} {p.name}")
                    if differences:
                        op_name = f"{ep.method.upper()} {ep.path}"
                        _add_conflict(ConflictRecord(
                            field_path=f"endpoints[{op_name}].contract",
                            fact_key=op_name,
                            summary=f"Conflicting {op_name} definitions for "
                                    + ", ".join(differences),
                            primary_value=existing_ep.evidence[0].filename
                                if existing_ep.evidence else "First document",
                            competing_values=[e.filename for e in annotated_ev],
                            primary_format=existing_ep.evidence[0].format
                                if existing_ep.evidence else None,
                            resolution_status="primary_retained_with_alternatives",
                            evidence=[*existing_ep.evidence, *annotated_ev],
                        ))
                _merge_evidence(existing_ep.evidence, annotated_ev)
                if not existing_ep.summary and ep.summary:
                    existing_ep.summary = ep.summary
                if not existing_ep.description and ep.description:
                    existing_ep.description = ep.description
                for tag in ep.tags:
                    if tag not in existing_ep.tags:
                        existing_ep.tags.append(tag)

                existing_params = {(p.name.lower(), p.location): p for p in existing_ep.parameters}
                for param in ep.parameters:
                    pkey = (param.name.lower(), param.location)
                    if (existing_param := existing_params.get(pkey)) is not None:
                        _merge_evidence(existing_param.evidence, param.evidence)
                    elif (
                        isinstance(res, PostmanParseResult)
                        and endpoint_precedence_by_key[key] == 0
                        and pkey == ("content-type", "header")
                        and existing_ep.request_body is not None
                        and ep.request_body is not None
                        and set(ep.request_body.content_types)
                        and set(ep.request_body.content_types).issubset(
                            existing_ep.request_body.content_types
                        )
                    ):
                        # The example repeats the body media type. Its provenance remains on
                        # the merged endpoint, which also supplies request-body evidence.
                        continue
                    else:
                        added_param = param.model_copy(deep=True)
                        existing_ep.parameters.append(added_param)
                        existing_params[pkey] = added_param

                if existing_ep.request_body is None and ep.request_body is not None:
                    existing_ep.request_body = ep.request_body

                existing_resp_codes = {r.status_code for r in existing_ep.responses}
                for resp in ep.responses:
                    if resp.status_code not in existing_resp_codes:
                        existing_ep.responses.append(resp)
                        existing_resp_codes.add(resp.status_code)
                for err_code in ep.error_codes:
                    if err_code not in existing_ep.error_codes:
                        existing_ep.error_codes.append(err_code)

                if (
                    existing_ep.auth_scheme_names
                    and ep.auth_scheme_names
                    and set(existing_ep.auth_scheme_names) != set(ep.auth_scheme_names)
                ):
                    ep_field = f"endpoints[{ep.method.upper()} {ep.path}].auth_scheme_names"
                    _add_conflict(
                        ConflictRecord(
                            field_path=ep_field,
                            fact_key=f"{ep.method.upper()} {ep.path}",
                            summary=(
                                f"Conflicting auth schemes on {ep.method.upper()} {ep.path}: "
                                f"{existing_ep.auth_scheme_names} vs {ep.auth_scheme_names}."
                            ),
                            primary_value=", ".join(existing_ep.auth_scheme_names),
                            competing_values=[", ".join(ep.auth_scheme_names)],
                            primary_format=(
                                existing_ep.evidence[0].format if existing_ep.evidence else None
                            ),
                            resolution_status="primary_retained_with_alternatives",
                            evidence=[*existing_ep.evidence, *annotated_ev],
                        )
                    )

            # Response status and body evidence remain scoped to the endpoint.
            for p in ep.parameters:
                if p.location == "header" and p.required:
                    required_headers_by_name.setdefault(p.name.lower(), p)

        # 4. Extended fields from EnrichedTextDocResult
        if isinstance(res, EnrichedTextDocResult):
            for hdr in res.required_headers:
                required_headers_by_name.setdefault(hdr.name.lower(), hdr)

            for rl in res.rate_limits:
                annotated_ev = _annotate_evidence(
                    rl.evidence,
                    extraction_method=method_tag,
                    default_confidence=rl.confidence,
                    origin_meta=origin_meta,
                )
                rl_key = (rl.scope, rl.requests, rl.window)
                existing_rl = rate_limits_by_key.get(rl_key)
                if existing_rl is None:
                    # Check if an existing limit for the same scope declares a different quota
                    for prev_key, prev_rl in rate_limits_by_key.items():
                        if (
                            prev_key[0] == rl.scope
                            and prev_rl.requests is not None
                            and rl.requests is not None
                            and (prev_rl.requests, prev_rl.window) != (rl.requests, rl.window)
                        ):
                            _add_conflict(
                                ConflictRecord(
                                    field_path="rate_limits",
                                    fact_key=rl.scope,
                                    summary=(
                                        f"Conflicting rate limits for scope '{rl.scope}': "
                                        f"'{prev_rl.description}' vs '{rl.description}'."
                                    ),
                                    primary_value=prev_rl.description,
                                    competing_values=[rl.description],
                                    primary_format=(
                                        prev_rl.evidence[0].format if prev_rl.evidence else None
                                    ),
                                    resolution_status="primary_retained_with_alternatives",
                                    evidence=[*prev_rl.evidence, *annotated_ev],
                                )
                            )
                    rate_limits_by_key[rl_key] = rl.model_copy(update={"evidence": annotated_ev})
                else:
                    _merge_evidence(existing_rl.evidence, annotated_ev)

            for pg in res.pagination:
                annotated_ev = _annotate_evidence(
                    pg.evidence,
                    extraction_method=method_tag,
                    default_confidence=pg.confidence,
                    origin_meta=origin_meta,
                )
                pg_key = (pg.style, pg.page_param or pg.cursor_param, pg.limit_param)
                existing_pg = pagination_by_key.get(pg_key)
                if existing_pg is None:
                    for prev_pg in pagination_by_key.values():
                        if prev_pg.style != pg.style:
                            _add_conflict(
                                ConflictRecord(
                                    field_path="pagination",
                                    fact_key="pagination_style",
                                    summary=(
                                        f"Conflicting pagination conventions: "
                                        f"'{prev_pg.style}' vs '{pg.style}'."
                                    ),
                                    primary_value=prev_pg.style,
                                    competing_values=[pg.style],
                                    primary_format=(
                                        prev_pg.evidence[0].format if prev_pg.evidence else None
                                    ),
                                    resolution_status="primary_retained_with_alternatives",
                                    evidence=[*prev_pg.evidence, *annotated_ev],
                                )
                            )
                    pagination_by_key[pg_key] = pg.model_copy(update={"evidence": annotated_ev})
                else:
                    _merge_evidence(existing_pg.evidence, annotated_ev)

            for ef in res.error_formats:
                annotated_ev = _annotate_evidence(
                    ef.evidence,
                    extraction_method=method_tag,
                    default_confidence=ef.confidence,
                    origin_meta=origin_meta,
                )
                ef_key = (tuple(ef.status_codes), ef.format_type)
                if ef_key not in error_formats_by_key:
                    error_formats_by_key[ef_key] = ef.model_copy(update={"evidence": annotated_ev})
                else:
                    _merge_evidence(error_formats_by_key[ef_key].evidence, annotated_ev)

        if isinstance(res, (OpenApiParseResult, EnrichedTextDocResult)):
            for c in res.constraints:
                annotated_ev = _annotate_evidence(
                    c.evidence,
                    extraction_method=method_tag,
                    default_confidence=c.confidence,
                    origin_meta=origin_meta,
                )
                c_key = (c.category, c.summary)
                if c_key not in constraints_by_key:
                    constraints_by_key[c_key] = c.model_copy(update={"evidence": annotated_ev})
                else:
                    _merge_evidence(constraints_by_key[c_key].evidence, annotated_ev)

        for warn in res.warnings:
            if warn not in warnings:
                warnings.append(warn)

    # Detect cross-source top-level authentication mismatches (e.g. BearerAuth vs BasicAuth)
    if len(primary_auth_names_by_source) >= 2:
        first_fmt, first_set, first_evs = primary_auth_names_by_source[0]
        competing_labels: list[str] = []
        combined_auth_evs: list[EvidenceRef] = list(first_evs)
        for other_fmt, other_set, other_evs in primary_auth_names_by_source[1:]:
            if not first_set.intersection(other_set):
                label = f"{other_fmt}: {', '.join(sorted(other_set))}"
                if label not in competing_labels:
                    competing_labels.append(label)
                _merge_evidence(combined_auth_evs, other_evs)
        if competing_labels:
            _add_conflict(
                ConflictRecord(
                    field_path="auth_schemes",
                    fact_key="auth_scheme_mismatch",
                    summary=(
                        "Different authentication schemes documented across sources; "
                        "all candidates preserved for verification."
                    ),
                    primary_value=f"{first_fmt}: {', '.join(sorted(first_set))}",
                    competing_values=competing_labels,
                    primary_format=first_fmt,
                    resolution_status="unresolved_conflict",
                    evidence=combined_auth_evs,
                )
            )

    # Detect conflicting concrete non-template base URLs across distinct sources
    concrete_urls = [b for b in base_urls_by_url.values() if not b.url.startswith("{{")]
    concrete_url_sources = {
        ev.source_id for b in concrete_urls for ev in b.evidence if ev.source_id
    }
    if len(concrete_urls) > 1 and len(concrete_url_sources) > 1:
        _add_conflict(
            ConflictRecord(
                field_path="base_urls",
                fact_key="multiple_base_urls",
                summary=(
                    "Multiple base URLs documented across sources; verify active environment."
                ),
                primary_value=concrete_urls[0].url,
                competing_values=[b.url for b in concrete_urls[1:]],
                primary_format=(
                    concrete_urls[0].evidence[0].format if concrete_urls[0].evidence else None
                ),
                resolution_status="primary_retained_with_alternatives",
                evidence=[ev for b in concrete_urls for ev in b.evidence],
            )
        )

    for warn in extra_warnings:
        if warn not in warnings:
            warnings.append(warn)

    unknown_fields: list[str] = []
    if primary.api_version == "unknown":
        unknown_fields.append("api_version")
    if not base_urls_by_url and (
        not endpoints_by_key or not all(e.server_urls for e in endpoints_by_key.values())
    ):
        unknown_fields.append("base_urls")
    if not auth_by_name:
        unknown_fields.append("auth_schemes")
    if not endpoints_by_key:
        unknown_fields.append("endpoints")
    if not rate_limits_by_key:
        unknown_fields.append("rate_limits")
    if not pagination_by_key:
        unknown_fields.append("pagination")
    if not error_formats_by_key:
        unknown_fields.append("error_formats")

    return ServiceSpec(
        schema_version="1.0",
        title=primary.title,
        api_version=primary.api_version,
        description=primary.description,
        doc_bundle_hash=doc_bundle_hash,
        precedence_rule=SOURCE_PRECEDENCE_RULE,
        base_urls=list(base_urls_by_url.values()),
        auth_schemes=list(auth_by_name.values()),
        endpoints=list(endpoints_by_key.values()),
        required_headers=list(required_headers_by_name.values()),
        rate_limits=list(rate_limits_by_key.values()),
        pagination=list(pagination_by_key.values()),
        error_formats=list(error_formats_by_key.values()),
        constraints=list(constraints_by_key.values()),
        conflicts=conflicts,
        unknown_fields=unknown_fields,
        source_summary=list(source_summary),
        documentation_references=all_doc_refs,
        extraction_warnings=warnings,
    )
