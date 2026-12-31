"""Phase 4.2 AI provider abstraction, prompt infrastructure, and validation services."""

from app.services.ai.base import (
    AIAuthenticationError,
    AIConfigurationError,
    AIContextOverflowError,
    AIInvalidResponseError,
    AINetworkError,
    AIPermanentError,
    AIProvenanceError,
    AIProvider,
    AIProviderError,
    AIRateLimitError,
    AIRequest,
    AIResponse,
    AIResponseTooLargeError,
    AISchemaValidationError,
    AITimeoutError,
    AITransientError,
    AIUnavailableError,
    AIUsage,
)
from app.services.ai.context_builder import BuiltPlanningContext, build_secure_planning_context
from app.services.ai.httpx_provider import HTTPXStructuredJsonProvider
from app.services.ai.mock_provider import MockAIProvider
from app.services.ai.prompts import (
    PromptTemplate,
    PromptTemplateRegistry,
    build_default_prompt_registry,
)
from app.services.ai.runner import AIServiceRunner, AIServiceRunResult, build_ai_provider
from app.services.ai.validator import (
    validate_ai_plan_draft,
    validate_plan_draft_structure_and_provenance,
)

__all__ = [
    "AIAuthenticationError",
    "AIConfigurationError",
    "AIContextOverflowError",
    "AIInvalidResponseError",
    "AINetworkError",
    "AIPermanentError",
    "AIProvenanceError",
    "AIProvider",
    "AIProviderError",
    "AIRateLimitError",
    "AIRequest",
    "AIResponse",
    "AIResponseTooLargeError",
    "AISchemaValidationError",
    "AIServiceRunResult",
    "AIServiceRunner",
    "AITimeoutError",
    "AITransientError",
    "AIUnavailableError",
    "AIUsage",
    "BuiltPlanningContext",
    "HTTPXStructuredJsonProvider",
    "MockAIProvider",
    "PromptTemplate",
    "PromptTemplateRegistry",
    "build_ai_provider",
    "build_default_prompt_registry",
    "build_secure_planning_context",
    "validate_ai_plan_draft",
    "validate_plan_draft_structure_and_provenance",
]
