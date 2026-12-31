"""Derive offline request targets, never a provider implementation, from pinned inputs."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from app.core.errors import ValidationDomainError
from app.schemas.ai import (
    IntegrationPlanDraft,
    PlanFileScope,
    ProposedFileChangeDraft,
    SupportingTestScope,
)
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec

if TYPE_CHECKING:
    from app.services.planning.plan_review import PlanFacts


def target_source(symbol: str, operation: str) -> str:
    """This first slice authorizes one pure definition, no transport or secret access."""
    method, path = operation.split(" ")
    namespace, _, name = symbol.split("::")[0].rpartition("\\")
    return (
        "<?php\ndeclare(strict_types=1);\n\n"
        f"namespace {namespace};\n\nfinal class {name}\n{{\n"
        "    public static function build(): array\n    {\n"
        f"        return ['method' => '{method}', 'path' => '{path}'];\n"
        "    }\n}\n"
    )


def verify_target_source(
    draft: IntegrationPlanDraft, step_id: str, changes: dict[str, bytes]
) -> None:
    review = draft.plan_review
    if not review:
        return
    for step in review.steps:
        if step.step_id != step_id:
            continue
        for scope in step.scope:
            if not scope.evidence_id.startswith("target-v1:"):
                continue
            operation = review.operation_evidence[scope.requirement_id].operation
            expected = target_source(scope.symbol, operation).encode()
            if changes.get(scope.file_path, b"").replace(b"\r\n", b"\n") != expected:
                raise ValidationDomainError(
                    "Supply the exact approved offline target. No dispatch or extra code allowed."
                )


@dataclass(frozen=True)
class EndpointTarget:
    scope: PlanFileScope
    proposal: ProposedFileChangeDraft
    test: SupportingTestScope
    operation: str

    @property
    def title(self) -> str:
        return f"Define the offline request target for {self.operation}."

    @property
    def description(self) -> str:
        return (
            f"Create {self.scope.symbol}. Use the exact PHP template below. "
            "Keep the path relative to the provider base URL. Do not include a host, headers, "
            "credentials or payload. Do not send requests, wire callers or edit simulators. "
            "Authentication, mapping, dispatch and response handling require separate evidence.\n"
            + target_source(self.scope.symbol, self.operation)
        )


def with_endpoint_targets(
    facts: PlanFacts, cap: CapabilityMap, spec: ServiceSpec, sources: dict[str, str]
) -> PlanFacts:
    """A separate create-only proof. No synthetic call site or existing-file permission."""
    from app.services.planning.laravel_layout import _available, _mapping
    from app.services.planning.source_layout import complete

    index = cap.repository_index
    paths = set(facts.repository_files)
    composer = sources.get("composer.json", "")
    if (
        not index or index.snapshot_hash != cap.snapshot_hash or not complete(cap)
        or cap.coverage.excluded_files_count or cap.coverage.limitations
        or cap.coverage.total_files_in_archive != len(paths)
        or cap.coverage.analyzed_php_files != sum(p.endswith(".php") for p in paths)
        or not {"bootstrap/app.php", "composer.json"} <= paths
        or not any(p.startswith("routes/") and p.endswith(".php") for p in paths)
        or cap.framework_detection.primary_framework != "laravel"
        or facts.declared_runner != "PHPUnit" or _mapping(composer) is not True
        or spec.conflicts or len(spec.base_urls) != 1 or not spec.base_urls[0].evidence
        or not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?:/[\w.-]+)*/?", spec.base_urls[0].url)
        or not 1 <= len(spec.endpoints) <= 12
        or len(index.files) != len(paths) or {f.path for f in index.files} != paths
        or len({path.casefold() for path in paths}) != len(paths)
        or any(f.state != "parsed" for f in index.files if f.path.endswith(".php"))
        or any(path.endswith("/composer.json") for path in paths)
        or any(facts.scope_by_requirement.values()) or facts.provider_client_anchors
        or any(not re.fullmatch(r"https?://[\w.-]+\.invalid(?:/[^?#]*)?",
                                 client.target_url_or_expr or "", re.ASCII | re.I)
               for client in cap.external_http_clients)
    ):
        return facts
    digest = hashlib.sha256(composer.encode()).hexdigest()
    if not any(f.path == "composer.json" and f.sha256 == digest for f in index.files):
        return facts
    doc = json.loads(composer)
    if (any(set(doc.get(key, {})) != {"psr-4"} for key in ("autoload", "autoload-dev"))
            or not isinstance(doc.get("require-dev"), dict)
            or not isinstance(doc["require-dev"].get("phpunit/phpunit"), str)):
        return facts
    # Require a real, unambiguous sibling namespace for both production and tests.
    # A simulated client's declaration proves layout only, never a provider call.
    peers = [s for s in index.symbols if s.kind == "class" and s.start > 0]
    clients = [s for s in peers if s.name.endswith("Client")]
    units = [s for s in peers if s.path.startswith("tests/Unit/") and s.name.endswith("Test")]
    if not clients or not units or any(
        s.path != s.name.replace("\\", "/").replace("App/", "app/", 1)
        .replace("Tests/", "tests/", 1) + ".php"
        or not re.fullmatch(r"(?:App\\Integrations\\\w+Client|Tests\\Unit\\\w+Test)",
                            s.name, re.ASCII) for s in clients + units
    ):
        return facts
    title = re.match(r"([A-Za-z][A-Za-z0-9]{2,24})(?:\s|$)", spec.title or "")
    if not title or title[1].lower() in {"the", "api", "external", "service"}:
        return facts
    provider = title[1][0].upper() + title[1][1:]
    if any(provider.lower() in c.name.lower() for c in clients):
        return facts
    targets: dict[str, EndpointTarget] = {}
    names = {sym.name.split("::")[0].casefold() for sym in index.symbols}
    for rid, item in facts.actionable.items():
        fact = item.service_spec_fact
        if fact.spec_section != "endpoints":
            continue
        op = facts.operation_keys.get(rid)
        proof = facts.operation_evidence.get(rid)
        if (not op or not proof or proof.calls or item.matched_capabilities
                or item.code_evidence or item.outbound_operations or not item.doc_evidence
                or item.status != "missing" or item.matching_rule_id != "RULE-EP-MISSING"
                or fact.confidence != "documented" or proof.gap_status != "missing"
                or proof.operation != " ".join(op) or fact.fact_key != proof.operation
                or op[0] not in {"POST", "GET", "PATCH", "PUT", "DELETE"}
                or not re.fullmatch(r"(?:/[a-z][a-z0-9_-]*){1,6}", op[1])
                or len(op[1]) > 70 or rid in facts.unbound_success_continuations
                or any(edge.requirement_id == rid for edge in facts.prerequisites)):
            return facts
        matches = [e for e in spec.endpoints if (e.method, e.path) == op]
        if len(matches) != 1 or matches[0].confidence != "documented":
            return facts
        stem = provider + op[0].title() + "".join(
            part.title() for part in re.findall("[a-z0-9]+", op[1])
        ) + "Target"
        path = f"app/Integrations/{stem}.php"
        test_path = f"tests/Unit/{stem}Test.php"
        symbol = f"App\\Integrations\\{stem}"
        test_class = f"Tests\\Unit\\{stem}Test"
        if (not _available(path, paths) or not _available(test_path, paths)
                or {symbol.casefold(), test_class.casefold()} & names):
            return facts
        paths.update((path, test_path))
        tests = {
            "test_exact_request_target": (
                f"Assert {proof.operation} exactly, including verb, case and leading slash."
            ),
            "test_no_transport_or_credentials": (
                "Assert only method and path are returned, with no host, token, body or I/O."
            ),
        }
        targets[rid] = EndpointTarget(
            PlanFileScope(
                requirement_id=rid, file_path=path, action="create", symbol=symbol+"::build",
                evidence_id=f"target-v1:{cap.snapshot_hash}:{digest}:{rid}",
            ),
            ProposedFileChangeDraft(
                file_path=path, action="create", component_role="Offline request target",
                requirement_ids=[rid], summary=(
                    f"Define {proof.operation} without dispatch. composer.json maps App and "
                    f"Tests. Layout only: {clients[0].path}:{clients[0].start} and "
                    f"{units[0].path}:{units[0].start}. Neither proves provider support."
                ),
            ),
            SupportingTestScope(
                requirement_id=rid, action="create", file_path=test_path, test_class=test_class,
                test_methods=list(tests), acceptance_by_method=tests,
                reason=f"Check the new {proof.operation} target without contacting the provider.",
            ),
            proof.operation,
        )
    if len(targets) != len(spec.endpoints):
        return facts
    from app.services.planning.adjacent import adjacent_workflow
    from app.services.planning.evidence_review import review_notes

    notes = review_notes("", spec.model_dump(mode="json"), set(facts.repository_files))
    limits = (
        "Offline targets only. Do not dispatch, send credentials, change existing clients "
        "or mark provider support complete. Resolve open contract questions separately.",
        *adjacent_workflow(cap, spec, paths),
        *("Provider review: " + note for note in notes),
    )
    guidance = dict(facts.guidance)
    for rid, target in targets.items():
        guide = guidance.get(rid)
        if guide is None:
            continue
        bootstrap = any(
            item.matching_rule_id == "RULE-TOKEN-BOOTSTRAP"
            and facts.operation_keys.get(key) == facts.operation_keys[rid]
            for key, item in facts.actionable.items()
        )
        guidance[rid] = guide.model_copy(update={
            "current": ["No verified provider dispatch. Keep any local examples isolated."],
            "instructions": ["Implement the fixed request target only. No HTTP or persistence."],
            "related": [target.proposal.summary],
            "authentication": (
                "Bootstrap authentication is unresolved. Never use a token to obtain itself."
                if bootstrap else "No credentials in this step. Before any future dispatch, "
                "verify the operation's security contract and credential source."
            ),
            "testing": [f"Run {target.test.file_path} with PHPUnit. No network or secrets."],
        })
    return replace(
        facts, endpoint_targets=targets, guidance=guidance,
        analysis_notes=tuple(dict.fromkeys((*facts.analysis_notes, *limits))),
    )

