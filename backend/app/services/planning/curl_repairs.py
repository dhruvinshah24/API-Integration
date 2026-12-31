"""Narrow promotion of positively identified defects on an existing GET."""

from __future__ import annotations

from app.schemas.ai import DeveloperGuidance, PlanBehaviorCheck
from app.schemas.capability_map import CapabilityMap, OutboundOperationEvidence
from app.schemas.documentation import EndpointSpec, ServiceSpec
from app.schemas.planning import GapItem, MatchedCapabilityRef
from app.services.planning.observation_review import aligns
from app.services.planning.provenance_validator import build_capability_index
from app.services.planning.request_evidence import condition, servers

ENCODING = "RULE-CURL-QUERY-ENCODING"
RESPONSE = "RULE-CURL-UNGUARDED-RESULT"
RULES = {ENCODING, RESPONSE}


def _required_array(ep: EndpointSpec, key: str) -> bool:
    ok = [r for r in ep.responses if str(r.status_code).startswith("2")]
    if (
        len(ok) != 1
        or ok[0].status_code != "200"
        or set(ok[0].schemas_by_content_type) != {"application/json"}
    ):
        return False
    schema = ok[0].schemas_by_content_type["application/json"]
    if (
        schema.get("type") != "object"
        or not isinstance(schema.get("required"), list)
        or schema.get("nullable")
        or key not in schema["required"]
        or not isinstance(schema.get("properties"), dict)
        or set(schema) & {"allOf", "anyOf", "oneOf", "$ref", "not"}
    ):
        return False
    prop = schema["properties"].get(key)
    return (
        isinstance(prop, dict)
        and prop.get("type") == "array"
        and not prop.get("nullable")
        and not set(prop) & {"oneOf", "anyOf", "allOf", "$ref", "not"}
    )


def promote(spec: ServiceSpec, cap: CapabilityMap, items: list[GapItem], limits: list[str]) -> None:
    idx = cap.repository_index
    if (
        cap.framework_detection.primary_framework != "laravel"
        or not any(client.curl_defect for client in cap.external_http_clients)
        or not idx
        or idx.snapshot_hash != cap.snapshot_hash
        or limits
        or spec.conflicts
        or cap.coverage.truncated
        or cap.coverage.syntax_error_files
        or cap.coverage.version_mismatch_files
    ):
        return
    ids = build_capability_index(cap).http_client_ids
    for client, cid in zip(cap.external_http_clients, ids, strict=True):
        proof = client.curl_defect
        if (
            not proof
            or client.client_library != "curl"
            or client.confidence != "documented"
            or client.implementation_status != "explicitly_implemented"
            or not client.call_site_id
            or client.http_method != "GET"
            or client.php_method != "curl_exec"
            or client.is_dynamic_target
            or client.callable_reachability
            or not client.receiver_identity
            or not client.caller_symbol
            or len(client.evidence) != 1
            or len(client.invocation_evidence) != 1
        ):
            continue
        call = client.evidence[0]
        candidates = [
            s
            for s in idx.observations
            if s.method == "GET"
            and s.origin
            and s.origin + s.path_shape == client.target_url_or_expr
        ]
        if len(candidates) != 1:
            continue
        site = candidates[0]
        if (
            site.transport != "cURL handle"
            or not site.url_inputs
            or len(site.evidence) != 2
            or call != site.evidence[0].model_copy(update={"symbol_name": client.caller_symbol})
            or [v.ref for v in site.flow if v.kind == "caller"] != client.invocation_evidence
            or not any(v.kind == "transport" and v.ref == site.evidence[0] for v in site.flow)
        ):
            continue
        endpoints = [e for e in spec.endpoints if aligns(site, e, spec)]
        if len(endpoints) != 1:
            continue
        ep = endpoints[0]
        origins = servers(spec, ep)
        if (
            len(origins) != 1
            or "?" in origins[0]
            or "#" in origins[0]
            or origins[0].rstrip("/") + "/" + ep.path.lstrip("/") != client.target_url_or_expr
            or len([s for s in idx.observations if aligns(s, ep, spec)]) != 1
        ):
            continue
        op = "GET " + ep.path
        if not any(
            i.service_spec_fact.fact_key == op
            and i.category == "endpoint"
            and i.status == "already_implemented"
            and i.matching_rule_id == "RULE-STATIC-DISPATCH"
            and site.evidence[0] in i.code_evidence
            for i in items
        ):
            continue
        for i in items:
            fact = i.service_spec_fact
            if (
                i.matching_rule_id != "RULE-REQUEST-OBSERVATION"
                or i.status != "partially_implemented"
                or not i.actionable
                or not i.doc_evidence
                or site.evidence[0] not in i.code_evidence
                or any(not doc.format.startswith("openapi") for doc in i.doc_evidence)
            ):
                continue
            name = proof.escaped_key
            member = proof.unchecked_property
            if (
                name
                and i.category == "request_parameter"
                and fact.fact_key == op + " " + name
                and fact.details_json.get("location") == "query"
                and site.url_inputs.html_escaped == [name]
                and name not in site.url_inputs.literal_keys
                and site.url_inputs.dynamic_keys.count(name) == 1
                and len(site.url_inputs.evidence) == 2
                and all(r in i.code_evidence for r in site.url_inputs.evidence)
            ):
                params = [x for x in ep.parameters if x.name == name and x.location == "query"]
                if (
                    len(params) != 1
                    or not params[0].required
                    or condition(params[0].description)
                    or params[0].schema_def != {"type": "string"}
                ):
                    continue
                i.matching_rule_id = ENCODING
                i.recommended_next_action = (
                    f"Use the original input for {name}. Replace HTML escaping in the outgoing "
                    "query with RFC 3986 encoding exactly once, e.g. rawurlencode on the value. "
                    "Keep display escaping and preserve all other parameters."
                )
                i.risk_or_impact = (
                    "HTML escaping changes request data and does not isolate query delimiters."
                )
            elif (
                member
                and i.category == "response_handling"
                and fact.fact_key == op + " responses"
                and _required_array(ep, member)
                and any(
                    v.kind == "unchecked"
                    and v.ref in i.code_evidence
                    and v.ref.file_path == call.file_path
                    and v.ref.line_start == call.line_start + 3
                    for v in site.flow
                )
            ):
                i.matching_rule_id = RESPONSE
                i.risk_or_impact = (
                    "An error or malformed result can be mistaken for an empty collection."
                )
                i.recommended_next_action = (
                    "Check curl_exec for false and read CURLINFO_HTTP_CODE before curl_close. "
                    "Close the handle on every path. Require HTTP 200 and a valid JSON object "
                    f"with an array at {member} before reading it. Stop on failure before any "
                    "write for that response. Keep an empty array distinct from failure."
                )
            else:
                continue
            i.matched_capabilities = [
                MatchedCapabilityRef(
                    capability_id=cid,
                    capability_section="external_http_clients",
                    symbol_or_path=client.caller_symbol,
                    implementation_status=client.implementation_status,
                    confidence=client.confidence,
                    match_signals=["http_method_exact", "outbound_http_request_target"],
                )
            ]
            i.outbound_operations = [
                OutboundOperationEvidence(
                    capability_id=cid,
                    call_site_id=client.call_site_id,
                    transport="curl",
                    receiver=client.receiver_identity,
                    http_method="GET",
                    php_method="curl_exec",
                    target=client.target_url_or_expr,
                    mapping="verified",
                    call_source=call,
                    invocation_sources=client.invocation_evidence,
                    headers=[],
                    payload_paths=[],
                    validation_guards=[],
                )
            ]
            i.code_evidence = [
                call,
                *[e for e in i.code_evidence if e != site.evidence[0]],
                *client.invocation_evidence,
            ]
            i.uncertainty_notes.append(
                "Method and destination verified statically. Runtime behavior needs offline tests."
            )


def _case(item: GapItem, operation: str) -> tuple[str, str]:
    if item.matching_rule_id == ENCODING:
        name = item.service_spec_fact.details_json["name"]
        scenario = (
            f"testQueryRoundTrip · Capture {operation} offline with {name} set to "
            "C++ & tea, Unicode and a literal plus."
        )
        expected = (
            f"Exactly one {name} round-trips unchanged. No injected parameters. "
            "Preserve other options and any existing pagination."
        )
    else:
        codes = ", ".join(item.service_spec_fact.details_json["status_codes"])
        scenario = (
            f"testResponseGuard · Fake {operation} statuses {codes}, transport "
            "failure, malformed JSON, missing and non-array collection."
        )
        expected = (
            "Only valid HTTP 200 collections reach consumers. Preserve empty "
            "collection handling. No success writes or page advancement for a failed response."
        )
    return scenario, expected


def check(item: GapItem, operation: str, assertions: list[str]) -> PlanBehaviorCheck:
    scenario, expected = _case(item, operation)
    return PlanBehaviorCheck(
        requirement_id=item.requirement_id,
        assertions=assertions,
        scenario=scenario,
        expected_result=expected + " Assert " + ", ".join(assertions) + ".",
    )


def guidance(item: GapItem, operation: str) -> DeveloperGuidance:
    op = item.outbound_operations[0]
    call = op.call_source
    scenario, expected = _case(item, operation)
    return DeveloperGuidance(
        operation=operation,
        current=[f"{call.symbol_name} at {call.file_path}:{call.line_start}", item.explanation],
        related=[
            f"Caller {r.file_path}:{r.line_start} · {r.symbol_name}" for r in op.invocation_sources
        ],
        instructions=[item.recommended_next_action],
        examples=[],
        responses=["Preserve existing successful results. Confirm failure policy separately."],
        authentication="No authentication changes in scope.",
        testing=[
            scenario,
            expected,
            "Use a local cURL double with external traffic disabled. These are proposed "
            "scenarios. No new test file is authorized.",
        ],
    )
