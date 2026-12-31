"""Select uniquely grounded HTTP-fake tests for outbound changes."""

import re
from collections import Counter

from app.core.errors import ValidationDomainError
from app.schemas.ai import SupportingTestScope
from app.schemas.capability_map import CapabilityMap
from app.services.execution_patch import validate_supporting_test_path
from app.services.planning.plan_review import PlanFacts, needs_investigation


def verified_declarations(source: str, test_class: str, methods: list[str]) -> bool:
    """Conservative cross-check for a single PHPUnit class in the pinned source."""
    # Ignore commented-out methods and strings that only look like declarations.
    code = re.sub(
        r"""//[^\n]*|#(?!\[)[^\n]*|/\*.*?\*/|'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*" """.strip(),
        " ", source, flags=re.S,
    )
    namespace, _, name = test_class.rpartition("\\")
    namespaces = re.findall(r"\bnamespace\s+([\w\\]+)\s*[;{]", code)
    if namespaces != ([namespace] if namespace else []):
        return False
    classes = list(re.finditer(r"\bclass\s+(\w+)", code))
    if len(classes) != 1 or classes[0][1] != name:
        return False
    body = code[classes[0].end():]
    found: set[str] = set()
    depth = 0
    for match in re.finditer(r"[{}]|\bfunction\s+(\w+)\s*\(", body):
        if match[0] == "{":
            depth += 1
        elif match[0] == "}":
            depth -= 1
            if depth == 0:
                return set(methods) <= found
        elif depth == 1:
            found.add(match[1])
    return False


def existing_payload_tests(
    facts: PlanFacts, cap: CapabilityMap, targets: frozenset[str],
    sources: dict[str, str] | None = None,
) -> tuple[SupportingTestScope, ...]:
    scopes: list[SupportingTestScope] = []
    for rid, evidence in facts.operation_evidence.items():
        item = facts.actionable.get(rid)
        if (
            item is None or item.category not in {"request_payload", "http_header"}
            or (item.category == "request_payload" and not evidence.missing_payload_fields)
            or (targets and rid not in targets) or needs_investigation(rid, facts)
        ):
            continue
        if len(evidence.calls) != 1 or evidence.calls[0].mapping != "verified":
            continue
        call = evidence.calls[0]
        target_count = sum(
            (client.target_url_or_expr, client.http_method) == (call.target, call.http_method)
            for client in cap.external_http_clients
        )
        if target_count != 1 or cap.coverage.truncated or (
            cap.repository_index is None and len(cap.http_fake_tests) >= 100
        ):
            continue
        candidates = [
            test for test in cap.http_fake_tests
            if (test.url, test.http_method) == (call.target, call.http_method)
        ]
        if len(candidates) != 1:
            continue
        test = candidates[0]
        if sources is not None and not verified_declarations(
            sources.get(test.file_path, ""), test.test_class, [test.method]
        ):
            continue
        fields = ", ".join(evidence.missing_payload_fields)
        subject = (
            f"header {item.service_spec_fact.details_json.get('header_name')}"
            if item.category == "http_header" else f"body fields {fields}"
        )
        expected = (
            f"Use the existing HTTP fake to capture {evidence.operation}. Assert the documented "
            f"values for {subject} and preserve existing fields."
        )
        if len(expected) > 1000:
            continue
        scope = SupportingTestScope(
            requirement_id=rid, file_path=test.file_path, action="modify",
            test_class=test.test_class, test_methods=[test.method],
            acceptance_by_method={test.method: expected},
            reason="The pinned HTTP-fake test asserts this exact outbound URL and method.",
        )
        try:
            validate_supporting_test_path(scope, set(facts.repository_files))
        except ValidationDomainError:
            continue
        scopes.append(scope)
    multiplicity = Counter(scope.file_path.casefold() for scope in scopes)
    return tuple(scope for scope in scopes if multiplicity[scope.file_path.casefold()] == 1)
