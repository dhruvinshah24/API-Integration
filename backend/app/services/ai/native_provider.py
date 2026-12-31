"""Native structured outputs over the shared bounded and pinned HTTPS transport."""

import json
import re
import time
from typing import Any

import httpx
from pydantic import SecretStr

from app.services.ai.base import (
    AIConfigurationError,
    AIInvalidResponseError,
    AIRequest,
    AIResponse,
    AIUsage,
)
from app.services.ai.httpx_provider import HTTPXStructuredJsonProvider, _parse_optional_int

Object = dict[str, Any]


def _schema(schema: Object, *, claude: bool) -> Object:
    """Project reachable nodes of the internal acyclic schema. Validate original locally."""

    def visit(node: Object) -> Object:
        if "$ref" in node:
            return visit(schema["$defs"][node["$ref"].split("/")[-1]])
        out = {k: node[k] for k in ("type", "required", "enum", "description") if k in node}
        if "const" in node and isinstance(node["const"], str):
            out["enum"] = [node["const"]]
        if "properties" in node:
            props = {k: visit(v) for k, v in node["properties"].items()}
            out.update(properties=props, additionalProperties=False)
            if claude:
                # Limit optional grammar branches. Empty lists represent absent sections.
                out["required"] = [
                    k
                    for k, v in props.items()
                    if k in node.get("required", []) or v.get("type") == "array"
                ]
        if "items" in node:
            out["items"] = visit(node["items"])
        if "anyOf" in node:
            out["anyOf"] = [visit(v) for v in node["anyOf"]]
        # Gemini can reject a repeated nullable object even in the critic schema
        # (100 findings). Keep numeric bounds in the authoritative local models.
        return out

    return visit(schema)


class _NativeProvider(HTTPXStructuredJsonProvider):
    host: str
    path: str

    def __init__(
        self,
        *,
        model: str,
        api_key: SecretStr,
        allowed_hosts: list[str] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", model):
            raise AIConfigurationError("Invalid native model.")
        self.model = model
        super().__init__(
            endpoint_url=f"https://{self.host}{self.path.format(model=model)}",
            api_key=api_key.get_secret_value(),
            allowed_hosts=allowed_hosts or [self.host],
            transport=transport,
        )

    def _wire(self, request: AIRequest) -> tuple[Object, dict[str, str]]:
        raise NotImplementedError

    def _result(self, body: Object) -> tuple[str, str, AIUsage]:
        raise NotImplementedError

    def generate_structured_json(self, request: AIRequest) -> AIResponse:
        if request.model != self.model:
            raise AIConfigurationError("Native model mismatch.")
        started = time.perf_counter()
        payload, headers = self._wire(request)
        if self._api_key in json.dumps(payload, ensure_ascii=False):
            raise AIConfigurationError("Credential detected in outbound content.")
        body, size = self._post(request, payload, headers)
        # An endpoint alias and the exact serving version are distinct provenance.
        # A missing version must not be filled with the requested model.
        field = "modelVersion" if self.provider_name == "gemini" else "model"
        reported = body.get(field)
        if reported is not None:
            if not isinstance(reported, str) or self._api_key in reported:
                raise AIInvalidResponseError("Invalid provider model identifier.")
            reported = reported.removeprefix("models/")
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,160}", reported):
                raise AIInvalidResponseError("Invalid provider model identifier.")
            alias = request.model.removesuffix("-latest")
            if not alias or not re.fullmatch(re.escape(alias) + r"(?:-[0-9]+)*", reported):
                raise AIInvalidResponseError("Provider returned a different model.")
        try:
            content, reason, usage = self._result(body)
        except (KeyError, IndexError, TypeError, AttributeError, ValueError):
            raise AIInvalidResponseError("Invalid native response envelope.") from None
        if not isinstance(content, str) or (
            not content.strip() and reason not in ("MAX_TOKENS", "max_tokens")
        ):
            raise AIInvalidResponseError("Missing native structured text.")
        if self._api_key in content:
            raise AIInvalidResponseError("Credential detected in provider response.")
        try:
            decoded = json.loads(content)
        except (ValueError, RecursionError):
            decoded = None
        if self._api_key in json.dumps(decoded, ensure_ascii=False):
            raise AIInvalidResponseError("Credential detected in decoded content.")
        return AIResponse(
            provider=self.provider_name,
            model=request.model,
            raw_text=content,
            parsed_json=decoded if isinstance(decoded, dict) else None,
            finish_reason=reason,
            latency_ms=int((time.perf_counter() - started) * 1000),
            usage=usage,
            metadata={
                "reported_model": reported,
                "response_bytes": size,
                "output_truncated": reason in ("MAX_TOKENS", "max_tokens"),
            },
        )


class GeminiProvider(_NativeProvider):
    provider_name = "gemini"
    host = "generativelanguage.googleapis.com"
    path = "/v1beta/models/{model}:generateContent"

    def _wire(self, request: AIRequest) -> tuple[Object, dict[str, str]]:
        return {
            "systemInstruction": {"parts": [{"text": request.system_instructions}]},
            "contents": [{"role": "user", "parts": [{"text": request.user_content}]}],
            "generationConfig": {
                "maxOutputTokens": request.max_output_tokens,
                "responseMimeType": "application/json",
                "responseJsonSchema": _schema(request.output_schema, claude=False),
            },
        }, {"x-goog-api-key": self._api_key}

    def _result(self, body: Object) -> tuple[str, str, AIUsage]:
        [candidate] = body["candidates"]
        reason = candidate["finishReason"]
        if reason not in ("STOP", "MAX_TOKENS"):
            raise AIInvalidResponseError("Gemini generation blocked or incomplete.")
        parts = candidate.get("content", {}).get("parts", [])
        if not isinstance(parts, list) or any(
            not isinstance(p.get("text"), str) or p.get("thought") for p in parts
        ):
            raise AIInvalidResponseError("Unexpected Gemini content.")
        data = body.get("usageMetadata") or {}
        return (
            "".join(p["text"] for p in parts),
            reason,
            AIUsage(
                _parse_optional_int(data.get("promptTokenCount")),
                _parse_optional_int(data.get("candidatesTokenCount")),
                _parse_optional_int(data.get("totalTokenCount")),
            ),
        )


class AnthropicProvider(_NativeProvider):
    provider_name = "anthropic"
    host = "api.anthropic.com"
    path = "/v1/messages"

    def _wire(self, request: AIRequest) -> tuple[Object, dict[str, str]]:
        return {
            "model": request.model,
            "system": request.system_instructions,
            "messages": [{"role": "user", "content": request.user_content}],
            "max_tokens": request.max_output_tokens,
            "output_config": {
                "format": {
                    "type": "json_schema",
                    "schema": _schema(request.output_schema, claude=True),
                }
            },
        }, {"x-api-key": self._api_key, "anthropic-version": "2023-06-01"}

    def _result(self, body: Object) -> tuple[str, str, AIUsage]:
        reason = body["stop_reason"]
        if reason not in ("end_turn", "max_tokens"):
            raise AIInvalidResponseError("Claude refused or did not complete generation.")
        data = body.get("usage") or {}
        usage = AIUsage(
            _parse_optional_int(data.get("input_tokens")),
            _parse_optional_int(data.get("output_tokens")),
        )
        if reason == "max_tokens" and not body.get("content"):
            return "", reason, usage
        [block] = body["content"]
        if block["type"] != "text":
            raise AIInvalidResponseError("Unexpected Claude content.")
        return block["text"], reason, usage
