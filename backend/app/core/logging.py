"""Structured JSON logging, secret-redaction filter, and correlation-ID context utilities."""

from __future__ import annotations

import contextvars
import json
import logging
import re
import traceback
from datetime import UTC, datetime
from typing import Any

correlation_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "correlation_id",
    default="",
)

_SENSITIVE_KEY_RE = re.compile(
    r"(password|secret|token|authorization|auth[-_]?bearer|auth[-_]?basic|cookie|api[-_]?key|"
    r"credential|dsn)",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_AUTH_BASIC_HEADER_RE = re.compile(
    r"(Authorization\s*:\s*Basic\s+)([^\s\"',;)}\]]+)",
    re.IGNORECASE,
)
_BASIC_AUTH_RE = re.compile(
    r"(\b(?i:Basic)\s+)(?=[A-Za-z0-9+/=_-]*(?:[0-9+/=_-]|[A-Z][a-z]*[A-Z]))[A-Za-z0-9+/=_-]{8,}"
)
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)",
    re.IGNORECASE,
)
_KNOWN_TOKEN_RE = re.compile(
    r"\b(?:sk-ant-|sk_live|sk_test|rk_live|rk_test|ghp|gho|ghu|xox[baprs]|AIza)[A-Za-z0-9_\-]{8,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"
)
_URL_CREDENTIALS_RE = re.compile(r"(://[^:\s/@]+:)([^@\s/]+)(@)")
_INLINE_SECRET_RE = re.compile(
    r"(\b(?:password|passwd|pwd|secret|token|api[-_]?key|apikey|authorization|credential|"
    r"x-api-key|x-goog-api-key|(?:gemini|anthropic)_api_key|x-auth-token|x-webhook-secret)\s*[=:]\s*)"
    r"(?!(?:Bearer|Basic)\s)([^\s,;\"']+)",
    re.IGNORECASE,
)
_JSON_SECRET_RE = re.compile(
    r"([\"'](?:password|secret|token|api[-_]?key|apikey|authorization|credential|"
    r"x-goog-api-key|x-api-key|(?:gemini|anthropic)_api_key|client[-_]?secret)"
    r"[\"']\s*:\s*[\"'])([^\"']+)([\"'])",
    re.IGNORECASE,
)
_PHP_CALL_SECRET_RE = re.compile(
    r"((?:hash_hmac|mysqli_connect|new\s+(?:\\?PDO|mysqli))\s*\([^,]+,\s*[^,]+,\s*['\"])([^'\"]+)(?:['\"]|$)",
    re.IGNORECASE,
)
_CURL_OPT_SECRET_RE = re.compile(
    r"((?:CURLOPT_USERPWD|CURLOPT_XOAUTH2_BEARER)\s*(?:,|=>)\s*['\"])([^'\"]+)(?:['\"]|$)",
    re.IGNORECASE,
)
_HTTP_FLUENT_AUTH_RE = re.compile(
    r"((?:->|::)\s*(?:withToken|setBearerToken|withBearer)\s*\(\s*['\"])([^'\"]+)(?:['\"]|$)",
    re.IGNORECASE,
)


def redact_string(value: str) -> str:
    """Scrub inline Bearer/Basic tokens, private keys, URL credentials, JSON/PHP secrets."""
    masked = _PRIVATE_KEY_RE.sub("[REDACTED_PRIVATE_KEY]", value)
    masked = _BEARER_RE.sub(r"\1[REDACTED]", masked)
    masked = _AUTH_BASIC_HEADER_RE.sub(r"\1[REDACTED]", masked)
    masked = _BASIC_AUTH_RE.sub(r"\1[REDACTED]", masked)
    masked = _KNOWN_TOKEN_RE.sub("[REDACTED_TOKEN]", masked)
    masked = _URL_CREDENTIALS_RE.sub(r"\1[REDACTED]\3", masked)
    masked = _JSON_SECRET_RE.sub(r"\1[REDACTED]\3", masked)
    masked = _PHP_CALL_SECRET_RE.sub(r"\1[REDACTED]'", masked)
    masked = _CURL_OPT_SECRET_RE.sub(r"\1[REDACTED]'", masked)
    masked = _HTTP_FLUENT_AUTH_RE.sub(r"\1[REDACTED]'", masked)
    masked = _INLINE_SECRET_RE.sub(r"\1[REDACTED]", masked)
    return masked


def redact_value(value: Any) -> Any:
    """Recursively mask sensitive keys and inline secrets across dicts, lists, and strings."""
    if isinstance(value, dict):
        return redact_dict(value)
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item) for item in value]
    if isinstance(value, str):
        return redact_string(value)
    return value


def redact_dict(data: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of data with sensitive keys and inline secrets masked."""
    sanitized: dict[str, Any] = {}
    for key, value in data.items():
        if _SENSITIVE_KEY_RE.search(str(key)):
            sanitized[key] = "[REDACTED]"
        else:
            sanitized[key] = redact_value(value)
    return sanitized


class SecretRedactionFilter(logging.Filter):
    """Logging filter scrubbing secrets across messages, args, extras, and tracebacks."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        record.msg = redact_string(rendered)
        record.args = ()

        if isinstance(record.exc_text, str):
            record.exc_text = redact_string(record.exc_text)
        if isinstance(record.stack_info, str):
            record.stack_info = redact_string(record.stack_info)

        extra_fields = getattr(record, "extra_fields", None)
        if isinstance(extra_fields, dict):
            record.extra_fields = redact_dict(extra_fields)
        return True


class JsonLogFormatter(logging.Formatter):
    """Format log records as single-line structured JSON."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_string(record.getMessage()),
        }
        cid = correlation_id_var.get()
        if cid:
            payload["correlation_id"] = cid
        extra_fields = getattr(record, "extra_fields", None)
        if isinstance(extra_fields, dict):
            payload.update(redact_dict(extra_fields))
        if record.exc_info:
            exc_cls, exc_val, exc_tb = record.exc_info
            payload["exc_type"] = str(exc_cls.__name__) if exc_cls else None
            if exc_val is not None:
                payload["exc_message"] = redact_string(str(exc_val))
            if exc_tb is not None:
                formatted_tb = "".join(traceback.format_exception(exc_cls, exc_val, exc_tb))
                payload["exc_traceback"] = redact_string(formatted_tb)
        elif isinstance(record.exc_text, str):
            payload["exc_traceback"] = redact_string(record.exc_text)
        if isinstance(record.stack_info, str):
            payload["stack_info"] = redact_string(record.stack_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    """Configure root logger with structured JSON output and secret redaction."""
    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    handler = logging.StreamHandler()
    handler.addFilter(SecretRedactionFilter())
    handler.setFormatter(JsonLogFormatter())
    root_logger.handlers = [handler]
