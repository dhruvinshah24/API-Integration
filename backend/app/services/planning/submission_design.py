"""Non-executable submission design. Source titles are provenance, never application names."""

from __future__ import annotations

import re
from dataclasses import replace
from urllib.parse import urlsplit

from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.services.planning.laravel_design import LaravelDesign, _clean


def provider_label(spec: ServiceSpec) -> str:
    sources = [s for s in spec.source_summary if s.get("format") == "postman_collection"]
    if not sources:
        return _clean(spec.title or "External API")
    # Only accept an explicit description backed by the single documented origin.
    text = (spec.description or "")[:512]
    brand = re.match(r"(?:Welcome to the )?([A-Za-z][A-Za-z0-9]{2,31}) API reference\b", text, re.I)
    if not brand or len(spec.base_urls) != 1 or len(spec.source_summary) != 1:
        return "External API (provider unconfirmed)"
    try:
        host = urlsplit(spec.base_urls[0].url).hostname or ""
    except ValueError:
        return "External API (provider unconfirmed)"
    if brand[1].lower() not in host.lower().split("."):
        return "External API (provider unconfirmed)"
    purpose = re.search(
        r"generate reports for ([A-Za-z]+(?: [A-Za-z]+){1,6}) \(([A-Z]{2,7})\)", text
    )
    if purpose and "".join(w[0].upper() for w in purpose[1].split()) == purpose[2]:
        return brand[1] + " " + purpose[1].title()
    return brand[1]


def _storage(label: str, files: set[str], cap: CapabilityMap) -> tuple[str, ...]:
    prefix = re.match(r"[A-Za-z][A-Za-z0-9]{0,31}", label)
    model = (prefix[0] if prefix else "External") + "SubmissionAttempt"
    table = re.sub(r"(?<!^)(?=[A-Z])", "_", model).lower() + "s"
    occupied = any(
        path.casefold().endswith((model.lower() + ".php", f"_create_{table}_table.php"))
        for path in files
    ) or any(m.table_or_collection == table for m in cap.persistence_models)
    proposal = (
        "Possible storage collision. Inspect the existing model and schema before naming new files."
        if occupied
        else f"Proposed new Eloquent model {model} and additive migration "
        f"create_{table}_table for {table}. Confirm naming, ownership and foreign keys "
        "against the deployed schema first. These are suggestions only."
    )
    return (
        proposal,
        "Durable storage prerequisite · use one shared database row per logical submission with "
        "UNIQUE (operation, application_id, input_set_version). All columns here must be non-null. "
        "Scope operation by provider. Bind application_id to the authorized parent key and "
        "input_set_version to the frozen version described above. Record state, attempt ID, "
        "timestamps, safe error code and verified provider reference. Exclude bodies and secrets.",
        "Across workers, insert the pending claim in a short transaction and commit before HTTP. "
        "Only the insert winner dispatches. On a unique conflict read the existing claim after "
        "rollback. Never rely on process memory or a check followed by an unguarded insert. "
        "Finalize with a conditional update matching attempt ID and pending state.",
        "After restart, reconcile stale pending claims as potentially dispatched. A timeout or "
        "expired lease cannot authorize another send. Route unknown outcomes to an authorized "
        "reviewer. Record evidence and actor. Link verified success or allow a controlled retry "
        "only after confirmed non-creation using an atomic state transition and a new attempt ID "
        "on the same claim. Audit prior attempts durably. Otherwise keep blocked.",
    )


def strengthen(
    design: LaravelDesign, spec: ServiceSpec, cap: CapabilityMap, files: set[str], goal: str,
    *, durable: bool = False,
) -> LaravelDesign:
    label = provider_label(spec)
    identity = [f"Provider · {label}"]
    for src in spec.source_summary:
        if src.get("format") == "postman_collection":
            identity.append(_clean(f"Source collection only · {src.get('filename')}"))
    sections = list(design.sections)
    questions = list(design.questions)
    if re.search(r"\breviewer[s]?\b", goal, re.I):
        for route in cap.routes:
            if route.method.upper() in {"POST", "PUT", "PATCH"} and route.evidence:
                ref = route.evidence[0]
                if "switch" in (route.handler_symbol or "").lower():
                    identity.append(
                        _clean(
                            f"Review role selection at {route.method} {route.path} "
                            f"({ref.file_path}:{ref.line_start}) → {route.handler_symbol}. "
                            "A route declaration alone cannot establish identity."
                        )
                    )
        first = sections[0]
        switches = [n for n in design.evidence if n.startswith("Review session mutation")]
        blocker = (
            "Security blocker · authenticated reviewer identity and record-level authorization "
            "for this submission are unverified. A selectable session role cannot prove either. "
            "Before implementation, establish a trusted server-side identity and verify the "
            "reviewer's permission for this exact record. Deny by default before login or dispatch."
        )
        sections[0] = replace(
            first,
            actions=(*first.actions, blocker, *switches[:2]),
            checks=(
                *first.checks,
                "Test unauthenticated, forged-role, wrong-owner and unauthorized "
                "direct requests. Assert zero provider traffic and no claim. Verify an authorized "
                "reviewer independently of the UI role selector.",
            ),
        )
        questions.append(
            "Security blocker · Which identity source and record policy enforce reviewer access?"
        )
    for i, s in enumerate(sections):
        if not any(a.startswith("Local idempotency ·") for a in s.actions):
            continue
        sections[i] = replace(
            s,
            actions=s.actions if durable else (*s.actions, *_storage(label, files, cap)),
            checks=(
                *s.checks,
                "Race independent workers against the same database. Kill the winner "
                "after dispatch and restart it. Verify one durable claim, zero automatic replays, "
                "audited reconciliation and independent submissions for different parent records.",
            ),
        )
    return replace(
        design,
        evidence=(*design.evidence, *identity),
        sections=tuple(sections),
        questions=tuple(questions),
    )
