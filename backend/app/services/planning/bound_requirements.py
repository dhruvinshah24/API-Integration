"""Conservative refinements for a unique, caller-bound production URL template."""

from urllib.parse import urlsplit

from app.schemas.capability_map import CapabilityMap, RequestObservation
from app.schemas.documentation import EndpointSpec, ServiceSpec
from app.schemas.planning import GapItem, GapStatus
from app.services.planning.observation_review import aligns
from app.services.planning.request_evidence import condition, servers


def _parameter(item: GapItem, ep: EndpointSpec, site: RequestObservation) -> None:
    inputs = site.url_inputs
    if inputs is None or ep.method.upper() != "GET":
        return
    fact = item.service_spec_fact
    name = fact.details_json.get("name")
    loc = fact.details_json.get("location")
    params = [v for v in ep.parameters if v.name == name and v.location == loc]
    if len(params) != 1 or loc not in {"query", "path"} or not name:
        return
    param = params[0]
    if (
        param.confidence != "documented"
        or not param.evidence
        or any(not e.format.startswith("openapi") for e in param.evidence)
        or param.required != fact.details_json.get("required")
    ):
        return
    conditional = condition(param.description)
    schema = param.schema_def
    label = f"{ep.method.upper()} {ep.path}"
    base = f"{label} / {name}"
    status: GapStatus = "partially_implemented"
    reason = ""
    if loc == "path":
        parts = ep.path.strip("/").split("/")
        token = "{" + name + "}"
        if parts.count(token) != 1 or not param.required:
            return
        slot = parts.index(token)
        if site.path_shape.strip("/").split("/")[-len(parts) :][slot : slot + 1] != ["{}"]:
            return
        reason = f"The template supplies a value for path segment {slot + 1} ({name})."
        action = (
            f"Capture {label} with distinct values for every path slot. Verify {name} "
            "against the contract, including encoding and empty input. Preserve slot order."
        )
    elif name in inputs.literal_keys:
        reason = f"The URL template selects {name} with a nonempty literal."
        action = (
            f"Keep the existing {name} selection. Assert its exact value in "
            f"the captured {label} query."
        )
        if (
            not conditional
            and not inputs.dynamic_keys
            and schema.get("type") == "string"
            and not set(schema) - {"type", "description", "example", "default", "title"}
        ):
            status = "already_implemented"
        else:
            action += " Check the allowed values and ensure other inputs cannot alter this key."
    elif name in inputs.dynamic_keys:
        reason = f"The URL template supplies a dynamic value for {name}."
        action = (
            f"Verify {base} at the HTTP boundary. Assert its decoded value "
            "and reject invalid input."
        )
        if name in inputs.html_escaped:
            reason += (
                " The source uses HTML escaping before direct URL "
                "concatenation. This can corrupt query values."
            )
            action = (
                f"Build the {label} query with RFC 3986 encoding from the original {name} "
                "value. Keep HTML escaping at display time. Preserve other options and "
                "pagination. Capture spaces, plus signs, ampersands and Unicode. Assert one "
                f"{name} key, exact decoded input and no injected keys."
            )
    elif not param.required and not conditional and not inputs.dynamic_keys:
        reason = (
            f"The documented optional query key {name} is absent from this complete URL template."
        )
        status = "optional_unselected"
        action = f"Keep {name} omitted unless selected. Confirm the documented default for {label}."
    else:
        if not param.required and not conditional and inputs.dynamic_keys:
            item.recommended_next_action = (
                f"{label} does not explicitly select optional {name}. Verify provider defaults "
                "and capture the decoded query before adding a "
                "new option. Other values are dynamic."
            )
        return
    if conditional and name not in inputs.literal_keys:
        reason += " " + conditional
    if status == "partially_implemented":
        reason += " Value conformance remains open. Do not add a duplicate parameter."
    evidence = inputs.evidence[:1]
    if name in inputs.html_escaped:
        evidence += inputs.evidence[1:]
    item.code_evidence.extend(e for e in evidence if e not in item.code_evidence)
    item.status = status
    item.explanation = f"{label}. {reason} Static evidence only."
    item.recommended_next_action = action
    item.risk_or_impact = "Changing serialization can alter the provider request."
    # Partial is always an investigation. Only confirmed facts leave the review queue.
    if status == "already_implemented":
        item.matching_rule_id = "RULE-STATIC-URL"
    elif status == "optional_unselected":
        item.matching_rule_id = "RULE-OPTIONAL-URL"


def _tests(item: GapItem, label: str, site: RequestObservation | None) -> None:
    details = item.service_spec_fact.details_json
    if item.category == "error_handling":
        code = str(details.get("status_code", ""))
        if not code.isdigit():
            return
        schema = details.get("schema", {})
        required = schema.get("required", []) if isinstance(schema, dict) else []
        fields = details.get("fields", [])
        # Use only names in contract evidence. Never manufacture required properties.
        names = ", ".join(str(x)[:50] for x in fields[:6]) if isinstance(fields, list) else ""
        expected = (
            ", ".join(str(x)[:50] for x in required[:6]) if isinstance(required, list) else ""
        )
        text = f"Fake HTTP {code} for {label}."
        if names:
            text += f" Documented properties include {names}."
        if expected:
            text += f" Omit required fields one at a time ({expected})."
        text += " Test malformed bodies. Assert failure reaches the caller without a success write."
        if label.split(" ", 1)[0] in {"POST", "PUT", "PATCH", "DELETE"}:
            text += " Reconcile uncertain writes before retrying."
        item.recommended_next_action = text
    elif item.category == "response_handling":
        codes = ", ".join(str(c) for c in details.get("status_codes", []) if str(c).startswith("2"))
        text = (
            f"Fake {label} success"
            + (f" ({codes})" if codes else "")
            + ", malformed JSON and transport failure."
        )
        if site and any("decoded data shape" in v.summary for v in site.flow):
            text += (
                " Keep the shape check. Test missing nested keys, wrong item types "
                "and incomplete collections before caching or returning results."
            )
        if site and any(v.kind == "unchecked" for v in site.flow):
            text += (
                " Check curl_exec for false and read HTTP status before closing the handle. "
                "Reject unsuccessful responses and invalid JSON before accessing properties. "
                "Assert zero saves on failure and preserve valid inserts and updates."
                if any(v.kind == "write" for v in site.flow)
                else (
                    " Check transport failure, HTTP status and decoded shape "
                    "before using the response."
                )
            )
        elif site and any("returns null" in v.summary for v in site.flow):
            text += (
                " Separate a missing result from transport failure. Check "
                "retry exceptions and prevent null overwrites."
            )
        elif site and any(v.kind == "write" for v in site.flow):
            text += (
                " Check the decoded values before persistence. Simulate a "
                "failed local write and reconcile remote success before retry."
            )
        else:
            text += (
                " Preserve existing guards. Check required nested fields and "
                "verify what callers receive on failure."
            )
        item.recommended_next_action = text


def refine(
    spec: ServiceSpec, cap: CapabilityMap, items: list[GapItem], incomplete: list[str]
) -> None:
    """Refine a static match only after the existing operation and provenance gates."""
    idx = cap.repository_index
    if not idx or spec.conflicts or idx.snapshot_hash != cap.snapshot_hash:
        return
    complete = not (
        incomplete
        or cap.coverage.truncated
        or cap.coverage.syntax_error_files
        or cap.coverage.version_mismatch_files
    )
    proved = []
    for ep in spec.endpoints:
        label = f"{ep.method.upper()} {ep.path}"
        endpoints = [
            i for i in items if i.category == "endpoint" and i.service_spec_fact.fact_key == label
        ]
        if len(endpoints) != 1:
            continue
        root = endpoints[0]
        sites = [s for s in idx.observations if aligns(s, ep, spec)]
        site = sites[0] if len(sites) == 1 else None
        origins = servers(spec, ep)
        bound = bool(
            complete
            and site
            and site.origin
            and len(origins) == 1
            and root.matching_rule_id == "RULE-STATIC-DISPATCH"
            and root.status == "already_implemented"
            and root.doc_evidence
            and site.evidence[0] in root.code_evidence
        )
        if bound and site and site.url_inputs and len(site.url_inputs.evidence) > 0:
            refs = site.url_inputs.evidence
            anchor = site.evidence[0]
            if not all(
                r.repo_source_id == cap.repo_source_id
                and r.file_path == anchor.file_path
                and r.symbol_name == anchor.symbol_name
                and r.line_end <= anchor.line_end
                for r in refs
            ):
                bound = False
        if bound and site and site.url_inputs is not None:
            proved.append(site)
        for i in items:
            if not i.actionable or not i.doc_evidence:
                continue
            if i is not root and not i.service_spec_fact.fact_key.startswith(label + " "):
                continue
            if i.matching_rule_id == "RULE-CONDITIONAL-INPUT":
                key = i.service_spec_fact.details_json.get("name")
                if key:
                    i.recommended_next_action = (
                        f"{label} · Confirm which deployments require {key}. Capture both "
                        "branches with a fake. Omit the input when inapplicable and fail "
                        "safely if required and unavailable. Redact credential values."
                    )
                continue
            if i.matching_rule_id not in {"RULE-REQUEST-OBSERVATION", "RULE-REQUEST-TRACE"}:
                continue
            if i.matching_rule_id == "RULE-REQUEST-TRACE":
                if i.category in {"error_handling", "response_handling"}:
                    _tests(i, label, None)
                continue
            if not site or site.evidence[0] not in i.code_evidence:
                continue
            _tests(i, label, site)
            if i.category == "endpoint" and any(
                v.summary.startswith("The model guard excludes") for v in site.flow
            ):
                i.recommended_next_action = (
                    f"{label} · Trace the configured origin and capture the expanded URL. "
                    "Compare an excluded record (no request) with an eligible record. "
                    "Verify token failure and prevent credentials reaching another host."
                )
                if ep.method.upper() == "POST":
                    i.recommended_next_action += " Reconcile ambiguous writes before retry."

            if not bound:
                if i.category == "request_payload":
                    fields = i.service_spec_fact.details_json.get("required_fields", [])
                    keys = [k for k in fields if k in site.body_keys]
                    if keys:
                        i.recommended_next_action = (
                            f"Capture {label} after all filters. Existing candidate keys "
                            + ", ".join(keys[:10])
                            + ". Verify their sources, required values "
                            "and wire types before proposing edits. Test empty and invalid input."
                        )
                if i.category == "request_parameter":
                    details = i.service_spec_fact.details_json
                    if details.get("location") == "path":
                        i.recommended_next_action = (
                            f"Capture the expanded {label} path for a test record. "
                            f"Match {details.get('name')} to its exact segment. "
                            "Test empty values and encoded slashes. Do not infer "
                            "a value from the slot alone."
                        )
                continue
            if i.category == "request_parameter":
                _parameter(i, ep, site)
            if i.category == "response_handling" and any(v.kind == "response" for v in site.flow):
                i.status = "partially_implemented"
                i.explanation += (
                    " Existing response consumption is visible. Full "
                    "contract conformance remains open."
                )
                for v in site.flow:
                    if v.kind == "unchecked" and v.ref not in i.code_evidence:
                        i.code_evidence.append(v.ref)
                        i.explanation += " " + v.summary
    if incomplete:
        for i in items:
            if i.category == "configuration" and i.matching_rule_id == "RULE-PROVIDER-INCOMPLETE":
                i.recommended_next_action = (
                    f"Verify {i.service_spec_fact.fact_key} against the selected environment. "
                    "Capture the destination with a local fake before attaching credentials. "
                    "A default alone cannot establish the deployed host."
                )
    if not proved or len(proved) != len(spec.endpoints) or len(spec.base_urls) != 1:
        return
    server = spec.base_urls[0]
    url = server.url.rstrip("/")
    if (
        not server.evidence
        or server.confidence != "documented"
        or urlsplit(url).path
        or any(s.origin != url for s in proved)
    ):
        return
    for i in items:
        if (
            i.category == "configuration"
            and i.matching_rule_id == "RULE-REQUEST-OBSERVATION"
            and i.doc_evidence
            and i.service_spec_fact.fact_key.rstrip("/") == url
        ):
            i.status = "already_implemented"
            i.matching_rule_id = "RULE-STATIC-URL"
            i.explanation = (
                "All selected operations use the documented literal "
                f"origin {url}. Deployment settings remain unverified."
            )
            i.recommended_next_action = (
                "Preserve the literal destination. "
                "Confirm the effective host with an offline capture."
            )
