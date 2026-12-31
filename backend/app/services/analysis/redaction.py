"""Secret redaction utilities dedicated to PHP AST snippets and CapabilityMap evidence."""

from __future__ import annotations

import re

from app.core.logging import redact_string

_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)",
    re.IGNORECASE,
)
_BASIC_AUTH_RE = re.compile(
    r"(\b(?i:Basic)\s+)(?=[A-Za-z0-9+/=_-]*(?:[0-9+/=_-]|[A-Z][a-z]*[A-Z]))[A-Za-z0-9+/=_-]{8,}"
)
_KNOWN_TOKEN_RE = re.compile(
    r"\b(?:sk_live|sk_test|rk_live|rk_test|ghp|gho|ghu|xox[baprs]|AIza)[A-Za-z0-9_\-]{8,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"
)
_PHP_KV_SECRET_RE = re.compile(
    r"((?:password|passwd|pwd|secret|token|api[-_]?key|apikey|authorization|"
    r"auth[-_]?bearer|auth[-_]?basic|credential|private[-_]?key|dsn)['\"]?\s*(?:=>|=|:)\s*['\"])"
    r"([^'\"]+)(['\"]|$)",
    re.IGNORECASE,
)
_PDO_POS_PWD_RE = re.compile(
    r"(new\s+(?:\\?PDO|mysqli)\s*\([^,]+,\s*[^,]+,\s*['\"])([^'\"]+)(['\"]|$)",
    re.IGNORECASE,
)
_PHP_DEFINE_SECRET_RE = re.compile(
    r"(define\s*\(\s*['\"][^'\"]*(?:SECRET|PASSWORD|PASS|TOKEN|KEY|CREDENTIAL)[^'\"]*['\"]"
    r"\s*,\s*['\"])([^'\"]+)(['\"]|$)",
    re.IGNORECASE,
)
_PDO_DSN_PWD_RE = re.compile(r"((?:password|pwd)=)([^\s;'\"]+)", re.IGNORECASE)
_CURL_USERPWD_RE = re.compile(
    r"((?:CURLOPT_USERPWD|CURLOPT_XOAUTH2_BEARER)\s*(?:,|=>)\s*['\"])([^'\"]+)(['\"]|$)",
    re.IGNORECASE,
)
_HASH_HMAC_SECRET_RE = re.compile(
    r"(hash_hmac\s*\([^,]+,\s*[^,]+,\s*['\"])([^'\"]+)(['\"]|$)",
    re.IGNORECASE,
)
_MYSQLI_CONNECT_PWD_RE = re.compile(
    r"(mysqli_connect\s*\([^,]+,\s*[^,]+,\s*['\"])([^'\"]+)(['\"]|$)",
    re.IGNORECASE,
)
_INLINE_HEADER_SECRET_RE = re.compile(
    r"\b((?:X-API-Key|X-Auth-Token|X-Webhook-Secret|X-Secret-Key)\s*:\s*)([^\s,;'\"]+)",
    re.IGNORECASE,
)
_LARAVEL_HTTP_AUTH_RE = re.compile(
    r"((?:->|::)\s*(?:withToken|setBearerToken|withBearer)\s*\(\s*['\"])([^'\"]+)(['\"]|$)",
    re.IGNORECASE,
)
_LARAVEL_BASIC_AUTH_CALL_RE = re.compile(
    r"((?:->|::)\s*withBasicAuth\s*\([^,]+,\s*['\"])([^'\"]+)(['\"]|$)",
    re.IGNORECASE,
)
_SENSITIVE_IDENT_RE = re.compile(
    r"(password|passwd|pwd|secret|token|api[-_]?key|apikey|authorization|auth[-_]?bearer|"
    r"auth[-_]?basic|credential|private[-_]?key|userpwd|xoauth2_bearer|hmac)",
    re.IGNORECASE,
)


def is_sensitive_identifier(name: str) -> bool:
    """Return True when a variable, key, or config identifier looks credential-bearing."""
    return bool(_SENSITIVE_IDENT_RE.search(name))


def redact_php_evidence(text: str | None, *, max_length: int = 300) -> str | None:
    """Scrub secrets, keys, DSN credentials, and tokens before storing AST/CapabilityMap text."""
    if text is None:
        return None
    cleaned = redact_string(text)
    cleaned = _PRIVATE_KEY_RE.sub("[REDACTED_PRIVATE_KEY]", cleaned)
    cleaned = _BASIC_AUTH_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _KNOWN_TOKEN_RE.sub("[REDACTED_TOKEN]", cleaned)
    cleaned = _INLINE_HEADER_SECRET_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _PHP_DEFINE_SECRET_RE.sub(r"\1[REDACTED]\3", cleaned)
    cleaned = _PHP_KV_SECRET_RE.sub(r"\1[REDACTED]\3", cleaned)
    cleaned = _PDO_POS_PWD_RE.sub(r"\1[REDACTED]\3", cleaned)
    cleaned = _MYSQLI_CONNECT_PWD_RE.sub(r"\1[REDACTED]\3", cleaned)
    cleaned = _HASH_HMAC_SECRET_RE.sub(r"\1[REDACTED]\3", cleaned)
    cleaned = _PDO_DSN_PWD_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _CURL_USERPWD_RE.sub(r"\1[REDACTED]\3", cleaned)
    cleaned = _LARAVEL_HTTP_AUTH_RE.sub(r"\1[REDACTED]\3", cleaned)
    cleaned = _LARAVEL_BASIC_AUTH_CALL_RE.sub(r"\1[REDACTED]\3", cleaned)
    cleaned = cleaned.strip()
    if len(cleaned) > max_length:
        return cleaned[: max_length - 3] + "..."
    return cleaned
