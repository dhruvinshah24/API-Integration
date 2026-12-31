"""Deterministic capability indexing and strict provenance validation for GapMatrix."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.core.errors import ValidationDomainError
from app.schemas.capability_map import CapabilityMap
from app.schemas.planning import GapMatrix

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")


@dataclass(frozen=True, slots=True)
class IndexedCapabilities:
    """Deterministic registry of capability IDs and safe paths inside one CapabilityMap."""

    section_by_id: dict[str, str]
    route_ids: list[str]
    controller_ids: list[str]
    service_ids: list[str]
    persistence_ids: list[str]
    http_client_ids: list[str]
    auth_ids: list[str]
    validation_ids: list[str]
    response_ids: list[str]
    config_ids: list[str]
    known_file_paths: set[str]


def is_safe_relative_repo_path(path: str) -> bool:
    """Verify repository file path is a normalized, relative POSIX path without traversal."""
    if not path or "\x00" in path or "\\" in path or path.startswith("/"):
        return False
    if _WINDOWS_DRIVE_RE.match(path):
        return False
    norm = posixpath.normpath(path)
    if norm in {"", "."} or norm == ".." or norm.startswith("../"):
        return False
    return ".." not in norm.split("/")


def build_capability_index(capability_map: CapabilityMap) -> IndexedCapabilities:
    """Assign stable canonical capability IDs for every entry in CapabilityMap."""
    section_by_id: dict[str, str] = {}
    known_paths: set[str] = set()

    def _reg_evidence_paths(refs: Sequence[object]) -> None:
        for ref in refs:
            fp = getattr(ref, "file_path", None)
            if isinstance(fp, str) and fp:
                known_paths.add(fp)

    route_ids: list[str] = []
    for idx, r in enumerate(capability_map.routes):
        cid = f"CAP-ROUTE-{idx}-{r.method.upper()}-{r.path}"
        route_ids.append(cid)
        section_by_id[cid] = "routes"
        _reg_evidence_paths(list(r.evidence))

    controller_ids: list[str] = []
    for idx, c in enumerate(capability_map.controllers):
        cid = f"CAP-CTRL-{idx}-{c.class_fqn}"
        controller_ids.append(cid)
        section_by_id[cid] = "controllers"
        known_paths.add(c.file_path)
        _reg_evidence_paths(list(c.evidence))

    service_ids: list[str] = []
    for idx, s in enumerate(capability_map.services):
        cid = f"CAP-SVC-{idx}-{s.class_fqn}"
        service_ids.append(cid)
        section_by_id[cid] = "services"
        known_paths.add(s.file_path)
        _reg_evidence_paths(list(s.evidence))

    persistence_ids: list[str] = []
    for idx, p in enumerate(capability_map.persistence_models):
        cid = f"CAP-DB-{idx}-{p.entity_name}"
        persistence_ids.append(cid)
        section_by_id[cid] = "persistence_models"
        _reg_evidence_paths(list(p.evidence))

    http_client_ids: list[str] = []
    for idx, h in enumerate(capability_map.external_http_clients):
        cid = f"CAP-HTTP-{idx}-{h.client_library}-{(h.http_method or 'ANY').upper()}"
        http_client_ids.append(cid)
        section_by_id[cid] = "external_http_clients"
        _reg_evidence_paths(h.evidence + h.payload_evidence + h.json_response_evidence)

    auth_ids: list[str] = []
    for idx, a in enumerate(capability_map.auth_and_middleware):
        cid = f"CAP-AUTH-{idx}-{a.kind}-{a.name}"
        auth_ids.append(cid)
        section_by_id[cid] = "auth_and_middleware"
        _reg_evidence_paths(list(a.evidence))

    validation_ids: list[str] = []
    for idx, v in enumerate(capability_map.validation_rules):
        cid = f"CAP-VAL-{idx}-{v.target_symbol or 'inline'}"
        validation_ids.append(cid)
        section_by_id[cid] = "validation_rules"
        _reg_evidence_paths(list(v.evidence))

    response_ids: list[str] = []
    for idx, resp in enumerate(capability_map.responses_and_errors):
        cid = f"CAP-RESP-{idx}-{resp.handler_symbol or 'response'}"
        response_ids.append(cid)
        section_by_id[cid] = "responses_and_errors"
        _reg_evidence_paths(list(resp.evidence))

    config_ids: list[str] = []
    for idx, cfg in enumerate(capability_map.config_references):
        cid = f"CAP-CFG-{idx}-{cfg.access_pattern}-{cfg.config_key}"
        config_ids.append(cid)
        section_by_id[cid] = "config_references"
        known_paths.add(cfg.source_file)
        _reg_evidence_paths(list(cfg.evidence))

    return IndexedCapabilities(
        section_by_id=section_by_id,
        route_ids=route_ids,
        controller_ids=controller_ids,
        service_ids=service_ids,
        persistence_ids=persistence_ids,
        http_client_ids=http_client_ids,
        auth_ids=auth_ids,
        validation_ids=validation_ids,
        response_ids=response_ids,
        config_ids=config_ids,
        known_file_paths=known_paths,
    )


def validate_gap_matrix_provenance(
    *,
    matrix: GapMatrix,
    expected_service_spec_id: str,
    expected_doc_bundle_hash: str,
    expected_capability_map_id: str,
    expected_snapshot_hash: str,
    expected_repo_source_id: str,
    valid_doc_source_ids: set[str],
    capability_map: CapabilityMap,
    allowed_repo_files: set[str] | None = None,
) -> None:
    """Strictly verify all documentation, repository, capability, and summary references."""
    if matrix.service_spec_id != expected_service_spec_id:
        raise ValidationDomainError("GapMatrix service_spec_id does not match authoritative spec.")
    if matrix.doc_bundle_hash != expected_doc_bundle_hash:
        raise ValidationDomainError("GapMatrix doc_bundle_hash does not match authoritative spec.")
    if matrix.capability_map_id != expected_capability_map_id:
        raise ValidationDomainError("GapMatrix capability_map_id does not match CapabilityMap.")
    if matrix.snapshot_hash != expected_snapshot_hash:
        raise ValidationDomainError("GapMatrix snapshot_hash does not match CapabilityMap.")

    cap_index = build_capability_index(capability_map)
    outbound = dict(zip(
        cap_index.http_client_ids, capability_map.external_http_clients, strict=True
    ))
    seen_req_ids: set[str] = set()
    counted_statuses = {
        "optional_unselected": 0,
        "already_implemented": 0,
        "partially_implemented": 0,
        "missing": 0,
        "conflicting_implementation": 0,
        "requires_investigation": 0,
        "undetermined": 0,
    }

    for item in matrix.items:
        if not item.requirement_id or item.requirement_id in seen_req_ids:
            raise ValidationDomainError(
                f"Duplicate or empty GapItem requirement_id: {item.requirement_id!r}"
            )
        seen_req_ids.add(item.requirement_id)
        counted_statuses[item.status] += 1

        for doc_ev in item.doc_evidence:
            if doc_ev.source_id not in valid_doc_source_ids:
                raise ValidationDomainError(
                    f"Invalid documentation source_id '{doc_ev.source_id}' "
                    f"on {item.requirement_id}."
                )
            if doc_ev.page_number is not None and doc_ev.page_number < 1:
                raise ValidationDomainError(
                    f"Invalid page_number {doc_ev.page_number} on {item.requirement_id}."
                )
            if doc_ev.line_start is not None:
                if doc_ev.line_start < 1:
                    raise ValidationDomainError(
                        f"Invalid line_start {doc_ev.line_start} on {item.requirement_id}."
                    )
                if doc_ev.line_end is not None and doc_ev.line_end < doc_ev.line_start:
                    raise ValidationDomainError(
                        f"Invalid line range {doc_ev.line_start}-{doc_ev.line_end} "
                        f"on {item.requirement_id}."
                    )

        for cap_ref in item.matched_capabilities:
            expected_sec = cap_index.section_by_id.get(cap_ref.capability_id)
            if expected_sec is None or expected_sec != cap_ref.capability_section:
                raise ValidationDomainError(
                    f"Invalid matched capability_id '{cap_ref.capability_id}' "
                    f"on {item.requirement_id}."
                )

        call_sources = []
        matched_ids = {ref.capability_id for ref in item.matched_capabilities}
        for operation in item.outbound_operations:
            client = outbound.get(operation.capability_id)
            if (
                client is None
                or operation.capability_id not in matched_ids
                or operation.call_site_id != client.call_site_id
                or operation.call_source not in client.evidence
                or operation.invocation_sources != client.invocation_evidence
                or operation.transport != client.client_library
                or operation.receiver != client.receiver_identity
                or operation.http_method != client.http_method
                or operation.php_method != client.php_method
                or operation.target != client.target_url_or_expr
                or operation.headers != client.auth_header_hints
                or set(operation.payload_paths) != (
                    set(client.payload_fields)
                    | set(client.outbound_flow.payload_sources if client.outbound_flow else ())
                )
                or operation.validation_guards != (
                    client.outbound_flow.payload_guards if client.outbound_flow else []
                )
                or (operation.mapping == "verified" and client.callable_reachability is not None)
            ):
                raise ValidationDomainError("Outbound operation references ungrounded evidence.")
            call_sources.extend([operation.call_source, *operation.invocation_sources])
        for code_ev in (*item.code_evidence, *call_sources):
            if code_ev.repo_source_id != expected_repo_source_id:
                raise ValidationDomainError(
                    f"Mismatched repo_source_id '{code_ev.repo_source_id}' "
                    f"on {item.requirement_id}."
                )
            if not is_safe_relative_repo_path(code_ev.file_path):
                raise ValidationDomainError(
                    f"Unsafe repository file_path '{code_ev.file_path}' on {item.requirement_id}."
                )
            if allowed_repo_files is not None and code_ev.file_path not in allowed_repo_files:
                raise ValidationDomainError(
                    f"Unknown repository file_path '{code_ev.file_path}' not in snapshot manifest."
                )
            if code_ev.line_start < 1 or code_ev.line_end < code_ev.line_start:
                raise ValidationDomainError(
                    f"Invalid code line range {code_ev.line_start}-{code_ev.line_end} "
                    f"on {item.requirement_id}."
                )

        for ev_ref in item.evidence_refs:
            if ev_ref.source_kind == "documentation":
                if ev_ref.source_id not in valid_doc_source_ids:
                    raise ValidationDomainError(
                        f"Invalid GapEvidenceRef doc source '{ev_ref.source_id}'."
                    )
            else:
                if ev_ref.source_id != expected_repo_source_id:
                    raise ValidationDomainError(
                        f"Invalid GapEvidenceRef repo source '{ev_ref.source_id}'."
                    )
                if ev_ref.symbol_or_path and not is_safe_relative_repo_path(ev_ref.symbol_or_path):
                    raise ValidationDomainError(
                        f"Unsafe GapEvidenceRef path '{ev_ref.symbol_or_path}'."
                    )

    if matrix.summary.total_requirements != len(matrix.items):
        raise ValidationDomainError("GapMatrix summary.total_requirements mismatch.")
    for status_name, expected_cnt in counted_statuses.items():
        if getattr(matrix.summary, status_name) != expected_cnt:
            raise ValidationDomainError(
                f"GapMatrix summary count mismatch for status '{status_name}'."
            )
