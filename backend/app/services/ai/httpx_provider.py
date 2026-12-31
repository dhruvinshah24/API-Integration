"""SSRF-protected, bounded HTTPX OpenAI-compatible structured JSON AI provider.

Supported Wire Protocol Contract (`httpx_openai_compatible` narrow subset):
- Endpoint: Server-configured trusted HTTPS URL ONLY (never user-supplied).
- Request Method & Payload: `POST` `application/json` body containing:
  - `model`: configured model identifier string
  - `messages`: `[{"role": "system", "content": ...}, {"role": "user", "content": ...}]`
  - `temperature`: `0`
  - `max_tokens`: configured bounded output token budget
  - `response_format`: `{"type": "json_schema", "json_schema": {"name": "integration_plan_draft",
    "strict": true, "schema": <Pydantic JSON schema>}}`
- Security Controls:
  - Reuses `validate_https_url_syntax`, `resolve_and_validate_host`, and `PinnedHttpsTransport`
    so DNS resolution checks reject private, loopback, link-local, CGNAT, and metadata IPs.
  - Enforces TLS certificate verification (`verify=True`), `trust_env=False`,
    `follow_redirects=False` (any 3xx redirect fails cleanly instead of leaking credentials),
    `retries=0` (zero hidden retries), server-side `SecretStr` Bearer authentication, and
    bounded streamed response reading.
- Expected Response: `200 OK` with `application/json` content-type containing:
  - `choices[0].message.content`: JSON string (or structured object)
  - Optional `usage`: `{prompt_tokens, completion_tokens, total_tokens}` recorded verbatim.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import time
from typing import Any

import httpx

from app.core.errors import ValidationDomainError
from app.core.logging import redact_string
from app.services.ai.base import (
    AIAuthenticationError,
    AIConfigurationError,
    AIInvalidResponseError,
    AINetworkError,
    AIRateLimitError,
    AIRequest,
    AIResponse,
    AIResponseTooLargeError,
    AITimeoutError,
    AIUnavailableError,
    AIUsage,
)
from app.services.ingestion.url_fetcher import (
    DnsResolver,
    PinnedHttpsTransport,
    assert_public_ip_address,
    resolve_and_validate_host,
    validate_https_url_syntax,
)

logger = logging.getLogger(__name__)
_STREAM_CHUNK_BYTES = 16_384


def _parse_optional_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


class HTTPXStructuredJsonProvider:
    """Opt-in HTTPS structured JSON provider using pinned `httpx` and SSRF pinning."""

    provider_name: str = "httpx_openai_compatible"

    def __init__(
        self,
        *,
        endpoint_url: str,
        api_key: str,
        allowed_hosts: list[str] | None = None,
        dns_resolver: DnsResolver | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not endpoint_url or not endpoint_url.strip():
            raise AIConfigurationError("AI endpoint URL must be configured for HTTPX provider.")
        if not api_key or not api_key.strip():
            raise AIConfigurationError("AI API key must be configured for HTTPX provider.")

        try:
            clean_url, hostname, port = validate_https_url_syntax(endpoint_url)
        except ValidationDomainError as exc:
            raise AIConfigurationError(
                redact_string(f"Invalid AI endpoint configuration: {exc.message}")
            ) from exc

        normalized_allowed = {
            h.strip().lower().rstrip(".") for h in (allowed_hosts or []) if h.strip()
        }
        if normalized_allowed and hostname not in normalized_allowed:
            raise AIConfigurationError(
                f"Configured AI endpoint host {hostname!r} is not in AI_ALLOWED_ENDPOINT_HOSTS."
            )

        if hostname in {
            "localhost",
            "ip6-localhost",
            "ip6-loopback",
            "localhost.localdomain",
            "metadata",
            "metadata.google.internal",
        } or hostname.endswith((".localhost", ".local", ".internal", ".localdomain")):
            raise AIConfigurationError("AI endpoint URL cannot target localhost or internal hosts.")

        stripped_host = hostname.strip("[]")
        try:
            ipaddress.ip_address(stripped_host)
        except ValueError:
            pass
        else:
            try:
                assert_public_ip_address(stripped_host)
            except ValidationDomainError as exc:
                raise AIConfigurationError(
                    redact_string(f"AI endpoint IP blocked by SSRF policy: {exc.message}")
                ) from exc

        self._endpoint_url = clean_url
        self._hostname = hostname
        self._port = port
        self._api_key = api_key.strip()
        self._dns_resolver = dns_resolver
        self._injected_transport = transport

    def _build_client(self, request: AIRequest) -> httpx.Client:
        if self._injected_transport is not None:
            transport = self._injected_transport
        else:
            try:
                pinned_ip = resolve_and_validate_host(
                    self._hostname,
                    self._port,
                    resolver=self._dns_resolver,
                )
            except ValidationDomainError as exc:
                raise AIConfigurationError(
                    redact_string(f"AI endpoint blocked by SSRF policy: {exc.message}")
                ) from exc
            transport = PinnedHttpsTransport(
                {self._hostname: pinned_ip},
                connect_timeout=request.connect_timeout_seconds,
            )

        timeout = httpx.Timeout(
            connect=request.connect_timeout_seconds,
            read=request.timeout_seconds,
            write=request.connect_timeout_seconds,
            pool=request.connect_timeout_seconds,
        )
        return httpx.Client(
            transport=transport,
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            max_redirects=0,
        )

    def generate_structured_json(self, request: AIRequest) -> AIResponse:
        """Send a single bounded OpenAI-compatible JSON-schema request without automatic retries."""
        started = time.perf_counter()
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": [
                {"role": "system", "content": request.system_instructions},
                {"role": "user", "content": request.user_content},
            ],
            "temperature": 0,
            "max_tokens": request.max_output_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "integration_plan_draft",
                    "strict": True,
                    "schema": request.output_schema,
                },
            },
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        envelope, size = self._post(request, payload, headers)
        return self._decode(envelope, size, request, started)

    def _post(
        self, request: AIRequest, payload: dict[str, Any], headers: dict[str, str]
    ) -> tuple[dict[str, Any], int]:
        raw_chunks: list[bytes] = []
        total_bytes = 0
        try:
            with (
                self._build_client(request) as client,
                client.stream(
                    "POST",
                    self._endpoint_url,
                    json=payload,
                    headers=headers,
                ) as response,
            ):
                status_code = response.status_code
                if 300 <= status_code < 400:
                    raise AIInvalidResponseError(
                        f"AI provider attempted disallowed HTTP redirect ({status_code})."
                    )
                if status_code in {401, 403}:
                    raise AIAuthenticationError(
                        f"AI provider rejected server credentials (HTTP {status_code})."
                    )
                if status_code == 429:
                    raise AIRateLimitError("AI provider rate limit exceeded (HTTP 429).")
                if 500 <= status_code <= 599:
                    raise AIUnavailableError(
                        f"AI provider temporarily unavailable (HTTP {status_code})."
                    )
                if status_code < 200 or status_code >= 300:
                    raise AIInvalidResponseError(
                        f"AI provider returned unexpected HTTP status {status_code}."
                    )

                raw_ct = response.headers.get("content-type", "")
                media_type = raw_ct.split(";", 1)[0].strip().lower()
                if media_type != "application/json" and not media_type.endswith("+json"):
                    raise AIInvalidResponseError("AI provider returned unsupported Content-Type.")

                for chunk in response.iter_bytes(chunk_size=_STREAM_CHUNK_BYTES):
                    if not chunk:
                        continue
                    total_bytes += len(chunk)
                    if total_bytes > request.max_response_bytes:
                        raise AIResponseTooLargeError(
                            "AI provider response exceeded configured maximum byte limit "
                            f"({request.max_response_bytes} bytes)."
                        )
                    raw_chunks.append(chunk)

        except (
            AIConfigurationError,
            AIAuthenticationError,
            AIRateLimitError,
            AIUnavailableError,
            AIInvalidResponseError,
            AIResponseTooLargeError,
        ):
            raise
        except httpx.TimeoutException as exc:
            raise AITimeoutError(
                redact_string(f"AI provider request timed out ({type(exc).__name__}).")
            ) from None
        except httpx.HTTPError as exc:
            raise AINetworkError(
                redact_string(f"AI provider transport error ({type(exc).__name__}).")
            ) from None

        raw_body = b"".join(raw_chunks)
        try:
            envelope = json.loads(raw_body.decode("utf-8"))
        except (ValueError, RecursionError):
            raise AIInvalidResponseError("Malformed AI provider UTF-8/JSON body.") from None

        if not isinstance(envelope, dict):
            raise AIInvalidResponseError("AI provider response JSON root must be an object.")

        return envelope, len(raw_body)

    def _decode(
        self, envelope: dict[str, Any], size: int, request: AIRequest, started: float
    ) -> AIResponse:
        choices = envelope.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise AIInvalidResponseError("AI provider response missing valid `choices[0]`.")

        first_choice = choices[0]
        message = first_choice.get("message")
        if not isinstance(message, dict) or "content" not in message:
            raise AIInvalidResponseError(
                "AI provider response missing `choices[0].message.content`."
            )

        raw_content = message["content"]
        parsed_json: dict[str, Any] | None = None
        if isinstance(raw_content, dict):
            parsed_json = raw_content
            raw_text = json.dumps(raw_content)
        elif isinstance(raw_content, str):
            raw_text = raw_content
            try:
                decoded = json.loads(raw_text)
                parsed_json = decoded if isinstance(decoded, dict) else None
            except ValueError:
                parsed_json = None
        else:
            raise AIInvalidResponseError(
                "AI provider `message.content` must be JSON text or object."
            )

        usage_obj = envelope.get("usage")
        usage = AIUsage()
        if isinstance(usage_obj, dict):
            usage = AIUsage(
                input_tokens=_parse_optional_int(usage_obj.get("prompt_tokens")),
                output_tokens=_parse_optional_int(usage_obj.get("completion_tokens")),
                total_tokens=_parse_optional_int(usage_obj.get("total_tokens")),
            )

        latency_ms = max(0, int((time.perf_counter() - started) * 1000))
        logger.info(
            "External AI structured generation succeeded",
            extra={
                "extra_fields": {
                    "provider": self.provider_name,
                    "model": str(envelope.get("model") or request.model),
                    "latency_ms": latency_ms,
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                }
            },
        )
        return AIResponse(
            raw_text=raw_text,
            parsed_json=parsed_json,
            provider=self.provider_name,
            model=str(envelope.get("model") or request.model),
            latency_ms=latency_ms,
            usage=usage,
            response_id=str(envelope["id"]) if isinstance(envelope.get("id"), str) else None,
            finish_reason=(
                str(first_choice["finish_reason"])
                if isinstance(first_choice.get("finish_reason"), str)
                else None
            ),
            metadata={"response_bytes": size},
        )
