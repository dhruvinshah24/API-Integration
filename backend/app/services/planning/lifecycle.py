"""Contract checks over a single verified upstream call and its typed consumer."""

from typing import Any

from app.schemas.capability_map import CallerFlow, CapabilityMap
from app.schemas.documentation import EndpointSpec
from app.schemas.planning import GapItem, MatchedCapabilityRef
from app.services.planning.provenance_validator import IndexedCapabilities


def protects(flow: CallerFlow, schema: dict[str, Any]) -> bool:
    props = schema.get("properties")
    required = schema.get("required")
    if (
        not isinstance(props, dict)
        or not isinstance(required, list)
        or not required
        or set(schema) - {"properties", "required", "type", "description"}
        or schema.get("type") != "object"
        or not all(isinstance(k, str) for k in required)
        or set(required) != set(props)
    ):
        return False
    for k, s in props.items():
        rule = flow.inputs.get(k)
        if (
            not rule
            or rule.conditional
            or not rule.enforced
            or rule.unresolved
            or "required" not in rule.rules
            or not isinstance(s, dict)
        ):
            return False
        if s.get("type") == "integer":
            if (
                set(s) - {"type", "minimum", "maximum", "description"}
                or "integer" not in rule.rules
            ):
                return False
            for keyword, label in (("minimum", "min"), ("maximum", "max")):
                if keyword in s and f"{label}:{s[keyword]}" not in rule.rules:
                    return False
        elif s.get("type") == "string":
            if set(s) - {"type", "enum", "description"}:
                return False
            choices = s.get("enum")
            if not isinstance(choices, list) or not all(isinstance(c, str) for c in choices):
                return False
            if not any(
                x.startswith("in:") and set(x[3:].split(",")) == set(choices) for x in rule.rules
            ):
                return False
        else:
            return False
    return True


def qualify(
    item: GapItem,
    ep: EndpointSpec | None,
    cap: CapabilityMap,
    idx: IndexedCapabilities,
    description: str,
) -> None:
    if not ep or len(item.outbound_operations) != 1:
        return
    call = item.outbound_operations[0]
    if call.mapping != "verified" or call.http_method != ep.method.upper():
        return
    flows = [x for x in cap.caller_flows if x.call_site_id == call.call_site_id]
    if len(flows) != 1:
        return
    f = flows[0]
    if not f.routes or "Response reassigned" in f.limitations:
        return
    section = item.service_spec_fact.spec_section
    client = call.call_source.symbol_name
    anchors = [
        (i, r)
        for i, r in enumerate(cap.responses_and_errors)
        if r.handler_symbol == f.caller
        and r.upstream_client_symbol == client
        and r.status_codes == [f.status]
    ]
    if not client or len(anchors) != 1:
        return
    i, resp = anchors[0]
    positive = [r for r in ep.responses if r.status_code.startswith("2")]
    if len(positive) != 1 or positive[0].status_code != f.status:
        return
    success = positive[0]
    schema = success.schemas_by_content_type.get("application/json")
    why = action = ""
    covered = False
    if section == "endpoints.request" and ep.request_body:
        request = ep.request_body.schemas_by_content_type.get("application/json")
        if (
            not isinstance(request, dict)
            or item.matching_rule_id != "RULE-REQ-MAPPED-ONLY"
            or not protects(f, request)
            or not set(request["required"]) <= set(call.payload_paths)
        ):
            return
        covered = True
        why = "Validated values reach the request on the observed path. " + ", ".join(
            k + " via " + f.origins.get(k, "input") + " (" + "|".join(v.rules) + ")"
            for k, v in f.inputs.items()
            if k in request["required"]
        )
        action = (
            "Preserve validation. Test invalid inputs and legacy stored values with HTTP fakes."
        )
    elif section == "endpoints.responses.schemas":
        details = item.service_spec_fact.details_json
        fields = details.get("fields", [])
        error = details.get("schema")
        if (
            not f.rejection_gate
            or not isinstance(error, dict)
            or len(fields) != 1
            or error.get("required") != fields
            or details.get("media_type") != "application/json"
            or not isinstance(error.get("properties"), dict)
            or not isinstance(fields[0], str)
            or not isinstance(error["properties"].get(fields[0]), dict)
            or error["properties"][fields[0]].get("type") != "string"
        ):
            return
        if f.saved and f.display_key == fields[0] and f.diagnostic == "body_saved":
            covered = True
            why = (
                "The callback returns the response. The helper saves JSON. The view reads "
                + f.display_key
                + " on failure. This establishes a static path for valid errors only."
            )
            action = (
                "Fake each rejection and check the diagnostic, unchanged "
                "business state and safe redaction. Do not expose raw bodies."
            )
        elif (
            f.diagnostic == "generic"
            and any(
                sentence.strip()
                .lower()
                .startswith(("preserve the provider error code", "preserve the error code"))
                for sentence in description.split(".")
            )
            and fields == ["code"]
        ):
            why = "The failure branch replaces the documented provider code with a generic error."
            action = (
                "Preserve a validated diagnostic code on rejection. Use a safe "
                "fallback for malformed errors. Never expose raw bodies or credentials."
            )
        else:
            return
    elif section == "endpoints.responses" and f.rejection_gate:
        if (
            f.status == "204"
            and not success.content_types
            and not success.schemas_by_content_type
            and f.saved
            and f.mutations
        ):
            covered = True
            why = "Only HTTP 204 allows the state change. No success body required."
            action = "Preserve the empty response path. Verify rejection leaves state unchanged."
        elif (
            isinstance(schema, dict)
            and isinstance(schema.get("required"), list)
            and len(schema["required"]) == 1
        ):
            key = schema["required"][0]
            if not isinstance(key, str):
                return
            checks = f.fields.get(key, [])
            if not isinstance(schema.get("properties"), dict):
                return
            prop = schema["properties"].get(key, {})
            if not isinstance(prop, dict):
                return
            if (
                "nonnegative_int" in checks
                and "create" in checks
                and prop == {"type": "integer", "minimum": 0}
                and set(schema.get("properties", {})) == {key}
                and set(schema) <= {"type", "required", "properties"}
            ):
                covered = True
                why = (
                    f"Exact success status and nonnegative integer {key} gate "
                    "creation. Diagnostic preservation is assessed separately."
                )
                action = "Test malformed, missing and negative values with HTTP fakes."
            elif (
                f.saved
                and "numeric_only" in checks
                and prop.get("type") == "number"
                and any(c.startswith("assigned:") for c in checks)
            ):
                bound = (
                    f" Enforce minimum {prop['minimum']}."
                    if type(prop.get("minimum")) in (int, float)
                    else ""
                )
                why = (
                    f"is_numeric accepts numeric strings before writing {key}. Number required."
                    + bound
                )
                action = (
                    f"Reject malformed {key} and numeric strings before updating state."
                    + bound
                    + " Verify stored values and UI after reload."
                )
            elif (
                f.saved
                and f.status_only_ui
                and checks
                and ("literal" in checks or "nonblank" in checks)
            ):
                why = (
                    f"The workflow checks {key} but returns the original HTTP "
                    "success even on malformed data. The event view uses status alone."
                )
                action = (
                    f"Reject invalid {key} before returning success to the callback. "
                    "Preserve state and prevent a misleading success message."
                )
            else:
                return
        else:
            return
    else:
        return
    if not covered:
        item.status = "missing" if section.endswith(".schemas") else "partially_implemented"
        if not any(m.capability_id == idx.response_ids[i] for m in item.matched_capabilities):
            item.matched_capabilities.append(
                MatchedCapabilityRef(
                    capability_id=idx.response_ids[i],
                    capability_section="responses_and_errors",
                    symbol_or_path=f.caller,
                    implementation_status=resp.implementation_status,
                    confidence=resp.confidence,
                    match_signals=["upstream_status_comparison"],
                )
            )
    else:
        item.status = "already_implemented"
    item.matching_rule_id = "RULE-FLOW-" + (
        "PRESERVE" if covered else "DIAGNOSTIC" if section.endswith(".schemas") else "SUCCESS"
    )
    item.explanation = f"{f.caller} · " + why
    item.recommended_next_action = action
    item.risk_level = "low" if covered else "medium"
    item.risk_or_impact = (
        "Static evidence only. Runtime behavior remains untested." if covered else why
    )
    item.uncertainty_notes = [
        "Verify with HTTP fakes and reload application state.",
        *f.limitations,
    ]
    for ref in [*f.evidence, *(r.source for r in f.inputs.values())]:
        if ref not in item.code_evidence:
            item.code_evidence.append(ref)
