"""Evidence-qualified wording for new findings and historical read-only views."""
from __future__ import annotations

import re
from typing import Any

from app.schemas.planning import GapItem, GapMatrix


def header_wording(item: GapItem) -> GapItem:
    facts = item.service_spec_fact.details_json
    if item.category != "http_header" or facts.get("required") is not False:
        return item
    name = facts.get("header_name") or facts.get("name") or "header"
    changes: dict[str, str] = {}
    if item.matching_rule_id == "RULE-HDR-MISSING" and item.status == "missing":
        changes.update(
            explanation=f"No matching transmission of '{name}' was observed in this snapshot. "
            "The documentation does not mark this header as required.",
            recommended_next_action=f"Check the client's default headers. Set '{name}' explicitly "
            "only if the operation needs it.",
            risk_or_impact="Omission alone does not establish failure. Verify content negotiation "
            "against the provider contract.",
        )
    else:
        for key in ("explanation", "risk_or_impact", "recommended_next_action"):
            value = getattr(item, key)
            if isinstance(value, str):
                changes[key] = re.sub(r"\brequired header\b", "optional header", value, flags=re.I)
    return item.model_copy(update=changes)


def reviewed_matrix(matrix: GapMatrix) -> GapMatrix:
    return matrix.model_copy(update={"items": [header_wording(i) for i in matrix.items]})


def review_notes(goal: str, spec: dict[str, Any], files: set[str]) -> tuple[str, ...]:
    """Use pinned operation shapes and explicit source limitations, never a project name."""
    notes = []
    partial = "README-STATIC-ANALYSIS-SNAPSHOT.md" in files or bool(
        re.search(r"\bpartial (source slice|repository snapshot)\b", goal, re.I)
    )
    if partial:
        notes.append("Not observed in the supplied partial repository snapshot; "
                     "verify against the complete repository.")
        if "supplier" in goal.lower() and "app/Models/Supplier.php" in files:
            notes.append(
                "Proposed supplier intake. A Supplier model alone does not verify a submission "
                "page, signed-in identity, authorization or record ownership. Locate the protected "
                "route, policy, ownership check and storage for external references, status and "
                "results in the complete project before proposing edits."
            )
    endpoints = {(e["method"].upper(), e["path"]): e for e in spec.get("endpoints", [])}
    if partial and endpoints and all(method == "POST" for method, _ in endpoints):
        notes.append(
            "Only write operations are listed. Result retrieval or status checks need a "
            "separate scope decision and verified provider documentation."
        )
    # Similar route names do not prove credential issuance or dependency.
    from pydantic import ValidationError

    from app.schemas.documentation import ServiceSpec
    from app.services.planning.integration_boundary import circular_token

    try:
        parsed = ServiceSpec.model_validate(spec)
    except ValidationError:
        parsed = None  # Legacy partial report input. Do not infer authentication.
    if parsed:
        for issuer in parsed.endpoints:
            if not circular_token(issuer, parsed):
                continue
            consumers = [f"{e.method} {e.path}" for e in parsed.endpoints
                         if e.auth_scheme_names == issuer.auth_scheme_names and e != issuer]
            notes.append(
                f"{issuer.method} {issuer.path} · Postman links a response token to a shared "
                f"Bearer variable. Review consumers ({', '.join(consumers)}). Bootstrap "
                "authentication is unresolved. Never use a token to obtain itself. Confirm "
                "expiry and handle rejection without exposing credentials."
            )
    for (method, path), op in endpoints.items():
        label = f"{method} {path}"
        responses = op.get("responses", [])
        for response in responses:
            code = str(response["status_code"])
            if (code != "401" and response.get("confidence") == "inferred"
                    and re.search("invalid[- ]credentials", response.get("description") or "", re.I)
                    and any(str(r["status_code"]) == "401" and r.get("confidence") == "documented"
                            for r in responses)):
                notes.append(f"{label} · Confirm the invalid login example (HTTP {code}) "
                             "versus the documented HTTP 401. Test both without automatic retry.")
            schema = (response.get("schemas_by_content_type") or {}).get("application/json")
            props = schema.get("properties") if isinstance(schema, dict) else None
            if not isinstance(props, dict):
                continue
            if code.startswith("2") and {"id", "client_case_id"} <= props.keys():
                notes.append(f"{label} · Confirm which reference to store. The response shows "
                             "both top-level id and client_case_id. Do not interchange them.")
        req = (op.get("request_body") or {}).get("schemas_by_content_type", {})
        schema = req.get("application/json")
        fields = schema.get("properties") if isinstance(schema, dict) else None
        if not isinstance(fields, dict):
            continue
        for group in [fields, *(v.get("properties", {}) for v in fields.values()
                                 if isinstance(v, dict))]:
            if not isinstance(group, dict):
                continue
            if "related_parties" in group and "relatedparties" in (op.get("description") or ""):
                notes.append(f"{label} · Resolve relatedparties in the table versus "
                             "related_parties in the request example before sending it.")
            power, fmt = group.get("drawing_power"), group.get("format_type")
            if not isinstance(power, dict) or not isinstance(fmt, dict):
                continue
            options = fmt.get("enum")
            documented = (isinstance(options, list) and "SALARIED" in options
                          and "MSME" in options) or (
                fmt.get("x-postman-condition") == "one of SALARIED, MSME"
            )
            if power.get("x-postman-condition") == "mandatory if type = CCOD" and documented:
                notes.append(f"{label} · drawing_power depends on type = CCOD. "
                             "format_type (SALARIED or MSME) does not establish type. "
                             "Confirm the discriminator before applying the condition.")
    return tuple(dict.fromkeys(notes))
