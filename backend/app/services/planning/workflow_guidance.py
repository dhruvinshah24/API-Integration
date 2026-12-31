"""Advisory, local-only Laravel evidence for new integrations. No patch scope."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import replace
from typing import Any

from app.core.logging import redact_string
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.services.planning.laravel_design import LaravelDesign, _clean

_FIELD = re.compile(r"[A-Za-z_]\w{0,63}", re.ASCII)


def _leaves(node: dict[str, Any], prefix: str = "", depth: int = 0) -> dict[str, dict[str, Any]]:
    if depth > 12:
        return {}
    children = node.get("properties")
    if isinstance(children, dict):
        result = {}
        for key, child in children.items():
            if _FIELD.fullmatch(key) and isinstance(child, dict):
                result.update(_leaves(child, f"{prefix}.{key}".strip("."), depth + 1))
        return result
    if isinstance(node.get("items"), dict):
        return _leaves(node["items"], prefix + "[]", depth + 1)
    return {prefix: node} if prefix else {}


def _candidates(cap: CapabilityMap, sources: dict[str, str]) -> dict[str, set[str]]:
    """Keep competing model fields separate. Never map a secret by name."""
    result: dict[str, set[str]] = defaultdict(set)
    for model in cap.persistence_models:
        for ev in model.evidence:
            if not ev.symbol_name or ev.file_path not in sources:
                continue
            if not any(
                f.path == ev.file_path and f.role == "model"
                for f in (cap.repository_index.files if cap.repository_index else [])
            ):
                continue
            for field in model.columns_or_fields:
                if (
                    _FIELD.fullmatch(field)
                    and not re.search("secret|password|token|key", field, re.I)
                    and re.search(r"""['"]""" + field + r"""['"]""", sources[ev.file_path])
                ):
                    result[field].add(
                        f"{model.entity_name}.{field} ({ev.file_path}:{ev.line_start})"
                    )
    return result


def _mapping(
    fields: dict[str, dict[str, Any]],
    candidates: dict[str, set[str]],
    enums: dict[str, set[str]],
    inline: bool,
) -> list[str]:
    actions = []
    for target, schema in fields.items():
        key = target.split(".")[-1]
        if re.search("password|token|secret|key", key, re.I):
            continue
        options = {key}
        condition = str(schema.get("x-postman-condition", ""))
        if condition.startswith("one of "):
            values = set(condition[7:].split(", "))
        else:
            values = set(map(str, schema.get("enum") or []))
        if values:
            options.update(field for field, rule in enums.items() if rule == values)
        detail = "compare types and business meaning"
        if key.endswith("_date"):
            options.add("period_" + key.removesuffix("_date"))
        if key == "external_id":
            options.add("reference")
            detail = "optional correlation only. No provider deduplication guarantee"
        if "[]" in target and key == "name" and inline:
            options.add("filename")
        if schema.get("x-postman-data-uri-prefix") == "data:application/pdf;base64,":
            options.update({"content", "bytes", "pdf_bytes"})
            detail = (
                "encode raw PDF bytes exactly once with the data:application/pdf;base64, prefix"
            )
        if condition.startswith("mandatory if "):
            discriminator = condition.partition(" = ")[2]
            clues = sorted(k for k, choices in enums.items() if discriminator in choices)
            actions.append(
                _clean(
                    f"Hold {target} until the provider confirms {condition}. "
                    f"Local discriminator candidates {', '.join(clues) or 'unverified'}. "
                    "Never infer the amount from a requested limit."
                )
            )
            continue
        matches = sorted({item for option in options for item in candidates.get(option, ())})
        if len(matches) == 1:
            actions.append(_clean(f"Proposed mapping · {matches[0]} → {target} · {detail}."))
        elif len(matches) > 1:
            actions.append(_clean(f"Confirm source of {target} among {', '.join(matches[:3])}."))
    return actions


def _submission_scope(
    collections: list[tuple[str, str]], candidates: dict[str, set[str]], actions: list[str]
) -> str:
    # Require a single parent relation to the proposed inline file source.
    owners = [
        (name, child) for name, child in collections
        if any(
            value.startswith(child + ".") and any(
                value in line and "data:application/pdf;base64," in line for line in actions
            )
            for field in ("content", "bytes", "pdf_bytes")
            for value in candidates.get(field, ())
        )
    ]
    if len(owners) != 1:
        return "the specific application record ID and its immutable approved input-set version"
    name, child = owners[0]
    parent = name.partition("::")[0].rsplit("\\", 1)[-1]
    return (
        f"the {parent} ID plus the approved {child.lower()}-set version "
        f"from {name}. Derive the version from a canonical sorted list of document IDs "
        "and content digests so reordering alone preserves the key"
    )


def ground(
    design: LaravelDesign, cap: CapabilityMap, spec: ServiceSpec,
    sources: dict[str, str], goal: str,
    *, historical: bool = False,
) -> LaravelDesign:
    """Only expose names, locations and bounded facts. No source lines or sample values."""
    design = replace(design, objective=" ".join(redact_string(goal).split()))
    idx = cap.repository_index
    if not idx or not sources or cap.framework_detection.primary_framework != "laravel":
        return design
    roles = {f.path: f.role for f in idx.files if f.state == "parsed"}
    notes: list[str] = []
    checks: list[str] = []
    enums: dict[str, set[str]] = {}
    methods = {s.name: s for s in idx.symbols if s.kind == "method" and s.path in sources}
    lines = {p: s.splitlines() for p, s in sources.items()}
    routes = defaultdict(list)
    for route in cap.routes:
        if route.handler_symbol and route.evidence:
            routes[route.handler_symbol].append(route)
    for edge in idx.edges:
        if edge.kind != "typed_call" or edge.target not in methods or edge.source not in methods:
            continue
        service = methods[edge.target]
        if roles.get(service.path) != "service" or roles.get(edge.path) != "controller":
            continue
        for route in routes[edge.source][:4]:
            ev = route.evidence[0]
            notes.append(
                _clean(
                    f"Static path · {route.method} {route.path} ({ev.file_path}:{ev.line_start}) "
                    f"→ {edge.source} ({edge.path}:{edge.line}) "
                    f"→ {edge.target} ({service.path}:{service.start})."
                )
            )
    collections: list[tuple[str, str]] = []
    for name, method in methods.items():
        body = "\n".join(lines[method.path][method.start - 1 : method.end])
        ref = f"{name} ({method.path}:{method.start})"
        role = roles.get(method.path)
        if role == "request" and name.endswith("::rules"):
            fields = re.findall(r"""^\s*['"](\w+)['"]\s*=>""", body, re.M)
            for field, values in re.findall(
                r"""^\s*['"](\w+)['"]\s*=>[^\n]*?['"]in:([A-Z0-9_,.-]+)['"]""", body, re.M
            ):
                enums.setdefault(field, set()).update(values.split(","))
            if fields:
                notes.append(
                    _clean(
                        f"Reuse applicable validation in {ref} · {', '.join(fields)}. "
                        "Verify any stricter provider constraints separately."
                    )
                )
        if role == "model":
            for target in re.findall(r"return\s+\$this->hasMany\((\w+)::class", body):
                collections.append((name, target))
                notes.append(
                    _clean(
                        f"Parent collection · {ref} → {target}. Load through the authorized parent."
                    )
                )
        if role == "controller" and re.search(r"session\(\)->(?:put|set)\(", body):
            notes.append(
                _clean(
                    f"Review session mutation at {ref}. A selectable session role alone "
                    "cannot establish authenticated reviewer access."
                )
            )
        if role == "test" and "assertSessionHasErrors(" in body:
            checks.append(_clean(f"Keep existing validation regression {ref} passing."))
        if role == "test" and re.search(r"\bHttp::assertNothingSent\(", body):
            checks.append(
                _clean(f"Preserve {ref}. The existing flow must still issue zero HTTP requests.")
            )
        if role == "service" and "DB::transaction(" in body:
            notes.append(
                _clean(f"Transaction · {ref}. Keep remote calls outside the local transaction.")
            )
            for n, line in enumerate(
                lines[method.path][method.start - 1 : method.end], method.start
            ):
                if re.search(r"^\s*if\s*\(", line) and "->exists()" in line:
                    guards = re.findall(r"\$\w+->(\w+)", line)
                    if guards:
                        notes.append(
                            _clean(
                                f"Recheck the local guard in {method.path}:{n} "
                                f"({', '.join(guards)}) before provider dispatch."
                            )
                        )
                shift = re.match(
                    r"""^\s*\$\w+->(stage|status|state)\s*=\s*\$\w+\s*===\s*['"](\w+)['"]\s*\?\s*['"](\w+)['"]\s*:\s*['"](\w+)['"]""",
                    line,
                )
                if shift:
                    notes.append(
                        _clean(
                            f"Local {shift[1]} at {method.path}:{n} · {shift[2]} selects "
                            f"{shift[3]}, the other branch selects {shift[4]}. "
                            "Neither proves external success."
                        )
                    )
    sections = list(design.sections)
    first = sections[0]
    sections[0] = replace(first, checks=(*first.checks, *checks[:8]))
    candidates = _candidates(cap, sources)
    endpoints = {f"{ep.method.upper()} {ep.path}": ep for ep in spec.endpoints}
    for i, section in enumerate(sections):
        op = section.title.partition(" · ")[2]
        ep = endpoints.get(op)
        if not ep or not section.title.startswith("Implement · "):
            continue
        actions, tests = list(section.actions), list(section.checks)
        if ep.request_body:
            for schema in ep.request_body.schemas_by_content_type.values():
                leaves = _leaves(schema)
                pdf = any(
                    v.get("x-postman-data-uri-prefix") == "data:application/pdf;base64,"
                    for v in leaves.values()
                )
                actions.extend(_mapping(leaves, candidates, enums, pdf)[:48])
                if pdf:
                    tests.append(
                        "Decode each inline PDF and compare to the authorized stored bytes. "
                        "Exercise multiple documents and the total serialized size boundary."
                    )
                    if re.search(r"\binline\b.{0,32}\bonly\b", goal, re.I):
                        actions.append(
                            "Inline PDF only. Never fall back to URLs for oversized files."
                        )
        if ep.method.upper() == "POST" and re.search(
            r"\b(submi\w+|creat\w+|book\w*|duplicate\w*|handoff)\b", goal, re.I
        ):
            actions.append(
                "Proposed submission record · owner key, unique local attempt, state, "
                "verified remote reference, timestamps and safe error code. Atomically "
                "claim the authorized record before dispatch. Persist the result separately "
                "and show only the reference or safe failure. Retain local event history."
            )
            if historical:
                actions.append(
                    "Concurrency · block a second pending or successful submission for the same "
                    "business identity. Treat lost replies and local save failure after dispatch "
                    "as unknown. Require reconciliation before another write."
                )
            else:
                scope = _submission_scope(collections, candidates, actions)
                actions.extend([
                    f"Local idempotency · scope each operation to {scope}. Keep distinct "
                    "applications from the same business independent. Never use the business "
                    "identity, a click ID or a fresh retry ID as the uniqueness key.",
                    "Freeze the approved inputs. Enforce one atomic database claim per key "
                    "before dispatch. Concurrent clicks and retries reuse that key. For a "
                    "pending or successful claim return its state without another write.",
                    "Treat timeouts, lost replies and save failures after dispatch as unknown. "
                    "Block replay until reconciled. A genuinely revised, separately approved "
                    "version can have a new key. Never rotate versions to bypass an unknown "
                    "outcome. This local safeguard does not establish provider idempotency.",
                ])
                tests.append(
                    "Two applications for the same business can each submit once. Race two "
                    "requests for one version and assert one write. Simulate a lost response "
                    "and verify retry stays blocked pending reconciliation."
                )
            tests.append(
                "Exercise simultaneous submissions, missing prerequisites, unauthorized direct "
                "requests and return/resubmission. Assert at most one outbound write and no "
                "sensitive content in logs or audit history."
            )
            if re.search(r"\bconsent\b", goal, re.I) and re.search(r"\breviewer\b", goal, re.I):
                actions.append(
                    "Require a separate reviewer action after internal approval. Recheck "
                    "consent, ownership and the approved state on the server before login. "
                    "Keep intake and return transitions independent."
                )
                tests.append(
                    "No requests for missing consent, earlier stages or unauthorized roles."
                )
        sections[i] = replace(section, actions=tuple(actions), checks=tuple(tests))
    evidence = [s for s in design.evidence if not s.startswith("Possible owner:")]
    return replace(
        design, evidence=tuple([*evidence, *dict.fromkeys(notes[:40])]), sections=tuple(sections)
    )
