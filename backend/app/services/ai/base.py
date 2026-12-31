"""Provider-agnostic AI abstraction, structured request/response types, and error hierarchy."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from app.worker.registry import PermanentJobError, TransientJobError


class AIProviderError(Exception):
    """Base error raised by AI provider, context builder, or validation layers."""

    error_category: str = "ai_error"
    retryable: bool = False

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

    def to_job_error(self) -> Exception:
        """Convert into ExecutionWorker transient or permanent error cleanly."""
        if self.retryable:
            return TransientJobError(self.message)
        return PermanentJobError(self.message)


class AITransientError(AIProviderError):
    """Retryable AI failure eligible for bounded worker retry."""

    error_category = "transient_error"
    retryable = True


class AITimeoutError(AITransientError):
    """Provider request exceeded configured connect/read/write timeout."""

    error_category = "timeout"


class AINetworkError(AITransientError):
    """Transport/DNS/TLS connection failure talking to external provider."""

    error_category = "network_error"


class AIRateLimitError(AITransientError):
    """External AI provider returned HTTP 429 rate-limit response."""

    error_category = "rate_limit"


class AIUnavailableError(AITransientError):
    """External AI provider returned temporary 5xx/service-unavailable error."""

    error_category = "provider_unavailable"


class AIPermanentError(AIProviderError):
    """Non-retryable configuration, auth, prompt-budget, or validation failure."""

    error_category = "permanent_error"
    retryable = False


class AIConfigurationError(AIPermanentError):
    """Invalid provider settings, disabled provider, or unsafe endpoint."""

    error_category = "configuration_error"


class AIAuthenticationError(AIPermanentError):
    """External provider rejected API credentials (HTTP 401/403)."""

    error_category = "authentication_error"


class AIInvalidResponseError(AIPermanentError):
    """Provider returned malformed JSON, wrong media type, or bad HTTP 4xx payload."""

    error_category = "invalid_response"


class AIResponseTooLargeError(AIPermanentError):
    """Provider response exceeded configured byte bound."""

    error_category = "response_too_large"


class AISchemaValidationError(AIPermanentError):
    """Parsed JSON failed strict Pydantic schema validation."""

    error_category = "schema_validation_error"


class AIProvenanceError(AIPermanentError):
    """Validated JSON referenced fabricated IDs, files, or altered deterministic gaps."""

    error_category = "provenance_validation_error"


class AIContextOverflowError(AIPermanentError):
    """Context exceeds hard budget even after deterministic truncation."""

    error_category = "context_overflow"


@dataclass(frozen=True, slots=True)
class AIRequest:
    """Provider-independent structured JSON generation request."""

    model: str
    system_instructions: str
    user_content: str
    output_schema: dict[str, Any]
    timeout_seconds: float
    connect_timeout_seconds: float = 5.0
    max_output_tokens: int = 4096
    max_response_bytes: int = 524_288
    metadata: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AIUsage:
    """Optional token usage reported verbatim by the AI provider (never fabricated)."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class AIResponse:
    """Normalized response metadata returned by an AIProvider implementation."""

    raw_text: str
    parsed_json: dict[str, Any] | None
    provider: str
    model: str
    latency_ms: int
    usage: AIUsage = field(default_factory=AIUsage)
    response_id: str | None = None
    finish_reason: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class AIProvider(Protocol):
    """Protocol implemented by all AI planning providers (mock and opt-in HTTPS)."""

    provider_name: str

    def generate_structured_json(self, request: AIRequest) -> AIResponse:
        """Generate structured JSON text matching `request.output_schema` cleanly."""
        ...
