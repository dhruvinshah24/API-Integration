"""Deterministic offline MockAIProvider for zero-network development, CI, and testing."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Sequence
from typing import Any, Literal

from app.schemas.ai import IntegrationPlanDraft
from app.services.ai.base import (
    AIInvalidResponseError,
    AIProviderError,
    AIRateLimitError,
    AIRequest,
    AIResponse,
    AITimeoutError,
    AIUnavailableError,
    AIUsage,
)
from app.services.ai.review_findings import ReviewPacket, inspect_packet

MockSimulateMode = Literal[
    "normal",
    "timeout",
    "invalid_json",
    "schema_error",
    "provider_error",
    "rate_limit",
]

MockResponseFactory = Callable[[AIRequest, int], str]

_JSON_BLOCK_RE = re.compile(
    r"<untrusted_source_data[^>]*>(.*?)</untrusted_source_data>",
    re.DOTALL,
)


def _extract_deterministic_summary(user_content: str) -> dict[str, Any]:
    """Parse structured gap/source/file anchors from context payload without inventing IDs."""
    anchors: dict[str, Any] = {
        "framework": "generic_php",
        "requirement_ids": [],
        "gap_items": [],
        "doc_source_ids": [],
        "repo_files": [],
        "unknown_fields": [],
    }
    try:
        marker = "PLANNING_BRIEF_JSON:"
        if marker in user_content:
            json_part = user_content.split(marker, 1)[1].strip()
            brace_start = json_part.find("{")
            if brace_start >= 0:
                decoder = json.JSONDecoder()
                parsed, _ = decoder.raw_decode(json_part[brace_start:])
                if isinstance(parsed, dict):
                    anchors["framework"] = str(parsed.get("primary_framework") or "generic_php")
                    for item in parsed.get("gap_items", []):
                        if isinstance(item, dict) and isinstance(item.get("requirement_id"), str):
                            anchors["gap_items"].append(item)
                            anchors["requirement_ids"].append(item["requirement_id"])
                    for sid in parsed.get("valid_doc_source_ids", []):
                        if isinstance(sid, str):
                            anchors["doc_source_ids"].append(sid)
                    for fp in parsed.get("valid_repo_files", []):
                        if isinstance(fp, str):
                            anchors["repo_files"].append(fp)
                    for uf in parsed.get("unknown_spec_fields", []):
                        if isinstance(uf, str):
                            anchors["unknown_fields"].append(uf)
    except (ValueError, TypeError):
        pass
    return anchors


def _build_default_draft_json(request: AIRequest) -> str:
    """Synthesize deterministic grounded IntegrationPlanDraft JSON solely from supplied context."""
    anchors = _extract_deterministic_summary(request.user_content)
    gap_items: list[dict[str, Any]] = anchors["gap_items"]
    req_ids: list[str] = anchors["requirement_ids"]
    doc_ids: list[str] = anchors["doc_source_ids"]
    repo_files: list[str] = anchors["repo_files"]
    framework: str = anchors["framework"]
    unknown_fields: list[str] = anchors["unknown_fields"]

    if not req_ids:
        req_ids = ["REQ-EP-DEFAULT"]

    alignments = [
        {
            "requirement_id": item["requirement_id"],
            "deterministic_status": item.get("status", "missing"),
            "planning_note": (
                f"Deterministic gap classification preserved: {item.get('status', 'missing')}"
            ),
            "epistemic_status": "verified_fact",
        }
        for item in gap_items
    ]

    steps: list[dict[str, Any]] = []
    fallback_items = [
        {
            "requirement_id": req_ids[0],
            "description": "Implement core API integration",
            "category": "endpoint",
        }
    ]
    work = [item for item in gap_items
            if item.get("status") not in {"already_implemented", "optional_unselected"}]
    investigations = [row for row in work if row.get("review_only")]
    work = [row for row in work if not row.get("review_only")]
    grouped_headers: dict[str, list[dict[str, Any]]] = {}
    for item in work:
        if update_id := item.get("combine_with_step_for"):
            grouped_headers.setdefault(update_id, []).append(item)
    for item in work if investigations else work or gap_items[:1] or fallback_items:
        if item.get("combine_with_step_for"):
            continue
        idx = len(steps) + 1
        rid = str(item.get("requirement_id") or req_ids[0])
        desc = str(item.get("description") or f"Implement requirement {rid}")[:300]
        header_items = grouped_headers.get(rid, [])
        members = [item, *header_items]
        targets = sorted({rule for m in members for rule in m.get("check_targets", [])})
        files = sorted({
            f for m in members
            for f in ([m["candidate_file"]] if m.get("candidate_file") else m.get("code_files", []))
        })
        steps.append(
            {
                "step_id": f"STEP-{idx:02d}",
                "step_order": idx,
                "title": str(item.get("next_action") or desc)[:200],
                "description": str(item.get("explanation") or desc),
                "depends_on": [],
                "target_requirement_ids": [rid, *(h["requirement_id"] for h in header_items)],
                "affected_files": files,
                "acceptance_criteria": [
                    ("Exercise the operation with an HTTP fake and assert " + ", ".join(targets))
                    if targets else f"Verify the documented requirement: {desc}",
                    *(h["description"] for h in header_items),
                ],
                "doc_source_ids": sorted(
                    {sid for m in members for sid in m.get("doc_source_ids", doc_ids[:2])}
                ),
                "epistemic_status": "recommendation",
            }
        )

    existing_refs = [
        {
            "file_path": fp,
            "role": f"{framework} repository source",
            "reason": "Observed in repository snapshot manifest.",
        }
        for fp in repo_files[:5]
    ]

    open_questions = []
    if unknown_fields or any(
        item.get("status")
        in {"undetermined", "requires_investigation", "conflicting_implementation"}
        for item in gap_items
    ):
        related = req_ids[0] if gap_items else None
        guided = any("implementation_context" in row for row in gap_items)
        if request.metadata.get("review_stage") == "refinement" or guided:
            related = next(
                (
                    row["requirement_id"]
                    for row in gap_items
                    if row.get("status")
                    in {
                        "undetermined",
                        "requires_investigation",
                        "conflicting_implementation",
                    }
                ),
                related if guided else None,
            )
        open_questions.append(
            {
                "question_id": "Q-01",
                "question": (
                    "Confirm unresolved or missing provider specification contracts "
                    "before implementation."
                ),
                "why_needed": (
                    "Deterministic GapMatrix reported undetermined, investigation, "
                    "or conflicting items."
                ),
                "related_requirement_id": related,
                "blocking": True,
            }
        )

    if investigations:
        open_questions = [
            {
                "question_id": f"Q-{n:02d}",
                "question": (
                    "What evidence confirms the required behavior for " + row["description"] + "?"
                ),
                "why_needed": row.get("next_action") or "No unique implementation scope.",
                "related_requirement_id": row["requirement_id"],
                "blocking": True,
            }
            for n, row in enumerate(investigations, 1)
        ]
    proposed_changes: list[dict[str, Any]] = []
    for row in work:
        if path := row.get("new_target"):
            for step in steps:
                if step["target_requirement_ids"] == [row["requirement_id"]]:
                    step["affected_files"] = [path]
                    proposed_changes.append({
                        "file_path": path, "action": "create",
                        "requirement_ids": [row["requirement_id"]],
                        "component_role": "Offline request target",
                        "summary": "Define the documented verb and path without dispatch.",
                    })
    if request.metadata.get("review_stage") == "refinement":
        marker = '<untrusted_source_data id="verified_findings">\n'
        _, _, encoded = request.user_content.rpartition(marker)
        feedback = json.loads(encoded.partition("\n</untrusted_source_data>")[0])
        if feedback.get("verified_steps"):
            steps = feedback["verified_steps"]
            proposed_changes = feedback["verified_file_changes"]
            open_questions = [
                {
                    "question_id": f"Q-{index:02d}",
                    "question": "What evidence is needed to resolve this requirement?",
                    "why_needed": item["reason"][:600],
                    "related_requirement_id": item["requirement_id"],
                    "blocking": True,
                }
                for index, item in enumerate(feedback["investigations"], start=1)
            ]

    # Match the coordinator's output contract before the independent validation pass.
    # Only the operation-aware schema permits a wholly investigative draft.
    step_schema = request.output_schema.get("properties", {}).get("api_integration_steps", {})
    investigation_only = (
        bool(investigations)
        and not work
        and step_schema.get("type") == "array"
        and step_schema.get("minItems", 0) == 0
    )
    draft = IntegrationPlanDraft.model_validate(
        {
            "executive_summary": (
                f"Deterministic offline plan draft for {framework} codebase covering "
                f"{len(gap_items)} evaluated GapMatrix requirement(s)."
            ),
            "current_capabilities_summary": (
                f"Target framework detected as '{framework}' with {len(repo_files)} "
                "indexed repository file(s)."
            ),
            "identified_gaps_summary": alignments,
            "architecture_changes": [],
            "existing_files_to_reference": existing_refs,
            "proposed_file_changes": proposed_changes,
            "api_integration_steps": steps,
            "auth_and_security_requirements": [],
            "request_response_mappings": [],
            "error_handling_and_retries": [],
            "database_changes": [
                {
                    "change_type": "none_required",
                    "target": "none",
                    "reason": (
                        "Deterministic baseline requires developer review of migration scope."
                    ),
                    "epistemic_status": "recommendation",
                }
            ],
            "testing_strategy": {
                "framework_test_runner": "phpunit",
                "unit_tests": ["Validate client DTO mapping and authentication headers offline."],
                "mock_integration_tests": [
                    "Run HTTP client against mocked HTTP transport responses."
                ],
                "contract_checks": ["Verify request/response schemas against ServiceSpec."],
                "regression_scope": ["Existing PHP route and validation tests."],
            },
            "risks_and_dependencies": [],
            "open_questions": open_questions,
            "complexity_estimate": {
                "level": "medium",
                "estimated_person_days_range": "Not estimated",
                "is_estimate": True,
                "estimate_disclaimer": (
                    "Advisory estimate only; actual effort depends on developer clarifications "
                    "and runtime integration environment."
                ),
            },
        },
        context={"allow_investigation_only": investigation_only},
    )
    return json.dumps(draft.model_dump(mode="json"), sort_keys=True)


class MockAIProvider:
    """Offline deterministic AIProvider emitting structured JSON without network or secrets."""

    provider_name: str = "mock"

    def __init__(
        self,
        *,
        scripted_responses: Sequence[str | MockResponseFactory] | None = None,
        simulate_mode: MockSimulateMode = "normal",
        custom_error: AIProviderError | None = None,
        reported_usage: AIUsage | None = None,
    ) -> None:
        self._scripted = list(scripted_responses) if scripted_responses is not None else []
        self._simulate_mode = simulate_mode
        self._custom_error = custom_error
        # Never fabricate billing tokens; tests may supply explicit usage.
        self._reported_usage = reported_usage or AIUsage()
        self.calls: list[AIRequest] = []

    def generate_structured_json(self, request: AIRequest) -> AIResponse:
        """Execute offline deterministic mock generation or simulate configured failure."""
        started = time.perf_counter()
        call_idx = len(self.calls)
        self.calls.append(request)

        if self._custom_error is not None:
            raise self._custom_error

        mode = self._simulate_mode
        if mode == "timeout":
            raise AITimeoutError("Simulated AI provider request timeout.")
        if mode == "rate_limit":
            raise AIRateLimitError("Simulated AI provider HTTP 429 rate limit.")
        if mode == "provider_error":
            raise AIUnavailableError("Simulated AI provider 503 service unavailable.")

        if mode == "invalid_json":
            raw_text = "{invalid json response"
            parsed_json: dict[str, Any] | None = None
        elif mode == "schema_error":
            raw_text = json.dumps({"unexpected_key": "missing_required_fields"})
            parsed_json = {"unexpected_key": "missing_required_fields"}
        elif call_idx < len(self._scripted):
            entry = self._scripted[call_idx]
            raw_text = entry(request, call_idx) if callable(entry) else entry
            try:
                decoded = json.loads(raw_text)
                parsed_json = decoded if isinstance(decoded, dict) else None
            except ValueError:
                parsed_json = None
        elif request.metadata.get("prompt_template_id") == "integration_plan_critic":
            packet = ReviewPacket.model_validate_json(request.user_content.splitlines()[1])
            parsed_json = {
                "findings": [
                    row.model_dump(mode="json", exclude={"severity", "resolution"})
                    for row in inspect_packet(packet)[:100]
                ],
            }
            raw_text = json.dumps(parsed_json)
        else:
            raw_text = _build_default_draft_json(request)
            parsed_json = json.loads(raw_text)

        if mode == "invalid_json":
            raise AIInvalidResponseError("Simulated malformed non-JSON model output.")

        latency_ms = max(0, int((time.perf_counter() - started) * 1000))
        return AIResponse(
            raw_text=raw_text,
            parsed_json=parsed_json,
            provider=self.provider_name,
            model=request.model,
            latency_ms=latency_ms,
            usage=self._reported_usage,
            response_id=f"mock-resp-{call_idx + 1}",
            finish_reason="stop",
            metadata={"offline": True, "call_index": call_idx},
        )
