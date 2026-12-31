"""Use bounded source observations to localize uncertainty without granting patch scope."""

import re
from urllib.parse import urlsplit

from app.schemas.capability_map import CapabilityMap, CodeEvidenceRef, RequestObservation
from app.schemas.documentation import EndpointSpec, ServiceSpec
from app.schemas.planning import GapItem
from app.services.planning.request_evidence import servers


def aligns(site: RequestObservation, ep: EndpointSpec, spec: ServiceSpec) -> bool:
    if site.method != ep.method.upper():
        return False
    for url in servers(spec, ep):
        base = urlsplit(url)
        if not base.hostname or base.hostname.endswith((".invalid", ".test", ".localhost")):
            continue
        if site.origin and site.origin != f"{base.scheme}://{base.netloc.lower()}":
            continue
        path = "/".join([base.path.rstrip("/"), ep.path.lstrip("/")])
        parts = re.sub(r"\{[^/{}]+\}", "{}", path).strip("/").split("/")
        observed = site.path_shape.strip("/").split("/")
        if not any(x != "{}" for x in parts):
            continue
        # A value can contain several URL segments. This is a candidate only.
        if not site.origin and len(parts) > len(observed):
            compacted: list[str] = []
            for part in parts:
                if part == "{}" and compacted and compacted[-1] == "{}":
                    continue
                compacted.append(part)
            if len(compacted) == len(observed):
                parts = compacted
        if parts == observed:
            return True
    return False


def _context(site: RequestObservation, item: GapItem) -> tuple[str, list[CodeEvidenceRef]]:
    categories = {
        "endpoint": {"caller", "auth", "dispatch", "origin", "input", "mapping"},
        "request_parameter": {"input"},
        "request_payload": {"mapping"},
        "authentication": {"auth"},
        "response_handling": {"response", "write", "error"},
        "error_handling": {"error", "response"},
    }
    details = []
    refs = []
    for fact in site.flow:
        if fact.kind not in categories.get(item.category, set()):
            continue
        if item.category == "request_payload" and not fact.summary.startswith(
            "Payload field " + item.service_spec_fact.fact_key.rsplit(" ", 1)[-1] + " "
        ):
            continue
        if item.category == "request_parameter" and (
            item.service_spec_fact.details_json.get("location") != "path"
        ):
            continue
        if item.category == "error_handling":
            code = str(item.service_spec_fact.details_json.get("status_code", ""))
            if fact.summary.startswith("Explicit HTTP ") and not fact.summary.startswith(
                "Explicit HTTP " + code + " "
            ):
                continue
            if "decoded data shape" in fact.summary:
                continue
        refs.append(fact.ref)
        if (
            fact.kind == "auth"
            and fact.summary.startswith("One client branch")
            and any("conditionally sets Authorization" in note for note in site.review_context)
        ):
            continue
        if fact.summary not in details:
            details.append(fact.summary)
    return " ".join(details), refs


def _bound(site: RequestObservation, cap: CapabilityMap, item: GapItem) -> bool:
    idx = cap.repository_index
    if (
        not idx
        or idx.snapshot_hash != cap.snapshot_hash
        or cap.coverage.truncated
        or cap.coverage.syntax_error_files
        or cap.coverage.version_mismatch_files
    ):
        return False
    if (
        not item.doc_evidence
        or item.category != "endpoint"
        or not site.origin
        or not site.origin.startswith("https://")
    ):
        return False
    if not {"caller", "transport"}.issubset({v.kind for v in site.flow}):
        return False
    if not any(v.kind == "transport" and v.ref == site.evidence[0] for v in site.flow):
        return False
    eligible = {
        i.path
        for i in idx.files
        if i.sha256 and i.state == "parsed" and i.role not in {"test", "fixture", "excluded"}
    }
    refs = site.evidence + [v.ref for v in site.flow]
    return all(x.repo_source_id == cap.repo_source_id and x.file_path in eligible for x in refs)


def localize(
    spec: ServiceSpec,
    cap: CapabilityMap,
    items: list[GapItem],
    incomplete: list[str],
    *,
    resolve_flow: bool = False,
) -> None:
    sites = cap.repository_index.observations if cap.repository_index else []
    by_operation = {
        f"{e.method.upper()} {e.path}": [s for s in sites if aligns(s, e, spec)]
        for e in spec.endpoints
    }
    for item in items:
        fact = item.service_spec_fact.fact_key
        matches = [v for k, v in by_operation.items() if fact == k or fact.startswith(k + " ")]
        if item.matching_rule_id in {"RULE-RESERVED-ORIGIN", "RULE-SOURCE-DISAGREEMENT"}:
            continue
        if (
            resolve_flow
            and not incomplete
            and item.category == "configuration"
            and (
                item.matching_rule_id == "RULE-COVERAGE-INVESTIGATE" and fact.startswith("https://")
            )
        ):
            hits = [
                s
                for group in by_operation.values()
                for s in group
                if s.origin == fact.rstrip("/")
                and {"caller", "transport"}.issubset({x.kind for x in s.flow})
            ]
            if hits:
                item.matching_rule_id = "RULE-REQUEST-OBSERVATION"
                item.explanation = (
                    "The documented origin is present in a literal request URL. "
                    "Environment selection and deployment overrides remain unverified."
                )
                item.recommended_next_action = (
                    "Verify the deployed destination before changing client configuration."
                )
                item.risk_or_impact = "A different environment may target another server."
                item.code_evidence = [s.evidence[0] for s in hits[:3]]
                item.matched_capabilities.clear()
                item.outbound_operations.clear()
                continue
        if incomplete:
            # Unknown/shared ownership blocks absence claims and edits. A positive
            # digest-checked request trace still establishes a local binding.
            if (
                item.matching_rule_id == "RULE-REQUEST-TRACE"
                and (not resolve_flow or not cap.coverage.truncated)
                and item.status == "already_implemented"
            ):
                continue
            if item.status in {
                "missing",
                "conflicting_implementation",
                "partially_implemented",
                "already_implemented",
                "optional_unselected",
            }:
                item.status = "undetermined"
                item.confidence = "unknown"
                item.matching_rule_id = "RULE-PROVIDER-INCOMPLETE"
                item.explanation = "Incomplete provider analysis prevents a reliable decision."
                item.recommended_next_action = (
                    f"Verify the provider and caller for {fact} before edits."
                )
            item.outbound_operations.clear()
        if (
            len(matches) != 1
            or not matches[0]
            or item.status not in {"requires_investigation", "undetermined", "missing"}
        ):
            continue
        if item.matching_rule_id == "RULE-REQUEST-TRACE":
            continue
        candidates = matches[0]
        # Origin-resolved sites take precedence over unresolved relative paths.
        known = [s for s in candidates if s.origin]
        chosen = known or candidates
        evidence = [e for s in chosen[:3] for e in s.evidence]
        site = chosen[0]
        anchor = site.evidence[0]
        location = f"{anchor.file_path}:{anchor.line_start}"
        note = (
            f"Observed {site.method} request shape in {site.transport} at {location}. "
            if len(chosen) == 1
            else f"{len(chosen)} candidate calls. Compare their receivers and conditions. "
        )
        if known:
            note += "The literal origin matches the declared server. "
        elif len(chosen) == 1 and any(v.kind == "origin" for v in site.flow):
            note += "Provider source traced. Check the runtime host and expanded path. "
        else:
            note += "Origin or path expansion remains unverified. "
        check = "Trace the final URL, caller and dispatch conditions before proposing a change."
        if item.category == "endpoint" and len(chosen) == 1 and site.review_context:
            note += " ".join(site.review_context) + " "
        if item.category == "request_parameter":
            name = fact.rsplit(" ", 1)[-1]
            if len(chosen) == 1 and name in site.query_keys:
                note += f"Query key {name} appears in the request construction. "
            check = f"Check how {name} is supplied and encoded at this call."
        elif item.category == "request_payload":
            if site.body_keys and len(chosen) == 1:
                note += "Candidate payload keys: " + ", ".join(site.body_keys) + ". "
            check = "Inspect branch conditions and required fields in the final serialized body."
        elif item.category == "error_handling":
            check = "Test the documented error body, status branch and propagation to the caller."
        elif item.category == "response_handling":
            check = "Check success and error branches, malformed responses and downstream writes."
        bound = False
        if resolve_flow and len(chosen) == 1:
            context, refs = _context(site, item)
            evidence.extend(r for r in refs if r not in evidence)
            if context:
                note += context + " "
            if item.category == "error_handling":
                code = item.service_spec_fact.details_json.get("status_code")
                note += f"HTTP {code} body validation and propagation remain unverified. "
                check = (
                    f"Fake HTTP {code} and a malformed body. Assert "
                    "caller-visible failure and no unintended write."
                )
            if item.category == "response_handling":
                check = (
                    "Test success, malformed JSON and transport failure. "
                    "Verify returned data and any stored values."
                )
                if any(v.kind == "write" for v in site.flow):
                    check += (
                        " Simulate a failed local write after the response and "
                        "verify recovery before retrying."
                    )
            if item.category == "endpoint":
                if any(v.kind == "auth" for v in site.flow):
                    if any(v.summary.startswith("The model guard excludes") for v in site.flow):
                        check += (
                            " Test that the guard skips ineligible records and the job "
                            "supplies credentials for eligible records. Redact secrets."
                        )
                    else:
                        check += " Test both credential branches without exposing secrets."
                if site.method == "POST":
                    check += " Exercise ambiguous outcomes without blindly repeating the write."
                if (
                    len(candidates) == 1
                    and not incomplete
                    and sum(site in group for group in by_operation.values()) == 1
                    and _bound(site, cap, item)
                ):
                    bound = True
                    note = note.replace("Observed ", "Statically bound ", 1)
                    check = (
                        "Preserve this existing call. Test conditional dispatch, "
                        "URL encoding and the configured destination."
                    )
                    if any(v.kind == "auth" for v in site.flow):
                        check += " Verify authorized and unauthenticated branches separately."
        item.status = "already_implemented" if bound else "requires_investigation"
        item.matching_rule_id = "RULE-STATIC-DISPATCH" if bound else "RULE-REQUEST-OBSERVATION"
        item.confidence = "inferred"
        item.explanation = note + "Static observation only. Runtime delivery is unverified."
        item.risk_or_impact = "Duplicating an existing request could change provider behavior."
        item.recommended_next_action = f"{fact} at {location}: {check}"
        item.uncertainty_notes = [
            x
            for x in item.uncertainty_notes
            if not x.startswith("Matched only by controller/service class name")
        ]
        item.matched_capabilities.clear()
        item.outbound_operations.clear()
        item.code_evidence = evidence
