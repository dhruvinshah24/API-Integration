"""Project source evidence onto an exact operation without granting edit scope."""

import re
from typing import Any
from urllib.parse import urlsplit

from app.schemas.capability_map import CapabilityMap, RequestSlot
from app.schemas.documentation import EndpointSpec, ParameterSpec, ServiceSpec
from app.schemas.planning import GapItem
from app.services.analysis.request_lineage import absolute
from app.services.planning.requirement_extractor import CanonicalRequirement


def destination(url: str) -> tuple[str, str, int, str] | None:
    if not absolute(url):
        return None
    u = urlsplit(url)
    return u.scheme, u.hostname or "", u.port or (443 if u.scheme == "https" else 80), u.path


def servers(spec: ServiceSpec, ep: EndpointSpec) -> list[str]:
    urls = ep.server_urls or [b.url for b in spec.base_urls]
    return [u for u in urls if absolute(u)]


def scoped(spec: ServiceSpec) -> ServiceSpec:
    if spec.endpoints and all(servers(spec, e) for e in spec.endpoints):
        return spec.model_copy(
            update={"unknown_fields": [x for x in spec.unknown_fields if x != "base_urls"]}
        )
    return spec


def condition(description: str | None, *, strict: bool = True) -> str:
    if not description:
        return ""
    if re.fullmatch(
        r"\s*(?:only required for commercial subscriptions|"
        r"required only for commercial (?:use|subscriptions))\.?\s*",
        description,
        re.I,
    ):
        return "Required only for commercial subscriptions. Verify tier."
    if re.search(r"\b(?:required (?:if|for|when)|conditional|only required)\b", description, re.I):
        return "Conditional language in documentation. Confirm applicability with the provider."
    if strict and re.search(
        r"\b(?:need(?:s|ed)?|requir(?:e|es|ing|ement)|compulsory|mandatory|"
        r"must|necessary|obligatory|prerequisite|unless|only (?:for|when|if)|"
        r"depends? on|cannot .{0,40} without|restricted to)\b",
        description,
        re.I,
    ):
        return "Possible condition or exception. Verify applicability before omitting this input."
    return ""


def _limit(schema: dict[str, Any], name: str, size: int) -> str:
    for prefix in ("min", "max"):
        key = prefix + name
        if key not in schema:
            continue
        limit = schema[key]
        if type(limit) is not int or limit < 0:
            return f"Check the documented {key} constraint."
        if (size < limit if prefix == "min" else size > limit):
            return f"Static value conflicts with {key}={limit} (observed {size})."
    return ""


def binding_limit(slot: RequestSlot, param: ParameterSpec) -> str:
    schema = param.schema_def
    if schema.get("type") == "array":
        issue = _limit(schema, "Items", len(slot.values))
        if issue:
            return issue
        if schema.get("uniqueItems") and len(set(slot.values)) != len(slot.values):
            return "Static list conflicts with uniqueItems."
        child = schema.get("items")
        if not isinstance(child, dict):
            return "Verify the item schema before accepting this binding."
        schema = child
    if schema.get("type") == "string":
        for value in slot.values:
            issue = _limit(schema, "Length", len(value))
            if issue:
                return issue
    if any(k in schema for k in ("pattern", "oneOf", "allOf", "anyOf", "$ref", "not",
                                   "multipleOf", "exclusiveMinimum", "exclusiveMaximum",
                                   "format", "const")):
        return "Additional schema constraints require verification."
    return ""


def mapped(slot: RequestSlot, param: ParameterSpec, *, strict: bool = True) -> bool:
    """Prove a static binding only, never validation of every runtime input."""
    if slot.conditional or not slot.evidence or not slot.values:
        return False
    if strict and binding_limit(slot, param):
        return False
    schema = param.schema_def
    kind = schema.get("type")
    if any(k in schema for k in ("oneOf", "anyOf", "allOf", "$ref", "pattern", "not")):
        return False
    if kind == "array":
        child = schema.get("items")
        if (
            not param.form_csv
            or slot.transform != "comma-joined list"
            or not isinstance(child, dict)
            or child.get("type") != "string"
        ):
            return False
        return (
            all(v and "," not in v and v in child.get("enum", slot.values) for v in slot.values)
            if isinstance(child.get("enum", []), list)
            else False
        )
    if not slot.config_key or len(slot.values) != 1:
        return False
    value = slot.values[0]
    if "enum" in schema and (not isinstance(schema["enum"], list) or value not in schema["enum"]):
        return False
    cast = slot.transform.split(" cast")[0]
    if " cast" not in slot.transform:
        return False
    if cast == "string" and kind == "string":
        return bool(value) and not schema.get("format")
    if cast not in {"float", "int"} or kind not in {"integer", "number", "string"}:
        return False
    if kind == "string" and (schema.get("format") or "enum" in schema):
        return False
    if kind == "integer" and cast != "int":
        return False
    if not re.fullmatch(r"-?\d+" if cast == "int" else r"-?\d+(?:\.\d+)?", value):
        return False
    lo, hi = schema.get("minimum", float("-inf")), schema.get("maximum", float("inf"))
    return (
        isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and lo <= float(value) <= hi
    )


def project(
    spec: ServiceSpec,
    cap: CapabilityMap,
    requirements: list[CanonicalRequirement],
    items: list[GapItem],
    *,
    classify: bool = False,
    strict: bool = True,
) -> None:
    for req, item in zip(requirements, items, strict=True):
        if (
            req.related_conflicts
            or req.metadata.get("ambiguous_sources")
            or item.matching_rule_id
            in {"RULE-RESERVED-ORIGIN", "RULE-SOURCE-DISAGREEMENT", "RULE-PROVIDER-INCOMPLETE"}
        ):
            continue
        ops = [
            e
            for e in spec.endpoints
            if req.fact_ref.fact_key == f"{e.method.upper()} {e.path}"
            or req.fact_ref.fact_key.startswith(f"{e.method.upper()} {e.path} ")
        ]
        if len(ops) != 1:
            continue
        ep = ops[0]
        bases = servers(spec, ep)
        targets = {destination(u.rstrip("/") + "/" + ep.path.lstrip("/")) for u in bases}
        traces = [
            c.request_trace
            for c in cap.external_http_clients
            if c.request_trace
            and c.request_trace.site == c.call_site_id
            and c.request_trace.method == ep.method.upper()
            and destination(c.request_trace.url) is not None
            and destination(c.request_trace.url) in targets
            and c.request_trace.digest == c.request_trace.compute_digest()
        ]
        qualifier = ""
        name = None
        if item.category == "endpoint" and bases:
            note = "Declared servers for this operation: " + ", ".join(bases)
            item.uncertainty_notes.append(note)
        if item.category == "request_parameter":
            name = req.metadata.get("name")
            location = req.metadata.get("location")
            param = next(
                (p for p in ep.parameters if p.name == name and p.location == location), None
            )
            if not param:
                continue
            qualifier = condition(param.description, strict=strict)
            if qualifier:
                item.uncertainty_notes.append(qualifier)
                item.requirement_description += " (structural flag). " + qualifier
                item.service_spec_fact.summary = item.requirement_description
                if strict and item.status in {"missing", "undetermined", "requires_investigation"}:
                    item.status = "requires_investigation"
                    item.matching_rule_id = "RULE-CONDITIONAL-INPUT"
                    item.explanation = qualifier
                    item.recommended_next_action = (
                        f"Confirm when {name} applies to {ep.method} {ep.path} "
                        "before adding or omitting it."
                    )
            if location != "query":
                continue
        if len(traces) != 1:
            if len(traces) > 1:
                item.uncertainty_notes.append(
                    "Several candidate calls. Review each request separately."
                )
            continue
        trace = traces[0]
        source = next(c for c in cap.external_http_clients if c.request_trace is trace)
        # The claim is limited to the actual outbound call, including gated callers.
        static = bool(
            classify
            and item.doc_evidence
            and trace.evidence
            and source.client_library == "laravel_http"
            and source.http_method == trace.method
            and source.transport_proof
            and source.transport_proof.entries
            and source.invocation_evidence
            and source.callable_reachability not in {"unverified_entry", "unverified_private"}
            and not re.search(
                r"(^|/)(tests?|fixtures?|mocks?|stubs?)/", trace.evidence[0].file_path, re.I
            )
            and not (urlsplit(trace.url).hostname or "").endswith(
                (".invalid", ".test", ".localhost")
            )
        )
        preserve = False
        if item.status not in {"requires_investigation", "undetermined", "missing"}:
            continue
        if item.category == "endpoint":
            preserve = static
            evidence = trace.evidence
            text = (
                f"Existing {trace.method} call targets {trace.url}"
                + (" by configuration default" if trace.configured else "")
                + "."
            )
            action = "Reuse the existing client. Check dispatch conditions and the deployed server."
        elif item.category == "request_parameter":
            if param is None:
                continue
            slots = [x for x in trace.slots if x.location == "query" and x.name == name]
            if len(slots) != 1:
                if qualifier:
                    item.explanation = qualifier
                    item.recommended_next_action = (
                        "Verify the documented condition before changing the request."
                    )
                elif not param.required:
                    if (
                        classify
                        and not slots
                        and param.confidence == "documented"
                        and param.evidence
                        and all(ev.format.startswith("openapi") for ev in param.evidence)
                        and not re.search(
                            r"required|mandatory|must|depends|only if|unless",
                            param.description or "",
                            re.I,
                        )
                    ):
                        item.status = "optional_unselected"
                        item.confidence = "documented"
                        item.matching_rule_id = "RULE-OPTIONAL-QUERY"
                        item.risk_level = "low"
                        item.risk_or_impact = (
                            "No contractual obligation established for this option."
                        )
                        item.service_spec_fact.details_json["request_digest"] = trace.digest
                    item.explanation = (
                        "Optional query parameter. No binding established on the selected call."
                    )
                    item.recommended_next_action = (
                        "Leave out unless the business use case requires it."
                    )
                continue
            slot = slots[0]
            preserve = static and not qualifier and mapped(slot, param, strict=strict)
            evidence = slot.evidence + trace.evidence
            text = f"Existing query argument {slot.name} via {slot.transform}."
            if slot.config_key:
                text += f" Configuration key {slot.config_key}."
            if slot.values:
                text += (
                    (" Declared default " if slot.config_key else " Ordered values ")
                    + ", ".join(slot.values)
                    + "."
                )
                schema = param.schema_def
                choices = (
                    (schema.get("items") or {}).get("enum")
                    if isinstance(schema.get("items"), dict)
                    else schema.get("enum")
                )
                if isinstance(choices, list) and choices:
                    text += (
                        " Values match the documented enum."
                        if all(v in choices for v in slot.values)
                        else " Check values outside the documented enum."
                    )
            lower = param.schema_def.get("minimum")
            upper = param.schema_def.get("maximum")
            if isinstance(lower, (int, float)) and isinstance(upper, (int, float)):
                text += f" Contract range {lower}–{upper}. Check all input paths."
            if slot.environment_override:
                text += " Environment override possible."
            if slot.conditional:
                text += " Presence or value varies by path."
            if qualifier:
                text += " " + qualifier
            action = "Preserve this mapping. Verify serialization and bounds."
            if slot.transform == "comma-joined list":
                action = "Verify comma serialization against the documented array encoding."
            if strict and (issue := binding_limit(slot, param)):
                text += " " + issue
                action = issue + " Check the configured default and runtime overrides."
        elif item.category in {"response_handling", "error_handling"} and trace.observations:
            evidence = trace.evidence
            if item.category == "response_handling":
                text = " ".join(trace.observations)
                action = "Reuse verified behavior. Test malformed and partial results."
            else:
                schema = req.metadata.get("schema") or item.service_spec_fact.details_json.get(
                    "schema", {}
                )
                if not isinstance(schema, dict) or not isinstance(schema.get("properties"), dict):
                    continue
                names = list(schema["properties"])
                text = (
                    "Documented error properties: "
                    + ", ".join(names)
                    + ". Required: "
                    + (", ".join(schema.get("required") or []) or "none declared")
                    + ". Status-specific PHP body parsing is unverified."
                )
                action = (
                    "Check error propagation with a local fixture before proposing parsing changes."
                )
        else:
            continue
        item.status = "requires_investigation"
        if preserve:
            if item.category == "endpoint" and not item.outbound_operations and all(
                ref.match_signals == ["name_similarity_only_unverified"]
                for ref in item.matched_capabilities
            ):
                item.matched_capabilities.clear()
                item.code_evidence.clear()
                evidence = [*trace.evidence, *source.invocation_evidence]
            item.status = "already_implemented"
            item.uncertainty_notes = [
                n
                for n in item.uncertainty_notes
                if not n.startswith("Matched only by controller/service class name")
            ]
            item.risk_or_impact = "Static binding. Runtime values may differ."
            text += " Static binding only. Dispatch may be conditional."
            if item.category == "request_parameter":
                action = "Preserve the binding. Test serialization and runtime overrides."
        item.confidence = "inferred"
        item.matching_rule_id = "RULE-REQUEST-TRACE"
        item.explanation = text
        item.recommended_next_action = action
        item.service_spec_fact.details_json["request_digest"] = trace.digest
        for ev in evidence:
            if ev not in item.code_evidence:
                item.code_evidence.append(ev)
        item.uncertainty_notes.append("Static evidence only. Runtime delivery remains unverified.")
