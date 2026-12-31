"""Separate documented error bodies from unproved client behavior."""

import re

from app.services.planning.plan_review import PlanFacts, operation_label


def error_contract(facts: PlanFacts, rid: str) -> str | None:
    item = facts.actionable.get(rid)
    op = facts.operation_keys.get(rid)
    if not item or not op or rid in facts.human_decisions:
        return None
    fact = item.service_spec_fact
    endpoint = facts.documented_endpoints.get(op)
    if not endpoint or fact.spec_section != "endpoints.responses.schemas":
        return None
    data = fact.details_json
    status, media = data.get("status_code"), data.get("media_type")
    if not isinstance(status, str) or not re.fullmatch("[45][0-9]{2}", status):
        return None
    if media != "application/json" or (data.get("method"), data.get("norm_path")) != op:
        return None
    matches = [r for r in endpoint.responses if r.status_code == status and r.is_error]
    if len(matches) != 1:
        return None
    schema = matches[0].schemas_by_content_type.get(media)
    if not schema or schema != data.get("schema") or schema.get("type") != "object":
        return None
    props = schema.get("properties")
    required = schema.get("required", [])
    if not isinstance(props, dict) or not props or not isinstance(required, list):
        return None
    fields = []
    for name in required[:6]:
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_]\w{0,39}", name):
            continue
        prop = props.get(name)
        kind = prop.get("type") if isinstance(prop, dict) else None
        if kind in ("string", "integer", "number", "boolean", "object", "array"):
            fields.append(f"{name} ({kind})")
    label = operation_label(rid, facts)
    if not label or len(label) > 150:
        return None
    if any(getattr(part, "confidence", None) == "inferred" for part in (matches[0], fact)):
        return (f"{label} HTTP {status} has an example JSON object. "
                "Its keys and status are not guaranteed by the example.")
    detail = " Required fields include " + ", ".join(fields) + "." if fields else ""
    return f"{label} HTTP {status} documents a JSON object.{detail}"


def asks_for_schema(question: str) -> bool:
    return bool(
        re.search(
            r"\b(?:what|which|unknown|undocumented|confirm|provide|describe|specify)\b"
            r"[^?]{0,100}\b(?:structure|format|shape|schema|fields?|keys?|payload)\b"
            r"|\b(?:schema|format|shape|structure) (?:is )?(?:unknown|undocumented)\b",
            question,
            re.I,
        )
    )


def runtime_question(contract: str, original: str) -> str:
    """Keep useful investigation detail, but never re-open a documented schema."""
    original = original.removeprefix(contract).strip()
    if (
        not asks_for_schema(original)
        and len(contract) + len(original) < 600
        and re.search(
            r"\b(?:caller|client|pars\w*|propagat\w*|decod\w*|state|exception)\b", original, re.I
        )
    ):
        return f"{contract} {original}"
    return (
        f"{contract} Does the PHP caller parse and propagate the failure without recording "
        "success? Test a contract-valid error and a malformed body using HTTP fakes."
    )
