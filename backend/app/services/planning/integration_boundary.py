"""Versioned evidence boundaries. Never edit the saved specification or code map."""

from __future__ import annotations

import re
from dataclasses import replace

from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import EndpointSpec, ServiceSpec
from app.schemas.planning import GapItem
from app.services.planning.provenance_validator import IndexedCapabilities


def production_map(
    cap: CapabilityMap, index: IndexedCapabilities
) -> tuple[CapabilityMap, IndexedCapabilities]:
    tests = (
        {f.path for f in cap.repository_index.files if f.role == "test"}
        if cap.repository_index
        else set()
    )
    sections = {
        "controllers": "controller_ids",
        "services": "service_ids",
        "routes": "route_ids",
        "external_http_clients": "http_client_ids",
        "auth_and_middleware": "auth_ids",
        "config_references": "config_ids",
        "validation_rules": "validation_ids",
        "responses_and_errors": "response_ids",
        "persistence_models": "persistence_ids",
    }
    records: dict[str, list[object]] = {}
    ids: dict[str, list[str]] = {}
    for section, key in sections.items():
        records[section], ids[key] = [], []
        for obj, cid in zip(getattr(cap, section), getattr(index, key), strict=True):
            # Scoped repairs must never contribute to generic client/absence heuristics.
            if section=="external_http_clients" and getattr(obj,"curl_defect",None):
                continue
            paths = [getattr(obj, "file_path", ""), getattr(obj, "source_file", "")]
            paths.extend(ref.file_path for ref in obj.evidence)
            if any(
                path in tests or re.search(r"(?:^|/)tests?/", path or "", re.I) for path in paths
            ):
                continue
            records[section].append(obj)
            ids[key].append(cid)
    return cap.model_copy(update=records), replace(
        index,
        controller_ids=ids["controller_ids"],
        service_ids=ids["service_ids"],
        route_ids=ids["route_ids"],
        http_client_ids=ids["http_client_ids"],
        auth_ids=ids["auth_ids"],
        config_ids=ids["config_ids"],
        validation_ids=ids["validation_ids"],
        response_ids=ids["response_ids"],
        persistence_ids=ids["persistence_ids"],
    )


def circular_token(ep: EndpointSpec, spec: ServiceSpec) -> str | None:
    """An issuer cannot assume it already has the very token it issues.

    For older snapshots the origin of a Postman scheme is unknown. Keep the
    question open. Explicit request auth can represent a refresh/exchange.
    """
    from app.services.planning.laravel_design import _token_source

    if len(ep.auth_scheme_names) != 1 or not any(
        e.format == "postman_collection" and ".event[" in (e.schema_path or "") for e in ep.evidence
    ):
        return None
    if any(
        e.excerpt == "Postman Bearer source distinct."
        for target in spec.endpoints
        for e in target.evidence
    ):
        return None
    if any(e.excerpt == "Postman Bearer source explicit." for e in ep.evidence):
        return None
    if not any(
        x.auth_scheme_names == ep.auth_scheme_names and (x.method, x.path) != (ep.method, ep.path)
        for x in spec.endpoints
    ):
        return None
    if not any(
        a.name == ep.auth_scheme_names[0] and a.scheme == "bearer" for a in spec.auth_schemes
    ):
        return None
    return _token_source(ep.model_copy(update={"auth_scheme_names": []}), spec)


def qualify_postman_evidence(spec: ServiceSpec, rows: list[GapItem]) -> None:
    for ep in spec.endpoints:
        op = f"{ep.method.upper()} {ep.path}"
        for response in ep.responses:
            if response.confidence != "inferred" or not response.is_error:
                continue
            for error in rows:
                if error.category != "error_handling" or not (
                    error.service_spec_fact.fact_key.startswith(f"{op} {response.status_code} ")
                    and any(e.format == "postman_collection" for e in error.doc_evidence)
                ):
                    continue
                error.requirement_description = error.requirement_description.replace(
                    "the documented ", "the example "
                )
                error.service_spec_fact = error.service_spec_fact.model_copy(
                    update={"confidence": "inferred"}
                )
                error.uncertainty_notes.append(
                    "The saved example illustrates fields without guaranteeing their presence."
                )
                if error.status == "missing":
                    error.recommended_next_action = (
                        f"Test the HTTP {response.status_code} example and malformed replies. "
                        "Handle missing fields safely."
                    )
        token = circular_token(ep, spec)
        if not token:
            continue
        for row in rows:
            if (
                row.service_spec_fact.spec_section != "endpoints.auth"
                or row.service_spec_fact.fact_key != op + " auth"
                or row.matching_rule_id in {"RULE-RESERVED-ORIGIN", "RULE-SOURCE-DISAGREEMENT"}
            ):
                continue
            row.status = "requires_investigation"
            row.confidence = "unknown"
            row.matching_rule_id = "RULE-TOKEN-BOOTSTRAP"
            row.requirement_description = f"Confirm how {op} obtains the initial credential"
            row.explanation = (
                f"Postman associates Bearer with {op}, but the success example binds "
                f"{token} to the Bearer variable used by another operation."
            )
            row.service_spec_fact = row.service_spec_fact.model_copy(
                update={
                    "summary": row.explanation,
                    "confidence": "unknown",
                }
            )
            row.risk_or_impact = (
                "Requiring the issued token for initial login creates a circular dependency."
            )
            row.recommended_next_action = (
                "Confirm initial authentication before implementation. Keep service credentials "
                "server-side and never forward the issued token to its own login request."
            )
            row.uncertainty_notes.append(row.explanation)
