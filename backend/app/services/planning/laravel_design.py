"""Evidence-bound Laravel design proposals. These records never grant patch scope."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from pathlib import PurePosixPath
from typing import Any

from app.core.logging import redact_string
from app.schemas.ai import IntegrationPlanDraft
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import EndpointSpec, ServiceSpec
from app.schemas.planning import GapItem, GapMatrix
from app.services.execution_patch import safe_php_path
from app.services.planning.report_quality import check_draft, operations, require


@dataclass(frozen=True)
class DesignSection:
    title: str
    actions: tuple[str, ...]
    checks: tuple[str, ...]
    requirements: tuple[str, ...] = ()
    after: tuple[str, ...] = ()


@dataclass(frozen=True)
class ComponentProposal:
    role: str
    path: str
    symbol: str
    purpose: str


@dataclass(frozen=True)
class SuggestedComponent(ComponentProposal):
    """Additional review evidence only. Historical proposals retain their original digest."""

    basis: str
    rationale: str
    dependencies: tuple[str, ...]
    checks: tuple[str, ...]
    requirements: tuple[str, ...]

    def review_lines(self) -> tuple[str, ...]:
        return (
            "Location evidence · " + self.basis,
            "Design rationale · " + self.rationale,
            "Proposed dependencies · " + (", ".join(self.dependencies) or "None"),
            *("Acceptance · " + check for check in self.checks),
            "Related requirements · " + ", ".join(self.requirements),
        )


@dataclass(frozen=True)
class LaravelDesign:
    evidence: tuple[str, ...]
    proposals: tuple[ComponentProposal, ...]
    sections: tuple[DesignSection, ...]
    questions: tuple[str, ...]
    snapshot: str
    bundle: str
    fingerprint: str
    objective: str
    version: str = "laravel-design-v1"

    def digest(self) -> str:
        data = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(data.encode()).hexdigest()


def eligible_design(matrix: GapMatrix, draft: IntegrationPlanDraft) -> bool:
    """Never reinterpret a failed call, deferral, existing caller or partial step as new work."""
    review = draft.plan_review
    if (
        not review
        or draft.api_integration_steps
        or draft.proposed_file_changes
        or draft.deferral_proposals
    ):
        return False
    check_draft(matrix, draft)
    return (
        matrix.primary_framework == "laravel"
        and not review.approved_deferrals
        and not review.steps
        and bool(review.dispositions)
        and all(d.kind == "investigation" for d in review.dispositions)
        and any(_new_operation(rows) for rows in operations(matrix).values())
    )


def _new_operation(rows: list[GapItem]) -> bool:
    return any(
        i.service_spec_fact.spec_section == "endpoints"
        and i.status == "missing"
        and i.matching_rule_id == "RULE-EP-MISSING"
        and i.doc_evidence
        and not i.code_evidence
        and not i.outbound_operations
        for i in rows
    )


def _clean(value: str) -> str:
    return " ".join(redact_string(value).split())[:500]


def _fields(schema: dict[str, Any], path: str = "", depth: int = 0) -> list[str]:
    """Preserve parent-local requiredness and never serialize examples or defaults."""
    if depth > 12:
        return ["Inspect deeper schema in the pinned specification."]
    result: list[str] = []
    props = schema.get("properties")
    required = schema.get("required")
    if isinstance(props, dict):
        for key, child in props.items():
            if not isinstance(child, dict):
                continue
            field = f"{path}.{key}" if path else key
            rule = (
                "required"
                if isinstance(required, list) and key in required
                else (child.get("x-postman-requirement") or "requirement unspecified")
            )
            facts = [str(child.get("type", "unspecified")), str(rule)]
            for k in ("x-postman-condition", "x-postman-placeholder", "x-postman-data-uri-prefix"):
                if isinstance(child.get(k), str):
                    facts.append(str(child[k]))
            for k in ("minimum", "maximum", "minLength", "maxLength", "minItems"):
                if type(child.get(k)) in (int, float):
                    facts.append(f"{k} {child[k]}")
            if child.get("enum"):
                facts.append("enforce the pinned enum")
            result.append(_clean(f"{field} ({', '.join(facts)})"))
            result.extend(_fields(child, field, depth + 1))
    if isinstance(schema.get("items"), dict):
        result.extend(_fields(schema["items"], path + "[]", depth + 1))
    return result


def _components(
    cap: CapabilityMap, files: set[str], service: str, goal: str
) -> tuple[tuple[str, ...], tuple[ComponentProposal, ...]]:
    index = cap.repository_index
    if not index:
        return (), ()
    require(index.snapshot_hash == cap.snapshot_hash, "Mismatched repository index.")
    roles = {f.path: f.role for f in index.files if f.state == "parsed" and f.path in files}
    used = {p.casefold() for p in files} | {f.path.casefold() for f in index.files}
    names = {s.name.casefold() for s in index.symbols}
    title = re.findall(r"[A-Za-z][A-Za-z0-9]*", _clean(service))
    prefix = next((s for s in title if s.lower() not in {"the", "api", "service"}), "External")
    prefix = prefix[0].upper() + prefix[1:32]
    # Only observed PSR-style peers may suggest a directory. Never repurpose their symbols.
    patterns = {
        "client": ("Client", "send", "isolate credentials and HTTP transport"),
        "request": ("Request", "rules", "validate locally before dispatch"),
        "service": ("Service", "submit", "coordinate authorization, transport and outcome"),
        "controller": ("Controller", "handle", "connect the verified application entry point"),
        "test": (
            "IntegrationTest",
            "test_request_contract",
            "exercise the boundary with HTTP fakes",
        ),
    }
    evidence: list[str] = []
    proposals: list[ComponentProposal] = []
    for role, (suffix, method, purpose) in patterns.items():
        peers = [
            s
            for s in index.symbols
            if s.kind == "class"
            and roles.get(s.path) == role
            and s.path.startswith("tests/" if role == "test" else "app/")
            and safe_php_path(s.path)
            and s.start > 0
            and re.fullmatch(r"(?:[A-Za-z_]\w*\\)+[A-Za-z_]\w*", s.name, re.ASCII)
            and s.name.lower().replace("\\", "/") == s.path[:-4].lower()
        ]
        if not peers:
            continue
        peer = min(peers, key=lambda s: s.path)
        evidence.append(f"{role} convention: {peer.path}:{peer.start} ({peer.name}).")
        if len({s.name.rpartition("\\")[0] for s in peers}) != 1:
            continue
        symbol = peer.name.rpartition("\\")[0] + "\\" + prefix + suffix
        path = str(PurePosixPath(peer.path).with_name(prefix + suffix + ".php"))
        if (
            safe_php_path(path)
            and symbol.casefold() not in names
            and path.casefold() not in used
            and not any(p.startswith(path.casefold() + "/") for p in used)
        ):
            proposals.append(ComponentProposal(role, path, f"{symbol}::{method}", purpose))
    for s in index.symbols:
        if (
            s.kind == "class"
            and roles.get(s.path) == "model"
            and safe_php_path(s.path)
            and re.search(r"\b" + re.escape(PurePosixPath(s.path).stem) + r"s?\b", goal, re.I)
        ):
            evidence.append(
                f"Possible owner: {s.path}:{s.start} ({s.name}). Verify its key, "
                "tenant boundary and authorization. A model alone grants no access."
            )
    for call in cap.external_http_clients[:3]:
        if call.evidence and call.evidence[0].file_path in roles:
            ev = call.evidence[0]
            evidence.append(
                _clean(
                    f"HTTP example: {ev.file_path}:{ev.line_start} {call.caller_symbol}. "
                    "Reuse conventions only, never its credentials, retries or provider headers."
                )
            )
            break
    return tuple(evidence), tuple(proposals)


def _token_source(ep: EndpointSpec, spec: ServiceSpec) -> str | None:
    """Only infer an ordering edge from a static binding to the actual bearer variable."""
    if ep.auth_scheme_names or ep.method.upper() != "POST":
        return None
    binding = re.search(
        r"Static test mapping only: response\.(\w+) -> variable (\w+)\.",
        ep.description or "",
    )
    if not binding or not any(
        e.excerpt == binding[0] and ".event[" in (e.schema_path or "") for e in ep.evidence
    ):
        return None
    if not any(
        binding[1] in s.get("properties", {})
        for r in ep.responses
        if r.status_code.startswith("2")
        for s in r.schemas_by_content_type.values()
    ):
        return None
    if (
        sum(
            a.scheme == "bearer"
            and "{{" + binding[2] + "}}" in (a.description or "")
            and any(a.name in target.auth_scheme_names for target in spec.endpoints)
            for a in spec.auth_schemes
        )
        == 1
        and sum(a.scheme == "bearer" for a in spec.auth_schemes) == 1
    ):
        return binding[1]
    return None


def _operation(
    label: str,
    ep: EndpointSpec,
    rows: list[GapItem],
    token: str | None,
    after: tuple[str, ...],
    questions: list[str],
    *, historical: bool = False,
) -> DesignSection:
    ids = tuple(i.requirement_id for i in rows if i.actionable)
    title = ("Authentication prerequisite" if token else "Implement") + " · " + label
    if not _new_operation(rows):
        return DesignSection(
            f"Investigate · {label}",
            ("Preserve existing behavior. Resolve the matching rule and trace the actual caller.",),
            ("Pin the method, target, guards and tests before proposing any edits.",),
            ids,
        )
    sources = ", ".join(e.schema_path or e.filename or "" for e in ep.evidence)
    actions = [_clean(f"Contract source: {sources}")]
    for optional in re.findall(r"Table field (\w{1,64}) optional\. Sample spelling unverified\.",
                               ep.description or ""):
        actions.append(f"The table marks {optional} optional. Confirm its spelling before use.")
    checks = [f"Use Http::fake and assert the exact method and resolved URL for {label}."]
    if ep.auth_scheme_names and (not token or historical):
        actions.append(
            "Apply the operation's security contract: "
            + _clean(", ".join(ep.auth_scheme_names))
            + "."
        )
        checks.append(
            "Verify the expected authentication on this request and no credential leakage."
        )
        if len(after) > 1:
            actions.append(
                "Use the prerequisite's returned token in the Authorization header with "
                "the Bearer scheme. Keep the credential out of the request body."
            )
            checks.append("Assert login precedes dispatch and its token reaches this call only.")
    elif token:
        if not historical:
            if ep.auth_scheme_names:
                actions.append(
                    "Unresolved discrepancy · Postman associates Bearer with this request, "
                    "while the login flow issues that token for subsequent calls."
                )
            actions.append(
                "Bootstrap authentication is unresolved. Do not assume the issued token is "
                "required for its own request or that login needs no authentication. "
                "Confirm the initial credential and header requirements before implementation."
            )
            checks.append(
                "Keep login dispatch blocked until bootstrap authentication is confirmed. "
                "Then assert the confirmed credentials independently of the returned token."
            )
        prefix = "Send no inherited Authorization header. " if historical else ""
        actions.append(
            f"{prefix}Require a nonempty {token} "
            "from the saved success shape before issuing any dependent request. "
            "Resolve service credentials from protected server configuration."
        )
        checks.append("Missing, malformed or expired credentials must stop the dependent call.")
        if expiry := re.search(r"Documented token validity up to \d+ hours?", ep.description or ""):
            actions.append(expiry[0] + ". Discard invalid tokens earlier. Never log them.")
    else:
        actions.append("No named auth scheme on this operation. Confirm access requirements.")
    for parameter in ep.parameters:
        example = parameter.description or ""
        value = (
            " · application/json"
            if (
                parameter.name.lower() in {"content-type", "accept"}
                and example == "example=application/json"
            )
            else ""
        )
        actions.append(
            _clean(
                f"{parameter.location} · {parameter.name}{value} · "
                + ("required" if parameter.required else "not marked required")
            )
        )
    if ep.request_body:
        for mime, schema in ep.request_body.schemas_by_content_type.items():
            actions.append("Validate before sending " + _clean(mime) + ". Preserve nested fields.")
            paths = _fields(schema)
            actions.extend(paths)
            if any("data:application/pdf;base64," in field for field in paths):
                actions.extend(
                    [
                        "Check the authorized PDF, filename and actual content before encoding. "
                        "For inline submission use the data URI with Base64 bytes. "
                        "Passwords and document bytes must stay out of logs and persistent queues.",
                        "Measure the serialized body including Base64 expansion and JSON overhead.",
                    ]
                )
                checks.append(
                    "Round-trip a synthetic PDF. Reject invalid and oversized input "
                    "before any provider call. Never send the placeholder literally."
                )
            if any("conditional" in field for field in paths):
                questions.append(
                    f"{label}: verify the source of each conditional discriminator. "
                    "Do not substitute a similarly named field."
                )
        if limit := re.search(r"Total request size limit \d+ [KM]B", ep.description or ""):
            actions.append(limit[0] + ". Confirm the provider's exact byte units.")
        checks.append(
            "Assert request content and nesting. Invalid local input sends no HTTP request."
        )
    for response in ep.responses:
        code = response.status_code
        fields = [
            p.split(" (", 1)[0]
            for schema in response.schemas_by_content_type.values()
            for p in _fields(schema)
        ]
        source = "example" if response.confidence == "inferred" else "documented"
        actions.append(
            _clean(
                f"HTTP {code} ({source}) · "
                + (
                    ", ".join(fields)
                    or "no field schema established; do not assume a JSON envelope."
                )
            )
        )
        if response.is_error:
            if "payload.param" in fields:
                actions.append(
                    f"On HTTP {code}, translate only known payload.param values to local "
                    "field errors. Do not echo provider messages or raw replies."
                )
            checks.append(
                f"Fake HTTP {code}. Return a safe error with no success transition "
                "and no automatic replay."
            )
            if (
                re.search(r"invalid[- ]credentials", response.description or "", re.I)
                and code != "401"
                and "401" in ep.error_codes
            ):
                questions.append(
                    f"{label}: invalid credentials example uses HTTP {code}. "
                    "Confirm how this differs from documented HTTP 401."
                )
        elif code.startswith("2"):
            checks.append(
                f"Fake HTTP {code}. Validate the result before recording success. "
                "Reject malformed or incomplete replies."
            )
            if not token and ep.method.upper() == "POST" and "id" in fields:
                actions.append(
                    "Confirm the top-level id as the case or resource reference. "
                    "Do not substitute nested identifiers. Return only the agreed "
                    "reference to the authorized owner, not the raw response."
                )
        else:
            checks.append(f"Verify the documented HTTP {code} behavior separately.")
    for code in sorted(set(ep.error_codes) - {r.status_code for r in ep.responses}):
        actions.append(f"HTTP {code} · error status only. Confirm the response body.")
        checks.append(f"Fake HTTP {code}. No success transition or blind retry.")
    if not ep.responses:
        questions.append(f"{label}: confirm accepted statuses and response fields before mapping.")
    if ep.method.upper() in {"POST", "PATCH", "PUT", "DELETE"} and not token:
        actions.append(
            "Use an authorized local submission identity. Check existing storage before "
            "proposing a migration. If required, associate the remote reference with "
            "its verified owner in a short transaction after the call. Never hold a "
            "database lock over HTTP. Reconcile a lost reply before retrying."
        )
        checks.append(
            "Exercise duplicate submissions, timeout after dispatch and local save "
            "failure. Prevent duplicate side effects and false success."
        )
    return DesignSection(title, tuple(actions), tuple(checks), ids, after)


def build_design(
    matrix: GapMatrix,
    spec: ServiceSpec,
    cap: CapabilityMap,
    files: set[str],
    goal: str,
    *, historical: bool = False,
) -> LaravelDesign:
    """Pure projection of validated inputs. No provider-generated paths or authority."""
    require(
        matrix.snapshot_hash == cap.snapshot_hash
        and matrix.doc_bundle_hash == spec.doc_bundle_hash
        and matrix.primary_framework == cap.framework_detection.primary_framework == "laravel",
        "Design sources differ.",
    )
    groups = operations(matrix)
    endpoints = {f"{ep.method.upper()} {ep.path}": ep for ep in spec.endpoints}
    require(
        len(endpoints) == len(spec.endpoints) and set(groups) == set(endpoints),
        "The operation inventory is ambiguous.",
    )
    require(any(_new_operation(rows) for rows in groups.values()), "No missing API operation.")
    evidence, proposals = _components(cap, files, spec.title or "", goal)
    shared_ids = {i.requirement_id for rows in groups.values() for i in rows}
    shared = tuple(
        i.requirement_id
        for i in matrix.items
        if i.requirement_id not in shared_ids and i.actionable
    )
    actions = [
        "Confirm the protected entry point, authorization, ownership and local validation "
        "in the complete application. Preserve existing integrations and routes.",
        "Proposed flow: controller checks access, request rules validate input, service "
        "coordinates the operation, client sends the request. Map the outcome in the service "
        "before returning a safe result. Reuse equivalent layers when available.",
        "Resolve configuration on the server. Pin the provider origin, verify TLS, reject "
        "unexpected redirects and set finite timeouts. Do not reuse other providers' secrets.",
    ]
    for base in spec.base_urls:
        actions.append("Documented base: " + _clean(base.url.split("?")[0]))
    for route in cap.routes:
        if route.evidence and route.evidence[0].file_path in files:
            ev = route.evidence[0]
            actions.append(
                _clean(
                    f"Route convention: {ev.file_path}:{ev.line_start} maps {route.method} "
                    f"{route.path} to {route.handler_symbol}. Verify the correct protected route "
                    "group separately. Do not repurpose this handler."
                )
            )
            break
    for auth in spec.auth_schemes:
        location = auth.header_or_param_name or auth.location or "unconfirmed location"
        scheme = auth.scheme or auth.scheme_type
        actions.append(_clean(f"{auth.name} · {location} · scheme {scheme}"))
    entry = DesignSection(
        "Confirm ownership and configure transport",
        tuple(actions),
        (
            "Block stray HTTP. Denied access and invalid configuration send zero requests.",
            "Verify secret redaction in application logs, error messages and telemetry.",
        ),
        shared,
    )
    sections = [entry]
    questions = [
        "Verify the complete source tree, route guards, model relationships, persistence "
        "and test bootstrap. Absence in the analyzed snapshot does not prove global absence.",
        "Confirm required fields and success guarantees independently of stored examples.",
    ]
    for warning in spec.extraction_warnings:
        if "Verify spelling" in warning:
            questions.append(_clean(warning) + " Hold the disputed field. Never send both names.")
    questions.extend(_clean(c.summary) for c in matrix.unresolved_doc_conflicts)
    tokens = {op: _token_source(ep, spec) for op, ep in endpoints.items()}
    issuers = [op for op, value in tokens.items() if value and _new_operation(groups[op])]
    conflicts = {op for op, rows in groups.items()
                 if any(i.matching_rule_id == "RULE-TOKEN-BOOTSTRAP" for i in rows)}
    for op in sorted(conflicts):
        from app.services.planning.integration_boundary import circular_token
        tokens[op] = circular_token(endpoints[op], spec)
        if tokens[op] and _new_operation(groups[op]):
            issuers.append(op)
    for op in sorted(groups, key=lambda key: key not in issuers):
        if not any(i.actionable for i in groups[op]):
            continue
        ep = endpoints[op]
        if op in conflicts and op in issuers:
            if historical:
                ep = ep.model_copy(update={"auth_scheme_names": []})
            questions.append(f"{op} · Confirm the initial credential. Postman associates Bearer "
                             "with the issuer. Block implementation until resolved.")
        deps = [entry.title]
        if (
            op not in issuers
            and len(issuers) == 1
            and any(
                ep.auth_scheme_names == [a.name] and a.scheme == "bearer" for a in spec.auth_schemes
            )
        ):
            deps.append("Authentication prerequisite · " + issuers[0])
        sections.append(_operation(
            op, ep, groups[op], tokens[op], tuple(deps), questions, historical=historical
        ))
    expected = [i.requirement_id for i in matrix.items if i.actionable]
    actual = [rid for s in sections for rid in s.requirements]
    require(
        sorted(expected) == sorted(actual) and len(set(actual)) == len(actual),
        "Every actionable requirement needs a single design reference.",
    )
    done: set[str] = set()
    for s in sections:
        require(
            s.title not in done and set(s.after) <= done and s.actions and s.checks,
            "Invalid design dependencies or acceptance checks.",
        )
        done.add(s.title)
    return LaravelDesign(
        evidence,
        proposals,
        tuple(sections),
        tuple(dict.fromkeys(questions)),
        matrix.snapshot_hash,
        matrix.doc_bundle_hash,
        matrix.input_fingerprint,
        _clean(goal),
    )
