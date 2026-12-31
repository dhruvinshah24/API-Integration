"""Offline native wire, review, and service configuration checks."""

import json
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import redact_string
from app.schemas.job import JobType
from app.services.ai.base import (
    AIAuthenticationError,
    AIConfigurationError,
    AIInvalidResponseError,
    AIRateLimitError,
    AIRequest,
    AIResponseTooLargeError,
    AITimeoutError,
)
from app.services.ai.native_provider import AnthropicProvider, GeminiProvider
from app.services.ai.review_coordinator import ReviewStoppedError, coordinate_plan_review
from app.services.ai.runner import AIServiceRunner, _compute_estimated_cost, build_ai_provider
from app.worker import runner
from app.worker.handlers.generate_plan import GeneratePlanHandler
from evaluation.run import replay
from tests.unit.test_plan_self_review import MemoryLedger, _candidate, case_inputs

KEY = "unit-only-credential-123456"
MODELS = {"gemini": "gemini-test", "anthropic": "claude-test"}
pytestmark = pytest.mark.parametrize("name", list(MODELS))


def wire(name: str, handler: Any) -> GeminiProvider | AnthropicProvider:
    cls = GeminiProvider if name == "gemini" else AnthropicProvider
    return cls(api_key=SecretStr(KEY), model=MODELS[name], transport=httpx.MockTransport(handler))


def envelope(name: str, content: str, short: bool = False) -> dict[str, Any]:
    if name == "gemini":
        return {
            "candidates": [
                {
                    "content": {"parts": [{"text": content}]},
                    "finishReason": "MAX_TOKENS" if short else "STOP",
                }
            ]
        }
    return {
        "content": [{"type": "text", "text": content}],
        "stop_reason": "max_tokens" if short else "end_turn",
    }


def request(name: str) -> AIRequest:
    return AIRequest(
        MODELS[name],
        "system",
        "input",
        {"type": "object", "properties": {}},
        5,
        max_response_bytes=512,
    )


@pytest.fixture(scope="module")
def sample() -> dict[str, Any]:
    return next(c for c in replay("v1", "mock")[0]["cases"] if c["case"] == "northstar_completed")


def test_plan_and_critique(name: str, sample: dict[str, Any]) -> None:
    settings = Settings.model_construct(ai_model=MODELS[name])
    ledger = MemoryLedger()

    def send(req: httpx.Request) -> httpx.Response:
        data = json.loads(req.content)
        assert req.method == "POST" and KEY not in str(req.url) and KEY.encode() not in req.content
        assert "authorization" not in req.headers
        if name == "gemini":
            assert (
                str(req.url)
                == "https://generativelanguage.googleapis.com/v1beta/models/gemini-test:generateContent"
            )
            assert req.headers["x-goog-api-key"] == KEY
            assert data["systemInstruction"]["parts"][0]["text"]
            config = data["generationConfig"]
            assert config["responseMimeType"] == "application/json"
            schema = config["responseJsonSchema"]
            usage = {
                "usageMetadata": {
                    "promptTokenCount": 12,
                    "candidatesTokenCount": 4,
                    "totalTokenCount": 16,
                }
            }
        else:
            assert str(req.url) == "https://api.anthropic.com/v1/messages"
            assert (
                req.headers["x-api-key"] == KEY and req.headers["anthropic-version"] == "2023-06-01"
            )
            assert data["system"] and data["model"] == MODELS[name]
            schema = data["output_config"]["format"]["schema"]
            usage = {"usage": {"input_tokens": 12, "output_tokens": 4}}
        assert "$defs" not in str(schema) and "plan_review" not in schema["properties"]
        if ledger.results:
            assert "findings" in schema["properties"]
            content = '{"findings":[]}'
        else:
            assert "api_integration_steps" in schema["properties"]
            content = _candidate(sample)
        return httpx.Response(200, json=envelope(name, content) | usage)

    result = coordinate_plan_review(
        provider=wire(name, send), settings=settings, ledger=ledger, **case_inputs(sample)
    )
    assert result.draft.ai_review and result.draft.ai_review.status == "passed"
    assert result.draft.plan_review and len(ledger.calls) == 2
    assert KEY not in str(ledger.results)
    for item in ledger.results:
        assert item["actual_usage"] == {
            "input": 12,
            "output": 4,
            "total": 16 if name == "gemini" else None,
        }
        assert item["output_truncated"] is False and item["response_provider"] == name


def test_truncated_valid_json_is_blocked(name: str, sample: dict[str, Any]) -> None:
    ledger = MemoryLedger()
    provider = wire(
        name, lambda _: httpx.Response(200, json=envelope(name, _candidate(sample), True))
    )
    with pytest.raises(ReviewStoppedError, match="truncated"):
        coordinate_plan_review(
            provider=provider,
            settings=Settings.model_construct(ai_model=MODELS[name]),
            ledger=ledger,
            **case_inputs(sample),
        )
    assert ledger.results[0]["output_truncated"] is True
    assert ledger.results[0]["status"] == "failed"


def test_missing_usage_and_credential_echo(name: str) -> None:
    def send(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=envelope(name, "{}"))

    response = wire(name, send).generate_structured_json(request(name))
    assert response.usage.input_tokens is None and response.usage.output_tokens is None
    assert _compute_estimated_cost(Settings.model_construct(), response.usage) is None
    with pytest.raises(AIInvalidResponseError) as error:
        wire(
            name, lambda _: httpx.Response(200, json=envelope(name, json.dumps({"key": KEY})))
        ).generate_structured_json(request(name))
    assert KEY not in str(error.value)
    assert KEY not in redact_string(f"{name.upper()}_API_KEY={KEY}")


def test_empty_truncation_and_cost(name: str) -> None:
    if name == "gemini":
        body: dict[str, Any] = {
            "candidates": [{"finishReason": "MAX_TOKENS"}],
            "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 20},
        }
    else:
        body = {
            "stop_reason": "max_tokens",
            "content": [],
            "usage": {"input_tokens": 100, "output_tokens": 20},
        }
    response = wire(name, lambda _: httpx.Response(200, json=body)).generate_structured_json(
        request(name)
    )
    assert response.metadata["output_truncated"] and response.parsed_json is None
    settings = Settings.model_construct(
        ai_input_cost_per_1m_tokens_usd=1.0, ai_output_cost_per_1m_tokens_usd=5.0
    )
    assert str(_compute_estimated_cost(settings, response.usage)) == "0.000200"


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (302, AIInvalidResponseError),
        (401, AIAuthenticationError),
        (429, AIRateLimitError),
        (200, AIResponseTooLargeError),
        (0, AITimeoutError),
    ],
)
def test_bounded_errors(name: str, status: int, error: type[Exception]) -> None:
    calls = []

    def send(req: httpx.Request) -> httpx.Response:
        calls.append(req.url)
        if not status:
            raise httpx.ReadTimeout(KEY)
        return httpx.Response(
            status, headers={"Location": "https://example.org"}, json={"error": KEY * 80}
        )

    with pytest.raises(error) as caught:
        wire(name, send).generate_structured_json(request(name))
    assert KEY not in str(caught.value) and len(calls) == 1


def test_selection(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.main import create_app

    monkeypatch.setenv("AI_PROVIDER", name)
    monkeypatch.setenv("AI_MODEL", MODELS[name])
    monkeypatch.setenv("AI_ENDPOINT_URL", "")
    monkeypatch.setenv("AI_ALLOWED_ENDPOINT_HOSTS", "")
    monkeypatch.setenv(name.upper() + "_API_KEY", KEY)
    get_settings.cache_clear()
    try:
        create_app()
        api = get_settings()
        assert build_ai_provider(api).provider_name == name
        assert KEY not in repr(api)
        get_settings.cache_clear()
        registry = runner.build_default_registry(
            settings=get_settings(), session_factory=sessionmaker()
        )
        handler = registry.get(JobType.GENERATE_PLAN.value)
        assert isinstance(handler, GeneratePlanHandler)
        worker = AIServiceRunner(db=Mock(spec=Session), settings=handler._settings)
        assert worker._provider.provider_name == name
        with pytest.raises(AIConfigurationError):
            build_ai_provider(
                api.model_copy(update={"ai_allowed_endpoint_hosts": ["wrong.example"]})
            )
        monkeypatch.setenv(name.upper() + "_API_KEY", "")
        monkeypatch.setenv("AI_API_KEY", KEY)
        with pytest.raises(ValidationError) as invalid:
            Settings()
        assert KEY not in str(invalid.value)
    finally:
        get_settings.cache_clear()


def test_refusal_and_malformed_envelopes(name: str) -> None:
    refused = envelope(name, "{}")
    if name == "gemini":
        refused["candidates"][0]["finishReason"] = "SAFETY"
    else:
        refused["stop_reason"] = "refusal"
    for body in (refused, {}, {"error": KEY}):
        with pytest.raises(AIInvalidResponseError) as error:
            wire(
                name, lambda _, value=body: httpx.Response(200, json=value)
            ).generate_structured_json(request(name))
        assert KEY not in str(error.value)


def test_native_rejects_private_resolution(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    def private(*args: Any, **kwargs: Any) -> list[tuple[Any, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", private)
    monkeypatch.setattr(httpx.Client, "stream", lambda *a, **kw: pytest.fail("unexpected HTTP"))
    cls = GeminiProvider if name == "gemini" else AnthropicProvider
    with pytest.raises(AIConfigurationError):
        cls(model=MODELS[name], api_key=SecretStr(KEY)).generate_structured_json(request(name))


def test_native_schema_rejection(name: str, sample: dict[str, Any]) -> None:
    provider = wire(name, lambda _: httpx.Response(200, json=envelope(name, '{"fiction":true}')))
    ledger = MemoryLedger()
    with pytest.raises(ReviewStoppedError):
        coordinate_plan_review(
            provider=provider,
            settings=Settings.model_construct(ai_model=MODELS[name], ai_max_validation_attempts=1),
            ledger=ledger,
            **case_inputs(sample),
        )
    assert ledger.results[0]["status"] == "failed"
