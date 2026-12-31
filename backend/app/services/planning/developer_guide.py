"""Build developer instructions from the same pinned inputs used for scope validation."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from io import BytesIO
from zipfile import BadZipFile, ZipFile

from app.core.config import Settings
from app.core.errors import ValidationDomainError
from app.schemas.ai import DeveloperGuidance, SupportingTestScope
from app.schemas.capability_map import (
    CapabilityMap,
    CodeEvidenceRef,
    IndexedSymbol,
    is_phpunit_test_path,
)
from app.schemas.documentation import EndpointSpec, ServiceSpec
from app.services.ai.base import AIProvenanceError
from app.services.analysis.repository_index import OperationPaths, module
from app.services.planning import curl_repairs
from app.services.planning.plan_review import PlanFacts, operation_label
from app.services.planning.test_candidates import verified_declarations
from app.services.repository.zip_security import has_commit_archive_root, inspect_repo_zip_bytes
from app.services.storage import StorageService


def read_planning_sources(
    settings: Settings, path: str, cap: CapabilityMap, manifest: dict[str, str],
    *, only: set[str] | None = None,
) -> dict[str, str]:
    """Read bounded local context only. Never execute PHP or transmit whole files."""
    primary = {ref.file_path for c in cap.external_http_clients for ref in c.evidence}
    primary.add("composer.json")
    primary.update(
        ref.file_path for c in cap.external_http_clients for ref in c.invocation_evidence
    )
    primary.update(e.file_path for e in cap.coverage.unresolved_dynamic_constructs)
    if cap.repository_index:
        primary.update(s.path for s in cap.repository_index.symbols
                       if s.path.startswith("app/Jobs/") and s.kind == "method")
    tests = {name for name in manifest if _test_path(name)}
    candidates = {test.file_path for test in cap.http_fake_tests}
    primary.update(candidates)
    if "config/services.php" in manifest:
        primary.add("config/services.php")
    try:
        raw = StorageService(settings.storage_root).read_document_bytes(
            path, max_bytes=settings.max_repo_upload_bytes
        )
        if hashlib.sha256(raw).hexdigest() != cap.snapshot_hash:
            raise AIProvenanceError("The planning archive differs from its pinned snapshot.")
        # Reuse intake's validated logical -> physical identity. Never search by suffix.
        inspection = inspect_repo_zip_bytes(
            raw,
            max_archive_bytes=settings.max_repo_upload_bytes,
            max_archive_entries=settings.max_repo_archive_entries,
            max_extracted_files=settings.max_repo_extracted_files,
            max_single_file_bytes=settings.max_repo_single_file_bytes,
            max_total_uncompressed_bytes=settings.max_repo_total_uncompressed_bytes,
            max_dir_depth=settings.max_repo_dir_depth,
            preserve_archive_root=any(has_commit_archive_root(name) for name in manifest),
        )
        members = {item.relative_path: item for item in inspection.included_files}
        result = {}
        remaining = settings.max_repo_total_uncompressed_bytes
        with ZipFile(BytesIO(raw)) as archive:
            selected = primary | tests if only is None else only
            for name in sorted(selected, key=lambda p: (p not in primary, p)):
                if not manifest.get(name):
                    continue
                member = members.get(name)
                if not member or not member.archive_member or member.sha256 != manifest[name]:
                    raise AIProvenanceError("The planning source is absent or changed.")
                entry = archive.getinfo(member.archive_member)
                if entry.file_size > min(remaining, settings.max_repo_single_file_bytes):
                    continue
                data = archive.read(entry)
                remaining -= len(data)
                if hashlib.sha256(data).hexdigest() != manifest[name]:
                    raise AIProvenanceError("Planning source differs from its manifest.")
                result[name] = data.decode("utf-8", errors="replace")
        return result
    except (ValidationDomainError, OSError, BadZipFile):
        # Older snapshots may only have structured evidence.
        return {}


def _route_examples(
    routes: list[str], symbols: list[IndexedSymbol], sources: dict[str, str]
) -> list[str]:
    """Suggest existing feature tests for literal and model-ID URLs without granting scope."""
    found = []
    for test in symbols:
        method = test.name.partition("::")[2]
        if test.kind != "method" or not method.startswith("test_") or not _test_path(test.path):
            continue
        source = sources.get(test.path, "").splitlines()[test.start - 1:test.end]
        for line in source:
            match = re.match(
                r"^\s*\$this->(get|post|delete|put|patch)\(\s*'(/[\w/-]+)'"
                r"(?:\s*\.\s*\$\w+->id\s*\.\s*'(/[\w/-]+)')?\s*[,)]",
                line,
            )
            if not match:
                continue
            url = match[2] + ("{}" + match[3] if match[3] else "")
            if any(re.sub(r"\{\w+\}", "{}", r) == match[1].upper() + " " + url for r in routes):
                found.append(
                    f"Existing test candidate {test.name} ({test.path}:{test.start}). "
                    "Check assertions before extending. Runtime coverage unverified."
                )
                break
        if len(found) == 3:
            break
    return found


def _location(ref: CodeEvidenceRef) -> str:
    return f"{ref.file_path}:{ref.line_start}–{ref.line_end} · {ref.symbol_name or 'scope unknown'}"


def _test_path(path: str) -> bool:
    return is_phpunit_test_path(path) or (
        path.startswith(("tests/Feature/", "tests/Unit/")) and path.endswith(".php")
    )


def _body_lines(source: str, ref: CodeEvidenceRef, fields: list[str]) -> list[str]:
    """Quote only literal key-to-variable mappings, never credentials or whole source lines."""
    lines = source.splitlines()[ref.line_start - 1 : ref.line_end]
    result = []
    for line in lines:
        match = re.fullmatch(
            r"""(['"])([A-Za-z_]\w*)\1\s*=>\s*\$\w+(?:->\w+)?,?""", line.strip()
        )
        nested = re.fullmatch(
            r"'(\w+)'\s*=>\s*\[\s*'(\w+)'\s*=>\s*\$(\w+)\s*\],?", line.strip()
        )
        if nested and f"{nested[1]}.{nested[2]}" in fields:
            result.append(line.strip())
        if match and match[2] in fields:
            result.append(line.strip())
    return result[:8]


def _inputs(source: str, symbol: str, line: int) -> list[str]:
    """Only show simple parameters from the named method enclosing the call site."""
    prefix = "\n".join(source.splitlines()[:line])
    signatures = list(re.finditer(r"\bfunction\s+(\w+)\s*\(([^()]{0,500})\)", prefix))
    if not signatures or signatures[-1][1] != symbol.split("::")[-1]:
        return []
    signature = signatures[-1]
    body = prefix[signature.end() :]
    if body.count("{") <= body.count("}"):
        return []
    return re.findall(r"\$[a-zA-Z_]\w*", signature[2])


def _related(
    cap: CapabilityMap, facts: PlanFacts, symbol: str, operation: tuple[str, str],
    *, indexed_callers: bool = False,
) -> list[str]:
    """Traverse incoming typed edges. A method shared by several operations is ambiguous."""
    if sum(c.caller_symbol == symbol for c in cap.external_http_clients) > 1:
        return ["Multiple calls share this method. Verify the consuming branch before editing."]
    related = []
    seen = {symbol}
    # Legacy maps lack the ranked graph. Do not expand the same fan-in a second time.
    for _ in range(0 if indexed_callers else 4):
        callers = set()
        for edge in cap.relationships:
            if edge.relation not in {"calls", "routes_to"} or edge.target_symbol not in seen:
                continue
            if edge.source_symbol in seen:
                continue
            for ref in edge.evidence:
                if ref.file_path in facts.repository_files:
                    related.append(
                        f"{edge.source_symbol} → {edge.target_symbol} · {_location(ref)}"
                    )
                    callers.add(edge.source_symbol)
        if not callers:
            break
        seen.update(callers)
    for rid, item in facts.actionable.items():
        if facts.operation_keys.get(rid) != operation:
            continue
        for call in item.outbound_operations:
            if call.call_source.symbol_name == symbol:
                related.extend(
                    _location(ref)
                    for ref in call.invocation_sources
                    if ref.file_path in facts.repository_files
                )
    for response in cap.responses_and_errors:
        if response.upstream_client_symbol != symbol:
            continue
        for ref in response.evidence:
            if (
                ref.file_path in facts.repository_files
                and ref.symbol_name == response.handler_symbol
            ):
                codes = (
                    "checks HTTP " + ", ".join(response.status_codes)
                    if response.status_codes else "status forwarding"
                )
                related.append(
                    f"Response handling · {_location(ref)} · {codes}. "
                    "Keep this path intact unless separately scoped."
                )
    return list(dict.fromkeys(related))


def _responses(endpoint: EndpointSpec | None) -> list[str]:
    results = []
    for response in endpoint.responses if endpoint else []:
        shapes = []
        for media, schema in response.schemas_by_content_type.items():
            props = schema.get("properties")
            fields = ", ".join(props) if isinstance(props, dict) else ""
            shapes.append(f"{media} · {fields or schema.get('type') or 'see source schema'}")
        body = "; ".join(shapes) or "body schema unspecified"
        results.append(f"HTTP {response.status_code} · {body}")
    return results or ["Response contract unavailable. Confirm outcomes with the provider."]


def _test_options(
    cap: CapabilityMap,
    facts: PlanFacts,
    rid: str,
    sources: dict[str, str],
    selected: tuple[SupportingTestScope, ...],
) -> list[str]:
    chosen = [test for test in selected if test.requirement_id == rid]
    if chosen:
        return [
            f"{test.action.capitalize()} {test.file_path} · {test.test_class}::{method}"
            for test in chosen
            for method in test.test_methods
        ]
    handoff = facts.operation_evidence.get(rid)
    calls = [c for c in handoff.calls if c.mapping == "verified"] if handoff else []
    matches = {
        f"{test.file_path} · {test.test_class}::{test.method}"
        for test in cap.http_fake_tests
        for call in calls
        if test.file_path in facts.repository_files
        and verified_declarations(
            sources.get(test.file_path, ""), test.test_class, [test.method]
        )
        and (test.url, test.http_method) == (call.target, call.http_method)
    }
    for name, source in sources.items():
        if not _test_path(name) or "Http::fake(" not in source:
            continue
        # Wildcard fakes and indirect feature tests can guide review without
        # granting execution scope. Require verb and URL in the same test.
        routes = {
            route.path for route in cap.routes
            if route.handler_symbol and any(
                ref.symbol_name == route.handler_symbol for c in calls
                for ref in c.invocation_sources
            )
        }
        for part in re.split(r"\bfunction\s+", source)[1:]:
            method = re.match(r"(test\w+)\s*\(", part)
            if not method or "Http::fake(" not in part:
                continue
            if not cap.repository_index or not any(
                m.kind == "method" and m.path == name and m.name.endswith("::" + method[1])
                for m in cap.repository_index.symbols
            ):
                continue
            fields = re.findall(r"""\$\w+\[['"](\w+)['"]\]\s*===""", part)
            headers = re.findall(r"""->hasHeader\(['"]([\w-]+)['"]""", part)
            saved = re.findall(r"""assertSame\('(\w+)',\s*\$\w+->fresh\(\)->(\w+)""", part)
            asserted = fields + headers + [f"{field}={value}" for value, field in saved]
            summary = ", ".join(asserted) or "inspect the assertion body"
            for route in routes:
                suffix = route.rsplit("/", 1)[-1]
                if (re.fullmatch(r"[\w-]+", suffix) and "assertSessionHasErrors(" in part
                        and re.search(r"->post\(['\"][^'\"]+/" + re.escape(suffix)
                                      + r"""['"]""", part)):
                    matches.add(f"{name} · {method[1]} · preserve rejection on {route} "
                                f"and {summary}. Keep this regression unchanged.")
            for call in calls:
                if not call.target or not call.http_method:
                    continue
                url = re.escape(call.target).replace(re.escape("{dyn}"), r"[\w.-]+")
                if (re.search(r"->url\(\)\s*===\s*['\"]" + url + r"['\"]", part)
                        and re.search(r"->method\(\)\s*===\s*['\"]"
                                      + re.escape(call.http_method) + r"['\"]", part)):
                    matches.add(f"{name} · {method[1]} · preserves {call.http_method} "
                                f"and URL, {summary}. Extend only matching request assertions.")
        if any(
            c.target
            and c.target in source
            and c.http_method
            and re.search(r"['\"]" + re.escape(c.http_method) + r"['\"]", source)
            for c in calls
        ) and not any(m.startswith(name + " ·") for m in matches):
            matches.add(f"{name} · check the PHPUnit or Pest case for this request")
    if matches:
        return [
            "Candidate only. Review scope before editing. Use a separate failure "
            "case for each negative scenario below.",
            *sorted(matches),
        ]
    return [
        "No unique existing test was verified. Propose a focused test beside the existing "
        "feature tests or under tests/Feature/ and review its scope before execution."
    ]


def _instructions(facts: PlanFacts, rid: str, fields: list[str]) -> list[str]:
    item = facts.actionable[rid]
    section = item.service_spec_fact.spec_section
    detail = item.service_spec_fact.details_json
    if rid in facts.wrong_methods:
        return [
            f"Replace {facts.wrong_methods[rid]} with {operation_label(rid, facts)}. "
            "Preserve configured credentials and check the outgoing method and path."
        ]
    if section == "endpoints.request":
        return [
            (
                f"Map {', '.join(fields)} into the outbound body before sending. "
                "Use the caller's value for each request. Preserve the other mapped fields."
                if fields
                else "Compare the existing payload with the documented constraints. "
                "Keep mapped fields and add only missing validation."
            ),
            "Trace each input to its guard. Reject invalid values before transport where required. "
            "Preserve existing response handling and verify the caller still receives the result.",
        ]
    if item.matching_rule_id == "RULE-RESP-TYPED-GUARDS":
        return [item.recommended_next_action,
                "Preserve failure propagation and verify persisted state on rejection."]
    if section == "required_headers":
        return [
            f"Set {detail.get('header_name')} on the consuming request. Confirm its value "
            "source and lifetime. Keep the header separate from body fields."
        ]
    if section.startswith("endpoints.responses"):
        return [
            "Compare the existing response branch against each documented outcome. "
            "Add only missing cases. Test success and failure paths independently. "
            "Decode a body only when its format is documented."
        ]
    if section == "endpoints.parameters":
        return [
            f"Encode {detail.get('name')} in the documented {detail.get('location')} "
            "position and verify the final request."
        ]
    if section == "endpoints.auth":
        return [
            "Check the documented scheme on this operation. Reuse configured credentials "
            "and test with a dummy value. Keep secrets out of logs and fixtures."
        ]
    return [item.recommended_next_action]


def _stored_inputs(
    cap: CapabilityMap, sources: dict[str, str], symbol: str, params: list[str],
    declared: dict[str, list[IndexedSymbol]],
) -> tuple[list[str], bool]:
    """Recognize a direct model-to-client call and a matching validated create site."""
    calls = [c for c in cap.external_http_clients if c.caller_symbol == symbol]
    if len(calls) != 1 or not params or len(declared.get(symbol, [])) != 1:
        return [], False
    method = symbol.split("::")[-1]
    refs = [e for e in calls[0].invocation_evidence if f"->{method}(" in (e.excerpt or "")]
    if len(refs) != 1:
        return [], False
    ref = refs[0]
    owners = declared.get(ref.symbol_name or "", [])
    if len(owners) != 1 or not owners[0].types or len(owners[0].parameters) != 1:
        return [], False
    owner = owners[0]
    var = "$" + owner.parameters[0]
    if len(owner.types) != 1 or owner.path != ref.file_path:
        return [], False
    model = owner.types[0]
    args = ",".join(var + "->" + name[1:] for name in params)
    if f"->{method}({args})" not in re.sub(r"\s+", "", ref.excerpt or ""):
        return [], False
    lines = sources.get(owner.path, "").splitlines()
    if not (owner.start <= ref.line_start <= owner.end and ref.line_start <= len(lines)):
        return [], False
    if (ref.excerpt or "").strip() != lines[ref.line_start - 1].strip():
        return [], False
    trace = [f"{owner.name} at {ref.file_path}:{ref.line_start} passes "
             + ", ".join(f"{name} from {var}->{name[1:]}" for name in params) + "."]
    if not model or "\\" not in model:
        return trace, False
    short = model.split("\\")[-1]
    # A FormRequest at creation is useful context, not proof for every later write.
    for validation_site in getattr(cap, "validation_rules", ()):
        methods = declared.get(validation_site.target_symbol or "", [])
        if len(methods) != 1 or not validation_site.evidence:
            continue
        creator = methods[0]
        if (len(creator.types) != 1 or len(creator.parameters) != 1
                or _test_path(creator.path)
                or creator.path != validation_site.evidence[0].file_path):
            continue
        source = sources.get(creator.path, "")
        if not re.search(r"(?m)^use\s+" + re.escape(model) + ";", source):
            continue
        body = "\n".join(source.splitlines()[creator.start-1:creator.end])
        request = re.escape("$" + creator.parameters[0])
        if not re.search(
            r"^\s*public\s+function\s+\w+\([^{}]*\)\s*(?::\s*[\w\\]+)?\s*\{\s*"
            r"(?:\$\w+\s*=\s*)?" + re.escape(short)
            + r"::create\(\s*" + request + r"->validated\(\)\s*(?:\)|\+\s*\[)", body
        ):
            continue
        validators = [v for v in cap.validation_rules
                      if v.target_symbol == creator.types[0] and v.evidence]
        if len(validators) != 1:
            continue
        validator = validators[0]
        ev = validator.evidence[0]
        if ev.symbol_name != f"{validator.target_symbol}::rules" or _test_path(ev.file_path):
            continue
        for name in params:
            key = name[1:]
            form_rules = validator.rules_by_field.get(key, [])
            if ("form_request" in validation_site.rules_by_field.get(key, [])
                    and "required" in form_rules
                    and any(re.fullmatch(r"in:[\w,.-]{1,100}", rule) for rule in form_rules)):
                trace.append(
                    f"{ev.symbol_name} ({ev.file_path}:{ev.line_start}) validates {key} "
                    f"as required with {next(r for r in form_rules if r.startswith('in:'))}. "
                    f"{creator.name} passes validated input to {short}::create. "
                    "Preserve that check. Verify other write paths separately."
                )
    if "$reference" not in params:
        return trace, False
    matches = []
    for group in declared.values():
        for site in group:
            if site.kind != "method" or _test_path(site.path):
                continue
            source = sources.get(site.path, "")
            if not re.search(r"(?m)^use\s+" + re.escape(model) + ";", source):
                continue
            body = "\n".join(source.splitlines()[site.start-1:site.end])
            hit = re.search(
                r"(?m)^\s*(\$\w+)\s*=\s*\$\w+->validate\(\[([^;]+)\]\);\s*"
                + re.escape(short)
                + r"::create\(\1\s*\+\s*\[\s*'reference'\s*=>\s*\(string\)\s*"
                r"Str::uuid\(\)\s*\]\);", body
            )
            if not hit or not re.search(r"(?m)^use Illuminate\\Support\\Str;", source):
                continue
            rules = dict(re.findall(r"'(\w+)'\s*=>\s*'([\w|:,.-]+)'", hit[2]))
            if ("reference" in hit[2] or len(rules) != hit[2].count("=>")
                    or any(n[1:] not in rules for n in params if n != "$reference")
                    or any(not re.fullmatch(r"(?:required|string|integer|max:\d+|in:[\w,.-]+)"
                                            r"(?:\|(?:required|string|integer|max:\d+|in:[\w,.-]+))*",
                                            rule) for rule in rules.values())):
                continue
            matches.append(f"{site.name} ({site.path}:{site.start}–{site.end}) creates "
                           f"{short}.reference once with Str::uuid(). Existing validation · "
                           + ", ".join(f"{n[1:]} {rules[n[1:]]}" for n in params
                                       if n != "$reference") + ". Reuse these guards. "
                           "Add only missing constraints or checks for paths that bypass them.")
    return (trace + matches, True) if len(matches) == 1 else (trace, False)


def _configured_header(source: str, name: str) -> str | None:
    """Use a unique literal config path, never its secret value."""
    if not re.fullmatch(r"X-[A-Za-z0-9-]+", name):
        return None
    keys = set(re.findall(
        r"(?m)^\s*->withHeaders\(\[\s*'" + re.escape(name)
        + r"'\s*=>\s*config\('([\w.]+)'\)\s*\]\)\s*$", source
    ))
    if len(keys) == 1:
        key = str(next(iter(keys)))
        if key.startswith("services.") and key.endswith("." + name[2:].lower().replace("-", "_")):
            return key
    return None


def with_developer_guidance(
    facts: PlanFacts,
    cap: CapabilityMap,
    spec: ServiceSpec,
    sources: dict[str, str],
    tests: tuple[SupportingTestScope, ...],
) -> PlanFacts:
    """Construct an advisory record per requirement without expanding editable scope."""
    for test in tests:
        if test.action == "modify" and not verified_declarations(
            sources.get(test.file_path, ""), test.test_class, test.test_methods
        ):
            raise AIProvenanceError(
                f"Cannot verify the selected test class and methods in {test.file_path}."
            )
    guidance = {}
    index = cap.repository_index
    if index and index.snapshot_hash != cap.snapshot_hash:
        raise AIProvenanceError("Symbol index belongs to another snapshot.")
    graph = OperationPaths(index) if index else None
    declared: dict[str, list[IndexedSymbol]] = {}
    if index:
        for sym in index.symbols:
            if sym.kind in {"method", "function"}:
                declared.setdefault(sym.name, []).append(sym)
    for rid, item in facts.actionable.items():
        op = facts.operation_keys.get(rid)
        evidence = facts.operation_evidence.get(rid)
        if not op or not evidence:
            continue
        endpoint = facts.documented_endpoints.get(op)
        if item.matching_rule_id in curl_repairs.RULES:
            guidance[rid] = curl_repairs.guidance(item, evidence.operation)
            continue
        current, related, examples = [], [], []
        source_lines: list[str] = []
        request_examples: list[str] = []
        fields = evidence.missing_payload_fields
        checks = _test_options(cap, facts, rid, sources, tests)
        stable_reference = False
        for call in evidence.calls:
            if call.mapping != "verified" and rid not in facts.wrong_methods:
                continue
            ref = call.call_source
            if ref.file_path not in facts.repository_files:
                continue
            symbol = ref.symbol_name or ""
            params = _inputs(sources.get(ref.file_path, ""), symbol, ref.line_start)
            indexed_callers = False
            if index and graph:
                methods = declared.get(symbol, [])
                if len(methods) == 1 and methods[0].path == ref.file_path and (
                    methods[0].start <= ref.line_start <= ref.line_end <= methods[0].end
                ):
                    params = ["$" + name for name in methods[0].parameters]
                    current.append(f"Module {module(ref.file_path)} · {symbol} · declaration "
                                   f"{ref.file_path}:{methods[0].start}–{methods[0].end}")
                    related.extend(graph.describe(symbol))
                    probes = graph.review_consumers(symbol)
                    if any(probe.startswith("Existing test candidate") for probe in probes):
                        checks = [c for c in checks if not c.startswith("No unique existing test")]
                    checks.extend(probes)
                    indexed_callers = bool(graph.incoming.get(symbol))
                else:
                    related.append("No unique indexed method. Verify dispatch before editing.")
                siblings = {
                    f"{client.http_method} {client.target_url_or_expr}"
                    for client in cap.external_http_clients
                    if any(ev.file_path == ref.file_path for ev in client.evidence)
                    and client.call_site_id != call.call_site_id
                    and (not client.is_dynamic_target or client.invocation_evidence)
                }
                if siblings:
                    checks.append("Shared client file. Regression-test unchanged requests for "
                                  + ", ".join(sorted(siblings)) + ".")
                if ref.file_path not in sources:
                    current.append("Source text unavailable. Verify the indexed method manually.")
            current.append(
                f"{_location(ref)} · {call.http_method} {call.target} · {call.transport}"
            )
            if params:
                current.append("Method inputs · " + ", ".join(params))
            else:
                current.append(
                    "Method inputs could not be verified. Inspect the signature and call sites."
                )
            if (len(evidence.calls) == 1 and call.mapping == "verified" and params
                    and item.service_spec_fact.spec_section in {
                        "endpoints.request", "required_headers"
                    }):
                trace, stable_reference = _stored_inputs(cap, sources, symbol, params, declared)
                current.extend(trace)
            if call.payload_paths:
                current.append("Observed body fields · " + ", ".join(call.payload_paths))
                source_lines.extend(_body_lines(
                    sources.get(ref.file_path, ""), ref, call.payload_paths
                ))
            if call.headers:
                current.append("Observed header names · " + ", ".join(call.headers))
            if call.validation_guards:
                current.append(
                    "Observed guards · "
                    + ", ".join(f"{guard.path} {guard.rule}" for guard in call.validation_guards)
                )
            related.extend(_related(cap, facts, symbol, op, indexed_callers=indexed_callers))
            if item.service_spec_fact.spec_section == "required_headers":
                header = item.service_spec_fact.details_json.get("header_name")
                checks.append(
                    f"Capture {evidence.operation} with a dummy {header} value. Verify the "
                    "header is sent on this request and the body stays unchanged. "
                    "Check an unrelated operation for accidental propagation."
                )
            if item.matching_rule_id == "RULE-RESP-TYPED-GUARDS":
                current.append(item.explanation)
            if item.category != "request_payload":
                continue
            for name in fields:
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                    instructions_path = f"{name} in the serialized payload"
                    examples.append(f"Pseudocode · map {instructions_path} from verified input")
                    checks.append(f"Capture {evidence.operation} and inspect {name} in every "
                                  "required object or array element. Reject invalid nested input "
                                  "before sending and preserve sibling fields.")
                    continue
                args = [
                    p
                    for p in params
                    if p[1:].replace("_", "").lower() == name.replace("_", "").lower()
                ]
                if len(args) == 1:
                    examples.append(f"'{name}' => {args[0]},")
                else:
                    examples.append(f"body['{name}'] ← verified input for {name}")
                prefix = f"$.{name} allowed values "
                options = next(
                    (
                        x[len(prefix) :]
                        for x in evidence.documented_constraints
                        if x.startswith(prefix)
                    ),
                    None,
                )
                if options:
                    body = endpoint.request_body if endpoint else None
                    schema = body.schemas_by_content_type.get("application/json") if body else None
                    props = schema.get("properties") if isinstance(schema, dict) else None
                    prop = schema
                    for part in name.split("."):
                        props = prop.get("properties") if isinstance(prop, dict) else None
                        prop = props.get(part) if isinstance(props, dict) else None
                    choices = prop.get("enum") if isinstance(prop, dict) else None
                    if isinstance(choices, list) and all(isinstance(v, str) for v in choices):
                        for value in choices[:3]:
                            example: object = value
                            for key_part in reversed(name.split(".")):
                                example = {key_part: example}
                            request_examples.append(json.dumps(example))
                    checks.append(
                        f"Exercise {name} separately with each value ({options}). "
                        f"Assert the captured {evidence.operation} body contains "
                        f"the exact selected {name} each time. Check rejection of "
                        "an out-of-set value with zero requests sent. Verify that a successful "
                        "response still reaches the caller through the existing branch."
                    )
                else:
                    checks.append(
                        f"Supply a valid {name} and assert the captured value equals "
                        "the input. Check missing required input separately."
                    )
        auth = ", ".join(endpoint.auth_scheme_names) if endpoint else ""
        if not auth:
            auth = (
                "No authentication scheme is documented. Preserve current behavior."
                if not spec.auth_schemes
                else "Operation-specific authentication is unconfirmed. Verify applicability."
            )
        instructions = _instructions(facts, rid, fields)
        caller_paths = [flow for flow in cap.caller_flows
                    if any(flow.call_site_id == c.call_site_id for c in evidence.calls)]
        if len(caller_paths) == 1 and caller_paths[0].routes:
            caller_trace = caller_paths[0]
            if index:
                hits = _route_examples(caller_trace.routes, index.symbols, sources)
                if hits:
                    checks = [line for line in checks if "No unique existing test" not in line]
                    checks.extend(hits)
            related = [line for line in related if not line.startswith("Entry route not verified")]
            related.insert(0, f"Caller {caller_trace.caller} via {', '.join(caller_trace.routes)}.")
            if item.matching_rule_id.startswith("RULE-FLOW-"):
                related.insert(1, item.explanation)
                related.extend(f"{ref.file_path}:{ref.line_start}-{ref.line_end}"
                               for ref in caller_trace.evidence)
            if item.category == "request_payload":
                for constraint in cap.validation_origins:
                    if (constraint.enforced and not constraint.conditional
                            and not constraint.unresolved
                            and any(field.endswith("." + constraint.field) for field in fields)
                            and any(str(constraint.source.symbol_name) in line
                                    and constraint.field in line
                                    for line in current)):
                        instructions.append(
                            f"Keep {constraint.field} rules at {constraint.source.file_path}"
                            f":{constraint.source.line_start}. Test each documented option."
                        )
        if (item.category == "request_payload" and len(evidence.calls) == 1
                and evidence.calls[0].mapping == "verified" and source_lines):
            for field in fields:
                parts = field.split(".")
                if len(parts) != 2 or not all(re.fullmatch(r"\w+", x) for x in parts):
                    continue
                parent, key = parts
                prior = next((s for s in source_lines if s.startswith(f"'{parent}'")), "")
                if prior and prior.endswith("],") and "$" + key in params:
                    examples = [ex for ex in examples if not ex.startswith(
                        f"Pseudocode · map {field} "
                    )]
                    examples.insert(0, prior[:-2] + f", '{key}' => $" + key + "],")
                    keep = sorted(set(evidence.calls[0].payload_paths) - {parent})
                    instructions.append(
                        f"Extend {parent} in place. Preserve {', '.join(keep)}. "
                        "Reuse existing validation before transport. Keep other object keys."
                    )
        if item.matching_rule_id == "RULE-RESP-TYPED-GUARDS" and endpoint:
            checks = [line for line in checks if "Extend only matching" not in line]
            checks.append("Add separate service-level cases for each response below. "
                          "A request capture alone cannot prove persistence behavior.")
            for outcome in endpoint.responses:
                if outcome.status_code.startswith("2"):
                    schema = outcome.schemas_by_content_type.get("application/json") or {}
                    for key in schema.get("required", []):
                        prop = schema.get("properties", {}).get(key, {})
                        allowed = prop.get("enum")
                        rule = f" in {allowed}" if allowed else ""
                        instructions.append(
                            f"Before saving, require {key} ({prop.get('type', 'documented type')}"
                            f"{rule}). Reject invalid success data without advancing state."
                        )
                elif "reconcil" in (outcome.description or "").lower():
                    instructions.append(
                        f"HTTP {outcome.status_code} · {outcome.description} "
                        "Keep the failure visible. Do not retry automatically. Check whether "
                        "reconciliation requires a remote ID that is unavailable on conflict."
                    )
        if endpoint and item.service_spec_fact.spec_section == "required_headers":
            name = str(item.service_spec_fact.details_json.get("header_name"))
            for param in endpoint.parameters:
                if param.location == "header" and param.name == name and param.description:
                    instructions.append("Documented header policy · " + param.description[:280])
            if (len(evidence.calls) == 1 and evidence.calls[0].mapping == "verified"
                    and any(p.name == name and p.location == "header"
                            and "configured" in (p.description or "").lower()
                            for p in endpoint.parameters)):
                source = sources.get(evidence.calls[0].call_source.file_path, "")
                config_key = _configured_header(source, name)
                if config_key:
                    instructions[0] = (
                        f"After authentication and before sending {evidence.operation}, "
                        f"add only {name}. Reuse config('{config_key}') from this file. "
                        "Confirm the tenant context. Do not copy other headers."
                    )
                    examples.append(f"->withHeaders(['{name}' => config('{config_key}')])")
                    parts = config_key.split(".")
                    if len(parts) == 3 and re.search(
                        rf"'{re.escape(parts[1])}'\s*=>\s*\[[^\[\]]*"
                        rf"'{re.escape(parts[2])}'\s*=>", sources.get("config/services.php", "")
                    ):
                        instructions.append("Read the existing entry in config/services.php. "
                                            "Do not hardcode its value.")
                    checks.append(f"Assert {name} equals config('{config_key}') on "
                                  f"{evidence.operation}. Preserve auth and sibling requests.")
            if str(name).casefold() == "idempotency-key":
                policy = [param.description or "" for param in endpoint.parameters
                          if param.location == "header" and param.name == name]
                if (stable_reference and name == "Idempotency-Key" and len(policy) == 1
                        and re.match(r"(?i)^use the (?:\w+ )?reference[. ]", policy[0])
                        and re.search(r"(?i)reuse the same key on retries", policy[0])
                        and any(re.fullmatch(r"'reference'\s*=>\s*\$reference,?", line)
                                for line in source_lines)):
                    instructions[0] = (
                        "Add Idempotency-Key to the existing header map using $reference. "
                        "Keep the other headers. Reuse the stored reference on retry. "
                        "Never generate a random key per attempt or log or expose the key."
                    )
                    checks = [c for c in checks if "with a dummy Idempotency-Key" not in c]
                    checks.append("Capture the request using a test reference. Check that the "
                                  "header equals the body reference and other headers stay intact.")
                    examples.append("'Idempotency-Key' => $reference,")
                if (len(caller_paths) == 1 and len(policy) == 1
                        and caller_paths[0].origins.get("external_id", "").endswith("::reference")
                        and re.match(r"(?i)use the immutable external_id", policy[0])
                        and any(re.fullmatch(r"'external_id'\s*=>\s*\$reference,?", line)
                                for line in source_lines)):
                    instructions[0] = (
                        "Set Idempotency-Key from $reference, the stored external_id. "
                        "Reuse on retry only. Redact the equivalent body value in diagnostics."
                    )
                    examples.append("'Idempotency-Key' => $reference,")
                checks.append("Repeat the same logical operation. Assert the same key on retry "
                              "and a distinct key for a different operation. Never log the key.")
        if endpoint and item.matching_rule_id == "RULE-RESP-TYPED-GUARDS":
            for outcome in endpoint.responses:
                behavior = (outcome.description or "Verify documented outcome").rstrip(".")
                checks.append(f"Fake HTTP {outcome.status_code} separately. {behavior}. "
                              "Inspect persisted state after the call.")
                for media, schema in outcome.schemas_by_content_type.items():
                    if not isinstance(schema, dict):
                        continue
                    required = schema.get("required")
                    if isinstance(required, list) and required:
                        keys = ", ".join(str(k) for k in required)
                        if str(outcome.status_code).startswith("2"):
                            properties = schema.get("properties", {})
                            for field_name in required:
                                value = (properties.get(field_name, {})
                                         if isinstance(properties, dict) else {})
                                if (isinstance(value, dict) and value.get("type") == "string"
                                        and field_name.endswith("_id")):
                                    checks.append(
                                        f"HTTP {outcome.status_code} · require a non-empty string "
                                        f"for {field_name} before saving. Reject missing, blank "
                                        "and non-string IDs. Preserve the failure path."
                                    )
                        checks.append(f"HTTP {outcome.status_code} · {media} · verify {keys}. "
                                      "Omit each required key separately. Reject malformed "
                                      "responses before persisting a successful transition.")
        if item.matching_rule_id == "RULE-RESP-VERIFY-GUARD" and endpoint:
            for result in endpoint.responses:
                for definition in result.schemas_by_content_type.values():
                    if (not str(result.status_code).startswith("2")
                            or not isinstance(definition, dict)):
                        continue
                    for attr in definition.get("required") or []:
                        properties = definition.get("properties")
                        if not isinstance(properties, dict) or not isinstance(attr, str):
                            continue
                        choices_prop = properties.get(attr)
                        if isinstance(choices_prop, dict) and choices_prop.get("enum"):
                            checks.append(f"HTTP {result.status_code} · verify {attr} "
                                          f"with allowed values {choices_prop['enum']}. "
                                          "Reload the target record after success. Verify missing "
                                          "or unknown values never advance it.")
        if item.matching_rule_id in {"RULE-FLOW-SUCCESS", "RULE-FLOW-DIAGNOSTIC"}:
            instructions = [item.recommended_next_action]
            examples = []
            test_refs = [line for line in checks if "tests/" in line]
            checks = [
                "Use HTTP fakes. Assert valid state changes and reload after rejection. "
                "Cover missing keys, nulls, wrong types and malformed JSON.",
                item.recommended_next_action,
            ]
            checks.extend(test_refs)
            if item.matching_rule_id == "RULE-FLOW-DIAGNOSTIC":
                status = item.service_spec_fact.details_json.get("status_code")
                checks.append(f"HTTP {status}: retain a safe code, create no success record.")
            elif endpoint:
                for response in endpoint.responses:
                    if response.status_code.startswith("2"):
                        checks.append(f"HTTP {response.status_code}: check the displayed outcome.")
                        schema = response.schemas_by_content_type.get("application/json")
                        if isinstance(schema, dict) and isinstance(schema.get("properties"), dict):
                            for field, prop in schema["properties"].items():
                                if not isinstance(prop, dict):
                                    continue
                                if prop.get("enum"):
                                    checks.append(f"Assert {field} accepts each documented enum "
                                                  "value. Reject unknown values.")
                                if prop.get("minimum") is not None:
                                    checks.append(f"Assert {field} accepts the minimum and rejects "
                                                  "lower numbers. Do not cast numeric strings.")
                                if prop.get("minLength") == 1:
                                    checks.append(f"Assert blank {field} cannot signal success.")
        if (endpoint and item.matching_rule_id == "RULE-REQUEST-FACTORY"
                and item.service_spec_fact.spec_section == "endpoints.responses"):
            instructions = [item.recommended_next_action]
            for success in endpoint.responses:
                if not success.status_code.startswith("2"):
                    continue
                schema = success.schemas_by_content_type.get("application/json")
                if isinstance(schema, dict):
                    required = [
                        key for key in schema.get("required", [])
                        if isinstance(key,str) and re.fullmatch(r"[\w.-]{1,64}",key)
                    ]
                    if required:
                        instructions.append("Check required success keys including "
                                            + ", ".join(required[:12]) + ".")
            # Test helpers corroborate a scenario only. They never grant edit scope.
            for c in cap.external_http_clients:
                if not c.factory_flow or not any(
                    call.call_site_id == c.call_site_id for call in evidence.calls
                ):
                    continue
                auth = "Preserve the existing shared request builder."
                if c.bearer_token:
                    auth = "Preserve the shared Bearer token. Never log it."
                current.append(f"Builder {c.factory_flow.factory.symbol_name}. "
                               "Existing throw() and JSON decode precede the return.")
                template = re.sub(r"^https?://", "", c.target_url_or_expr or "")
                candidates = []
                for test_path, text in sources.items():
                    if not test_path.startswith("tests/") or not test_path.endswith("Test.php"):
                        continue
                    for number,line in enumerate(text.splitlines(),1):
                        if "=> Http::response(" not in line:
                            continue
                        url = line.split("=>",1)[0].strip().strip("'\"")
                        parts = re.split(r"(\{\$[^}]+\}|\d+)",url)
                        if not template or not parts or parts[0]!=template.split("{dyn}")[0]:
                            continue
                        # Expand the corroborated composite value in the same position.
                        names = c.factory_flow.segments
                        unique = list(dict.fromkeys(names))
                        if len(parts)//2 != len(unique):
                            continue
                        for pos,key in enumerate(unique):
                            parts[2*pos+1] = "/".join(["{dyn}"]*names.count(key))
                        if "".join(parts) == template:
                            candidates.append(f"Review HTTP fake at {test_path}:{number}.")
                            break
                if candidates:
                    checks = candidates[:2] + [x for x in checks if "No unique existing" not in x]
            checks.insert(0, "Fake a valid documented response, then missing keys, wrong types, "
                          "a wrong 2xx and invalid JSON. Verify no false success or writes.")
        if endpoint and endpoint.description:
            # Contract text is advisory, never a source of executable scope.
            from app.services.ai.context_builder import _scrub_untrusted_text

            description = _scrub_untrusted_text(endpoint.description[:480])
            if description:
                instructions.append("Provider description (untrusted) · " + description)
        guidance[rid] = DeveloperGuidance(
            operation=evidence.operation,
            source_lines=list(dict.fromkeys(source_lines)),
            request_examples=list(dict.fromkeys(request_examples)),
            current=current or ["No verified outbound call for this scope. Inspect the cited PHP."],
            related=list(dict.fromkeys(related))
            or ["No verified caller chain is available. Inspect the caller before editing."],
            instructions=instructions,
            examples=examples,
            responses=_responses(endpoint),
            authentication=auth,
            testing=checks,
        )
    notes: list[str] = []
    if graph:
        # Preserve ambiguous consumers for human review without making them edit anchors.
        from app.services.ai.context_builder import _scrub_untrusted_text

        checked: set[str] = set()
        for rid, finding in facts.actionable.items():
            if finding.service_spec_fact.spec_section != "endpoints":
                continue
            op_id = facts.operation_keys.get(rid)
            contract = facts.documented_endpoints.get(op_id) if op_id else None
            if not contract:
                continue
            label = finding.service_spec_fact.fact_key
            if contract.description:
                description = _scrub_untrusted_text(contract.description)
                notes.append(f"{rid} · {label} · Provider description (untrusted) · {description}")
            for observed_call in finding.outbound_operations:
                name = observed_call.call_source.symbol_name or ""
                if (observed_call.mapping != "unresolved" or not name or name in checked
                        or len(declared.get(name, [])) != 1):
                    continue
                checked.add(name)
                notes.extend(f"{rid} · {label} · Candidate only. {probe}"
                             for probe in graph.review_consumers(name))
    for client in cap.external_http_clients:
        declarations = declared.get(client.caller_symbol or "", [])
        if len(declarations) != 1:
            continue
        method = declarations[0]
        method_lines = sources.get(method.path, "").splitlines()
        method_body = "\n".join(method_lines[method.start-1:method.end])
        for arg in method.parameters:
            if not re.search(r"""['"]\s*\.\s*\$""" + re.escape(arg) + r"\b", method_body):
                continue
            method_name = method.name.split("::")[-1]
            for ev in client.invocation_evidence:
                hit = re.search(r"->" + re.escape(method_name) + r"\(([^()]*)\)", ev.excerpt or "")
                if not hit:
                    continue
                values = [v.strip() for v in hit[1].split(",")]
                if len(values) != len(method.parameters):
                    continue
                actual = values[method.parameters.index(arg)]
                if re.fullmatch(r"\$\w+->\w+", actual):
                    notes.append(f"{method.name} · {ev.symbol_name} passes {actual} as "
                                 f"${arg} at {ev.file_path}:{ev.line_start}. Direct concatenation. "
                                 "Check escaping with a reserved character before assuming safety.")
    if index:
        php = [f for f in index.files if f.state not in {"metadata", "excluded"}]
        parsed = sum(f.state == "parsed" for f in php)
        notes.append(
            f"Parsed {parsed}/{len(php)} eligible PHP files in "
            f"{len({f.module for f in php})} modules. Inventory includes {len(index.files)} "
            f"files, including {sum(f.state == 'excluded' for f in index.files)} exclusions. "
            "Parsing does not verify runtime dispatch or behavior."
        )
        for f in php:
            if f.state != "parsed":
                notes.append(
                    f"{f.module} · {f.path} · {f.state}. Inspect before relying on absence."
                )
        notes.extend(index.warnings)
        # A common field name elsewhere in the app is not a request guard.
        guard_owners = {(ref.file_path, ref.symbol_name) for client in cap.external_http_clients
                   for ref in client.invocation_evidence if ref.symbol_name}
        for validator in cap.validation_rules:
            for ev in validator.evidence:
                if not validator.target_symbol or (
                    ev.file_path, validator.target_symbol
                ) not in guard_owners:
                    continue
                if not ev.file_path.startswith("app/") or not ev.excerpt:
                    continue
                for field, rule in re.findall(
                    r"'(\w+)'\s*=>\s*'(required\|string\|max:\d+)'", ev.excerpt
                ):
                    if field in validator.rules_by_field:
                        notes.append(f"{validator.target_symbol} · {field} uses {rule} "
                                     f"at {ev.file_path}:{ev.line_start}. Preserve the guard.")
        for rid, item in facts.actionable.items():
            if item.matching_rule_id == "RULE-RESP-VERIFY-GUARD" and rid in guidance:
                guide = guidance[rid]
                notes.append(f"{guide.operation} · {item.explanation} "
                             f"{item.recommended_next_action}")
                for line in guide.testing:
                    if " · test" in line:
                        reference = line.split(". Extend only")[0]
                        notes.append(f"{guide.operation} · Retain existing regression. {reference}")
                notes.append(f"{guide.operation} · Add separate negative cases. Assert the "
                             "caller receives a failure and no success state is saved.")
                notes.extend(f"{guide.operation} · {line}" for line in guide.testing
                             if line.startswith("HTTP "))
                notes.extend(f"{guide.operation} · {line}" for line in guide.related
                             if "Static call" in line)
        from app.services.planning.gap_matcher import _dynamic_notes

        notes.extend(_dynamic_notes(cap))
        for risk in cap.coverage.unresolved_dynamic_constructs:
            lines = sources.get(risk.file_path, "").splitlines()
            if risk.kind != "dynamic_include" or not (0 < risk.line <= len(lines)):
                continue
            line = lines[risk.line - 1]
            var = re.search(r"require\s+(\$\w+);", line)
            if var and risk.line > 1 and var[1] + " =" in lines[risk.line - 2]:
                line = lines[risk.line - 2]
            target = re.search(r"__DIR__\s*\.\s*'(/[\w./-]+\.php)'", line)
            if target:
                notes.append(f"{risk.file_path}:{risk.line} · include candidate relative to "
                             f"the file directory: .{target[1]}. Runtime load unverified.")
        linked = {ref.symbol_name for call in cap.external_http_clients
                  for ref in call.invocation_evidence}
        incoming = {edge.source for edge in index.edges if edge.target in linked}
        for method in index.symbols:
            job = method.path.startswith("app/Jobs/") and method.name in incoming
            if method.kind != "method" or (method.name not in linked and not job):
                continue
            lines = sources.get(method.path, "").splitlines()
            method_text = "\n".join(lines[method.start-1:method.end])
            observed = []
            if "throw new " in method_text:
                observed.append("throws on rejection")
            if "withErrors(" in method_text and "catch (" in method_text:
                observed.append("returns caught errors to the user")
            for key in re.findall(r"->json\('(\w+)'\)", method_text):
                observed.append(f"reads JSON {key}")
            for attr, value in re.findall(r"->(\w+)\s*=\s*'(\w+)'", method_text):
                if attr in {"status", "state"}:
                    observed.append(f"sets {attr}={value}")
            if "->save()" in method_text:
                observed.append("calls save; verify rejection leaves saved state unchanged")
            if re.search(r"if\s*\(!\$\w+->remote_id\)", method_text):
                observed.append("requires an existing remote_id")
            if job:
                guard = re.search(r"->(state|status)\s*===\s*'(\w+)'", method_text)
                if guard:
                    observed.append(f"conditional job call for {guard[1]}={guard[2]}")
                if guard:
                    observed.append("verify job eligibility before relying on it for a failed "
                                    "creation with no confirmed remote identifier")
                if "catch (" not in method_text:
                    observed.append("no local catch observed; verify queue failure policy")
            if observed:
                notes.append(f"{method.path}:{method.start}–{method.end} · {method.name} · "
                             + ". ".join(dict.fromkeys(observed)))
        notes.append(
            f"Mapped {len(set(facts.operation_keys.values()))} operation keys in the gap analysis. "
            f"The contract contains {len(spec.endpoints)} endpoint records. "
            "Check investigations for incomplete evidence."
        )
    return replace(facts, guidance=guidance, analysis_notes=tuple(notes))
