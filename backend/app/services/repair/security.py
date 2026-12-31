"""Fail closed on new capabilities outside a data-only PHP validation repair."""

from __future__ import annotations

import re
from collections import Counter

from app.core.logging import redact_string
from app.services.execution_validation import _security_issue

_RULES = {
    "command_or_include": r"\b(?:eval|system|exec|include"
    r"|require|passthru|shell_exec|proc_open|popen|file_put_contents|unlink)\b|[\x60]",
    "deserialize": r"\b(?:unserialize|extract|assert|call_user_func)\s*\(",
    "database": r"\b(?:query|raw|delete|destroy|truncate|drop"
    r"|migrate|forceDelete|update|insert|save|statement|whereRaw)\s*\(",
    "transport": r"\b(?:curl_init|curl_setopt(?:_array)?|curl_exec"
    r"|retry|request|post|send|dispatch|redirect)\s*\(",
    "secrets": r"\b(?:authorization|bearer|api[_-]?key|password|secret|access_token|cookie)\b",
    "logging": r"\b(?:echo|print|logger|log|dump|dd|var_dump|error_log)\b",
    "dynamic": r"\$\$|\$\w+\s*\(|<\?|\?>|https?://",
    "bypass": r"\b(?:withoutMiddleware|withoutGlobalScopes"
    r"|verify_peer|CURLOPT_SSL_VERIFYPEER|CURLOPT_FOLLOWLOCATION)\b",
}


def audit(before: bytes, after: bytes) -> list[str]:
    old = before.decode()
    new = after.decode()
    problems = []
    if _security_issue(old, new, set()) or redact_string(new) != new:
        problems.append("platform_security")
    additions = Counter(new.splitlines()) - Counter(old.splitlines())
    removals = Counter(old.splitlines()) - Counter(new.splitlines())
    if any(
        re.search(_RULES["secrets"] + "|authorize|middleware|checkPermission", s, re.I)
        for s in removals
    ):
        problems.append("removed_control")
    for rule, pattern in _RULES.items():
        if any(re.search(pattern, s, re.I) for s in additions):
            problems.append(rule)
    return problems
