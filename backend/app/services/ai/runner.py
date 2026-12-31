"""Bounded AI planning service runner with observability, repair retry, and audit logging."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.logging import redact_string
from app.db.models.planning import AiPlanRun
from app.schemas.ai import AiPlanRunSummary, IntegrationPlanDraft
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapMatrix
from app.services.ai.base import (
    AIConfigurationError,
    AIInvalidResponseError,
    AIProvenanceError,
    AIProvider,
    AIProviderError,
    AIRequest,
    AIResponse,
    AISchemaValidationError,
    AIUsage,
)
from app.services.ai.context_builder import BuiltPlanningContext, build_secure_planning_context
from app.services.ai.httpx_provider import HTTPXStructuredJsonProvider
from app.services.ai.mock_provider import MockAIProvider
from app.services.ai.native_provider import AnthropicProvider, GeminiProvider
from app.services.ai.prompt_data import untrusted_prompt_block
from app.services.ai.prompts import (
    PROMPT_DATA_POLICY,
    REVIEWED_PLAN_PROMPT_VERSION,
    PromptTemplate,
    PromptTemplateRegistry,
    build_default_prompt_registry,
)
from app.services.ai.review_coordinator import ReviewLedger, coordinate_plan_review
from app.services.ai.validator import validate_ai_plan_draft
from app.services.audit.service import AuditService
from app.services.planning.plan_review import PlanFacts

logger = logging.getLogger(__name__)

_REPAIRABLE_ERRORS = (
    AIInvalidResponseError,
    AISchemaValidationError,
    AIProvenanceError,
)


def build_ai_provider(settings: Settings) -> AIProvider:
    """Construct the configured AIProvider (offline MockAIProvider by default)."""
    if settings.ai_provider == "mock":
        return MockAIProvider()
    if settings.ai_provider in {"gemini", "anthropic"}:
        cls = GeminiProvider if settings.ai_provider == "gemini" else AnthropicProvider
        key = (
            settings.gemini_api_key
            if settings.ai_provider == "gemini"
            else settings.anthropic_api_key
        )
        if not key:
            raise AIConfigurationError("Missing native provider credential.")
        return cls(
            model=settings.ai_model, api_key=key, allowed_hosts=settings.ai_allowed_endpoint_hosts
        )
    if settings.ai_provider == "httpx_openai_compatible":
        if not settings.ai_endpoint_url or not settings.ai_endpoint_url.strip():
            raise AIConfigurationError("ai_endpoint_url is required for HTTPX AI provider.")
        if settings.ai_api_key is None or not settings.ai_api_key.get_secret_value().strip():
            raise AIConfigurationError("ai_api_key is required for HTTPX AI provider.")
        return HTTPXStructuredJsonProvider(
            endpoint_url=settings.ai_endpoint_url,
            api_key=settings.ai_api_key.get_secret_value(),
            allowed_hosts=list(settings.ai_allowed_endpoint_hosts),
        )
    raise AIConfigurationError(f"Unsupported AI provider: {settings.ai_provider!r}")


def _compute_estimated_cost(settings: Settings, usage: AIUsage) -> Decimal | None:
    """Calculate estimated USD cost ONLY when provider tokens and pricing rates both exist."""
    if usage.input_tokens is None or usage.output_tokens is None:
        return None
    if (
        settings.ai_input_cost_per_1m_tokens_usd is None
        or settings.ai_output_cost_per_1m_tokens_usd is None
    ):
        return None
    million = Decimal("1000000")
    input_cost = (
        Decimal(usage.input_tokens) * Decimal(str(settings.ai_input_cost_per_1m_tokens_usd))
    ) / million
    output_cost = (
        Decimal(usage.output_tokens) * Decimal(str(settings.ai_output_cost_per_1m_tokens_usd))
    ) / million
    return (input_cost + output_cost).quantize(Decimal("0.000001"))


def _safe_error_message(exc: AIProviderError) -> str:
    cleaned = redact_string(str(exc)).replace("\x00", "").strip()
    if len(cleaned) > 500:
        return cleaned[:497] + "..."
    return cleaned


_REPAIR_INSTRUCTIONS = (
    "The previous structured output failed validation. Regenerate it under the same rules, "
    "preserving classifications and pinned provenance. Return only valid IntegrationPlanDraft JSON."
)


def _build_repair_user_content(original_user_content: str, error: AIProviderError) -> str:
    diagnostic = untrusted_prompt_block("validation_result", {"category": error.error_category})
    return f"{original_user_content}\n\n{diagnostic}"


@dataclass(frozen=True, slots=True)
class AIServiceRunResult:
    """Result returned by AIServiceRunner on successful validated draft generation."""

    draft: IntegrationPlanDraft
    run_summary: AiPlanRunSummary
    context: BuiltPlanningContext
    prompt_template: PromptTemplate


@dataclass(frozen=True, slots=True)
class PlanReviewExecution:
    facts: PlanFacts
    compile_plan: Callable[[IntegrationPlanDraft], IntegrationPlanDraft]
    ledger: ReviewLedger
    check_abort: Callable[[], None]


class AIServiceRunner:
    """Coordinate prompt registry, context building, bounded repair retry, and run observability."""

    def __init__(
        self,
        *,
        db: Session,
        settings: Settings,
        provider: AIProvider | None = None,
        registry: PromptTemplateRegistry | None = None,
        commit_progress: bool = False,
    ) -> None:
        self._db = db
        self._settings = settings
        self._provider = provider if provider is not None else build_ai_provider(settings)
        self._registry = registry if registry is not None else build_default_prompt_registry()
        self._audit = AuditService(db)
        self._commit_progress = commit_progress

    def run_plan_draft(
        self,
        *,
        workspace_id: uuid.UUID,
        case_id: uuid.UUID,
        gap_matrix_id: uuid.UUID,
        gap_matrix_version: int,
        gap_input_fingerprint: str,
        integration_title: str,
        integration_goal: str,
        spec: ServiceSpec,
        capability_map: CapabilityMap,
        gap_matrix: GapMatrix,
        repo_manifest_files: Iterable[str] = (),
        valid_doc_source_ids: Iterable[str] = (),
        created_by_job_id: uuid.UUID | None = None,
        actor_id: uuid.UUID | None = None,
        prompt_template_id: str = "integration_plan_draft",
        prompt_template_version: str | None = None,
        review: PlanReviewExecution | None = None,
    ) -> AIServiceRunResult:
        """Build secure context, run bounded AI structured call, record AiPlanRun + AuditEvent."""
        template = self._registry.get(
            prompt_template_id,
            version=(
                REVIEWED_PLAN_PROMPT_VERSION
                if review is not None and prompt_template_version is None
                and prompt_template_id == "integration_plan_draft"
                else prompt_template_version
            ),
        )
        effective_max_chars = min(self._settings.ai_max_context_chars, template.max_context_chars)
        model_name = self._settings.ai_model
        max_attempts = max(1, min(self._settings.ai_max_validation_attempts, 2))

        run_row = AiPlanRun(
            workspace_id=workspace_id,
            case_id=case_id,
            gap_matrix_id=gap_matrix_id,
            gap_matrix_version=gap_matrix_version,
            gap_input_fingerprint=gap_input_fingerprint,
            created_by_job_id=created_by_job_id,
            provider=self._provider.provider_name,
            model_name=model_name,
            prompt_template_id=template.template_id,
            prompt_template_version=template.version,
            status="started",
            validation_attempts=0,
            context_truncated=False,
        )
        self._db.add(run_row)
        self._db.flush()
        if self._commit_progress:
            # Release parent FK row locks before potentially slow external AI HTTP I/O.
            self._db.commit()

        started_monotonic = time.monotonic()
        attempts_used = 0
        context: BuiltPlanningContext | None = None

        try:
            from app.services.ai.operation_packets import SectionStore

            context = build_secure_planning_context(
                section_store=SectionStore(self._settings, case_id, gap_input_fingerprint)
                if review else None,
                integration_title=integration_title,
                integration_goal=integration_goal,
                spec=spec,
                capability_map=capability_map,
                gap_matrix=gap_matrix,
                operation_evidence=review.facts.operation_evidence if review else None,
                developer_guidance=review.facts.guidance if review else None,
                planning_facts=review.facts if review else None,
                human_decisions=review.facts.human_decisions if review else None,
                repo_manifest_files=repo_manifest_files,
                valid_doc_source_ids=valid_doc_source_ids,
                max_context_chars=effective_max_chars,
                max_input_tokens=self._settings.ai_max_input_tokens,
                context_version=(
                    "review-v3" if template.version in {REVIEWED_PLAN_PROMPT_VERSION, "v1.1.0"}
                    else "legacy-framed"
                ),
            )
            run_row.context_truncated = context.truncated

            if review is not None:
                result = coordinate_plan_review(
                    provider=self._provider,
                    settings=self._settings,
                    context=context,
                    template=template,
                    facts=review.facts,
                    compile_plan=review.compile_plan,
                    ledger=review.ledger,
                    check_abort=review.check_abort,
                )
                draft = result.draft
                attempts_used = sum(attempt["stage"] != "critique" for attempt in result.attempts)
                usage_items = [attempt.get("actual_usage", {}) for attempt in result.attempts]

                def aggregate(key: str) -> int | None:
                    values = [item.get(key) for item in usage_items]
                    return (
                        sum(value for value in values if isinstance(value, int))
                        if all(isinstance(value, int) for value in values)
                        else None
                    )

                usage = AIUsage(
                    input_tokens=aggregate("input"),
                    output_tokens=aggregate("output"),
                    total_tokens=aggregate("total"),
                )
            else:
                current_user_content = context.user_content
                output_schema = template.output_json_schema()
                draft = None
                last_response: AIResponse | None = None

                for attempt in range(1, max_attempts + 1):
                    attempts_used = attempt
                    req = AIRequest(
                        model=model_name,
                        system_instructions=(
                            f"{template.system_instructions}\n{PROMPT_DATA_POLICY}"
                            + (f"\n{_REPAIR_INSTRUCTIONS}" if attempts_used > 1 else "")
                        ),
                        user_content=current_user_content,
                        output_schema=output_schema,
                        timeout_seconds=self._settings.ai_request_timeout_seconds,
                        connect_timeout_seconds=self._settings.ai_connect_timeout_seconds,
                        max_output_tokens=self._settings.ai_max_output_tokens,
                        max_response_bytes=self._settings.ai_max_response_bytes,
                        metadata={
                            "case_id": str(case_id),
                            "gap_matrix_id": str(gap_matrix_id),
                            "prompt_template_id": template.template_id,
                            "prompt_template_version": template.version,
                            "attempt": str(attempt),
                        },
                    )
                    last_response = self._provider.generate_structured_json(req)
                    try:
                        draft = validate_ai_plan_draft(
                            response=last_response,
                            context=context,
                            max_response_bytes=self._settings.ai_max_response_bytes,
                        )
                        break
                    except _REPAIRABLE_ERRORS as exc:
                        if attempt >= max_attempts:
                            raise
                        current_user_content = _build_repair_user_content(context.user_content, exc)

                if draft is None or last_response is None:
                    raise AIInvalidResponseError("AI runner produced no validated plan draft.")

                usage = last_response.usage
            if draft is None:
                raise AIInvalidResponseError("AI runner produced no validated plan draft.")
            latency_ms = max(0, int((time.monotonic() - started_monotonic) * 1000))
            run_row.status = "succeeded"
            run_row.validation_attempts = attempts_used
            run_row.input_tokens = usage.input_tokens
            run_row.output_tokens = usage.output_tokens
            run_row.total_tokens = usage.total_tokens
            run_row.estimated_cost_usd = _compute_estimated_cost(self._settings, usage)
            run_row.latency_ms = latency_ms
            run_row.completed_at = datetime.now(UTC)

            self._audit.record_event(
                actor_type="worker" if created_by_job_id else "system",
                actor_id=actor_id,
                case_id=case_id,
                event_type="ai.run.succeeded",
                resource_type="ai_plan_run",
                resource_id=run_row.id,
                details={
                    "provider": run_row.provider,
                    "model_name": run_row.model_name,
                    "prompt_template_id": run_row.prompt_template_id,
                    "prompt_template_version": run_row.prompt_template_version,
                    "gap_matrix_version": gap_matrix_version,
                    "validation_attempts": attempts_used,
                    "context_truncated": run_row.context_truncated,
                    "latency_ms": latency_ms,
                    "input_tokens": run_row.input_tokens,
                    "output_tokens": run_row.output_tokens,
                },
            )
            self._db.flush()
            logger.info(
                "ai_plan_run_succeeded",
                extra={
                    "ai_plan_run_id": str(run_row.id),
                    "provider": run_row.provider,
                    "model": run_row.model_name,
                    "latency_ms": latency_ms,
                    "attempts": attempts_used,
                },
            )
            return AIServiceRunResult(
                draft=draft,
                run_summary=AiPlanRunSummary.model_validate(run_row),
                context=context,
                prompt_template=template,
            )

        except AIProviderError as exc:
            latency_ms = max(0, int((time.monotonic() - started_monotonic) * 1000))
            safe_msg = _safe_error_message(exc)
            run_row.status = "failed"
            run_row.validation_attempts = attempts_used
            run_row.latency_ms = latency_ms
            run_row.error_category = exc.error_category
            run_row.error_message_safe = safe_msg
            run_row.completed_at = datetime.now(UTC)

            self._audit.record_event(
                actor_type="worker" if created_by_job_id else "system",
                actor_id=actor_id,
                case_id=case_id,
                event_type="ai.run.failed",
                resource_type="ai_plan_run",
                resource_id=run_row.id,
                details={
                    "provider": run_row.provider,
                    "model_name": run_row.model_name,
                    "prompt_template_id": run_row.prompt_template_id,
                    "prompt_template_version": run_row.prompt_template_version,
                    "gap_matrix_version": gap_matrix_version,
                    "validation_attempts": attempts_used,
                    "context_truncated": run_row.context_truncated,
                    "error_category": exc.error_category,
                    "error_message_safe": safe_msg,
                    "latency_ms": latency_ms,
                },
            )
            self._db.flush()
            logger.warning(
                "ai_plan_run_failed",
                extra={
                    "ai_plan_run_id": str(run_row.id),
                    "error_category": exc.error_category,
                    "error_message": safe_msg,
                },
            )
            raise
