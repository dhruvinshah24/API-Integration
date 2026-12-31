"""Strict AI structured output validation and provenance integrity checking (Phase 4.2/4.3)."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Set

from pydantic import ValidationError

from app.schemas.ai import IntegrationPlanDraft
from app.schemas.planning import GapStatus
from app.services.ai.base import (
    AIInvalidResponseError,
    AIProvenanceError,
    AIResponse,
    AIResponseTooLargeError,
    AISchemaValidationError,
)
from app.services.ai.context_builder import BuiltPlanningContext
from app.services.planning.provenance_validator import is_safe_relative_repo_path

_RAW_SECRET_VALUE_RE = re.compile(
    r"(-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"\b(?:sk_live|sk_test|rk_live|rk_test|ghp|gho|xox[baprs]|AIza)[A-Za-z0-9_\-]{8,}|"
    r"\bAKIA[0-9A-Z]{16}\b|"
    r"\bBearer\s+[A-Za-z0-9_\-\.]{16,}|"
    r"\b(?:api_key|secret_key|password|access_token)\s*[:=]\s*['\"]?[A-Za-z0-9_\-]{12,})",
    re.IGNORECASE,
)

_MAX_JSON_DEPTH = 10
_MAX_STEPS = 100
_MAX_FILE_CHANGES = 100
_MAX_ARCH_CHANGES = 50


def _validate_json_depth(node: object, *, max_depth: int, depth: int = 1) -> None:
    """Reject pathologically nested AI JSON payloads cleanly."""
    if depth > max_depth:
        raise AISchemaValidationError(
            f"AI structured response exceeded maximum JSON nesting depth ({max_depth})."
        )
    if isinstance(node, dict):
        for val in node.values():
            _validate_json_depth(val, max_depth=max_depth, depth=depth + 1)
    elif isinstance(node, list):
        for item in node:
            _validate_json_depth(item, max_depth=max_depth, depth=depth + 1)


def _validate_step_dag(draft: IntegrationPlanDraft) -> None:
    """Ensure plan step IDs and orders are unique and dependencies form a valid DAG."""
    if len(draft.api_integration_steps) > _MAX_STEPS:
        raise AISchemaValidationError(
            f"AI plan exceeded maximum allowed step count ({_MAX_STEPS})."
        )
    if len(draft.proposed_file_changes) > _MAX_FILE_CHANGES:
        raise AISchemaValidationError(
            f"AI plan exceeded maximum proposed file change count ({_MAX_FILE_CHANGES})."
        )
    if len(draft.architecture_changes) > _MAX_ARCH_CHANGES:
        raise AISchemaValidationError(
            f"AI plan exceeded maximum architecture change count ({_MAX_ARCH_CHANGES})."
        )

    seen_ids: set[str] = set()
    seen_orders: set[int] = set()
    deps_by_id: dict[str, list[str]] = {}

    for step in draft.api_integration_steps:
        clean_id = step.step_id.strip()
        if not clean_id:
            raise AIProvenanceError("AI plan step contained an empty step_id.")
        if clean_id in seen_ids:
            raise AIProvenanceError(f"AI plan contained duplicate step_id {clean_id!r}.")
        seen_ids.add(clean_id)

        if step.step_order in seen_orders:
            raise AIProvenanceError(f"AI plan contained duplicate step_order {step.step_order}.")
        seen_orders.add(step.step_order)
        deps_by_id[clean_id] = [d.strip() for d in step.depends_on]

    for sid, deps in deps_by_id.items():
        for dep in deps:
            if dep == sid:
                raise AIProvenanceError(f"AI plan step {sid!r} cannot depend on itself.")
            if dep not in seen_ids:
                raise AIProvenanceError(
                    f"AI plan step {sid!r} referenced unknown dependency {dep!r}."
                )

    # 3-color DFS cycle check (0 = unvisited, 1 = visiting, 2 = visited)
    state: dict[str, int] = {sid: 0 for sid in deps_by_id}

    def _visit(node: str) -> None:
        state[node] = 1
        for dep in deps_by_id[node]:
            dep_state = state[dep]
            if dep_state == 1:
                raise AIProvenanceError(
                    f"AI plan dependencies contain a cycle involving step {node!r} -> {dep!r}."
                )
            if dep_state == 0:
                _visit(dep)
        state[node] = 2

    for sid in deps_by_id:
        if state[sid] == 0:
            _visit(sid)


def validate_plan_draft_structure_and_provenance(
    *,
    draft: IntegrationPlanDraft,
    valid_requirement_ids: Set[str],
    expected_gap_statuses: Mapping[str, GapStatus],
    valid_doc_source_ids: Set[str],
    valid_repo_files: Set[str],
) -> IntegrationPlanDraft:
    """Verify DAG integrity, GapStatus preservation, provenance IDs, file paths, and secrets."""
    seen_summary_reqs: set[str] = set()
    for aligned in draft.identified_gaps_summary:
        if aligned.requirement_id in seen_summary_reqs:
            raise AIProvenanceError(
                f"AI duplicated requirement_id {aligned.requirement_id!r} in gap summary."
            )
        seen_summary_reqs.add(aligned.requirement_id)
        if aligned.requirement_id not in valid_requirement_ids:
            raise AIProvenanceError(
                f"AI fabricated unknown requirement_id {aligned.requirement_id!r} in gap summary."
            )
        expected_status = expected_gap_statuses.get(aligned.requirement_id)
        if expected_status is not None and aligned.deterministic_status != expected_status:
            raise AIProvenanceError(
                f"AI attempted to override authoritative GapStatus for {aligned.requirement_id!r} "
                f"({aligned.deterministic_status!r} != {expected_status!r})."
            )

    _validate_step_dag(draft)

    def _check_req_ids(req_ids: list[str], section: str) -> None:
        for rid in req_ids:
            if rid not in valid_requirement_ids:
                raise AIProvenanceError(
                    f"AI fabricated unknown requirement_id {rid!r} inside {section}."
                )

    def _check_doc_ids(doc_ids: list[str], section: str) -> None:
        for sid in doc_ids:
            if sid not in valid_doc_source_ids:
                raise AIProvenanceError(
                    f"AI fabricated unknown documentation source_id {sid!r} inside {section}."
                )

    for arch in draft.architecture_changes:
        _check_req_ids(arch.requirement_ids, "architecture_changes")
        _check_doc_ids(arch.doc_source_ids, "architecture_changes")
        for fp in arch.code_files:
            if not is_safe_relative_repo_path(fp) or fp not in valid_repo_files:
                raise AIProvenanceError(
                    "AI referenced nonexistent or unsafe repository file "
                    f"{fp!r} in architecture_changes."
                )

    for ref_file in draft.existing_files_to_reference:
        if not is_safe_relative_repo_path(ref_file.file_path) or (
            ref_file.file_path not in valid_repo_files
        ):
            raise AIProvenanceError(
                f"AI referenced nonexistent repository file {ref_file.file_path!r} "
                "in existing_files_to_reference."
            )

    for prop in draft.proposed_file_changes:
        if not is_safe_relative_repo_path(prop.file_path):
            raise AIProvenanceError(
                f"AI proposed unsafe relative repository file path {prop.file_path!r}."
            )
        if prop.action == "modify" and prop.file_path not in valid_repo_files:
            raise AIProvenanceError(
                f"AI proposed modifying nonexistent repository file {prop.file_path!r}."
            )
        _check_req_ids(prop.requirement_ids, "proposed_file_changes")

    proposed_creates = {p.file_path for p in draft.proposed_file_changes if p.action == "create"}
    for step in draft.api_integration_steps:
        _check_req_ids(step.target_requirement_ids, "api_integration_steps")
        _check_doc_ids(step.doc_source_ids, "api_integration_steps")
        for fp in step.affected_files:
            if not is_safe_relative_repo_path(fp):
                raise AIProvenanceError(
                    f"AI included unsafe affected file path {fp!r} in step {step.step_id!r}."
                )
            if fp not in valid_repo_files and fp not in proposed_creates:
                raise AIProvenanceError(
                    f"AI referenced unknown affected file {fp!r} in step {step.step_id!r}."
                )

    for auth_req in draft.auth_and_security_requirements:
        _check_req_ids([auth_req.requirement_id], "auth_and_security_requirements")

    for ep_map in draft.request_response_mappings:
        _check_req_ids([ep_map.requirement_id], "request_response_mappings")

    for err_item in draft.error_handling_and_retries:
        _check_req_ids(err_item.requirement_ids, "error_handling_and_retries")

    for risk_item in draft.risks_and_dependencies:
        _check_req_ids(risk_item.related_requirement_ids, "risks_and_dependencies")

    for q in draft.open_questions:
        if q.related_requirement_id is not None and (
            q.related_requirement_id not in valid_requirement_ids
        ):
            raise AIProvenanceError(
                f"AI referenced unknown requirement_id {q.related_requirement_id!r} "
                "in open_questions."
            )

    for proposal in draft.deferral_proposals:
        _check_req_ids([proposal.requirement_id], "deferral_proposals")

    if _RAW_SECRET_VALUE_RE.search(draft.model_dump_json()):
        raise AIProvenanceError("AI output contained raw credential or private key pattern.")

    return draft


def validate_ai_plan_draft(
    *,
    response: AIResponse,
    context: BuiltPlanningContext,
    max_response_bytes: int,
) -> IntegrationPlanDraft:
    """Validate response bounds, JSON syntax/depth, Pydantic schema, and provenance."""
    if response.metadata.get("output_truncated"):
        raise AIInvalidResponseError("Provider output truncated at token limit.")
    raw_bytes = response.raw_text.encode("utf-8", errors="replace")
    if len(raw_bytes) > max_response_bytes:
        raise AIResponseTooLargeError(
            f"AI structured response exceeded {max_response_bytes} byte limit."
        )

    parsed = response.parsed_json
    if parsed is None:
        try:
            decoded = json.loads(response.raw_text)
        except json.JSONDecodeError as exc:
            raise AIInvalidResponseError("AI response is not valid JSON.") from exc
        if not isinstance(decoded, dict):
            raise AIInvalidResponseError("AI response root JSON value must be an object.")
        parsed = decoded

    _validate_json_depth(parsed, max_depth=_MAX_JSON_DEPTH)

    try:
        draft = IntegrationPlanDraft.model_validate(
            parsed, context={"allow_investigation_only": context.operation_aware}
        )
    except ValidationError as exc:
        locs = ", ".join(".".join(str(p) for p in err.get("loc", ())) for err in exc.errors()[:5])
        raise AISchemaValidationError(
            "AI response violated IntegrationPlanDraft schema "
            f"({exc.error_count()} error(s) at: {locs})."
        ) from exc

    if draft.plan_review is not None or draft.ai_review is not None:
        raise AIProvenanceError("The provider cannot supply server-owned plan review records.")

    return validate_plan_draft_structure_and_provenance(
        draft=draft,
        valid_requirement_ids=context.valid_requirement_ids,
        expected_gap_statuses=context.expected_gap_statuses,
        valid_doc_source_ids=context.valid_doc_source_ids,
        valid_repo_files=context.valid_repo_files,
    )
