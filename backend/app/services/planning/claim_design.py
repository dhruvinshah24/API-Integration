"""Advisory Laravel claim architecture. No schema or integration code is generated."""

from __future__ import annotations

import re
from dataclasses import replace

from app.schemas.capability_map import CapabilityMap
from app.services.planning.first_pass import MappedProposal
from app.services.planning.laravel_design import ComponentProposal, DesignSection, LaravelDesign
from app.services.planning.laravel_layout import _available

STORAGE = "Design durable submission storage"
SCHEMA = (
    "One durable claim per UNIQUE (provider_id, operation, application_id, snapshot_sha256). "
    "Use a stable provider account/environment namespace and method + versioned path. "
    "Require non-null key columns, primary key, state, attempt UUID, revision and timestamps. "
    "Bind application_id by restrictive FK to the authorized parent primary key. "
    "Confirm its table and type before migration. Index (state, updated_at), application_id "
    "and (provider_id, remote_reference). Keep remote_reference nullable until verified.",
    "Use a durable append-only attempt and decision history with non-null claim FK, attempt UUID, "
    "actor or worker identity, timestamp, transition and reason. Require a restricted evidence "
    "reference and authenticated reviewer FK for manual decisions. Confirm the identity store. "
    "Verify existing audit storage or include the history table in the proposed migration.",
    "Constrain state to pending, succeeded, rejected, unknown or retry_authorized. Insert pending "
    "and its audit event in a short transaction. Commit before HTTP. Only the insert winner "
    "dispatches. On uniqueness conflict read the existing claim after rollback. Never rely on "
    "an in-memory lock. Guard each transition by claim ID, state, revision and attempt UUID. "
    "Increment revision and append the event in the same transaction. A lost race sends nothing.",
    "Finalize pending as succeeded only on verified creation or rejected on definitive refusal. "
    "On lost reply, ambiguous result or failed local finalization, mark unknown or quarantine "
    "stale pending on restart. Never release the claim by timeout. Keep the original snapshot "
    "and restrict access. Do not store secrets, raw PDFs or sensitive payloads in claim logs.",
)
MANUAL = (
    "Never automatically retry an uncertain write. Without a verified status operation, "
    "open manual reconciliation. An authorized reviewer checks the immutable snapshot, "
    "attempt, dispatch time and provider account against authoritative provider evidence "
    "such as a confirmed support response. No invented lookup endpoint or polling.",
    "Record reviewer, time, evidence reference, rationale and decision. Verified creation "
    "links the validated reference and moves unknown to succeeded. Inconclusive evidence "
    "or missing confirmation leaves unknown blocked. Absence of a local ID proves nothing.",
    "Only a recorded authorized decision with confirmed non-creation and no outstanding "
    "dispatch may move unknown or rejected to retry_authorized. On explicit retry, recheck "
    "access and unchanged approval. Atomically consume retry_authorized once on the same "
    "claim, set pending with a fresh attempt UUID and append history before dispatch. "
    "Block stale workers and duplicate decisions. Never assume remote exactly-once behavior.",
)


def _snapshot(section: DesignSection) -> DesignSection:
    actions: list[str] = []
    for action in section.actions:
        if action.startswith("Local idempotency ·"):
            parent = (
                action.partition(" plus the approved ")[0]
                if " plus the approved " in action
                else "Local idempotency · scope each operation to the application record ID"
            )
            actions.extend(
                (
                    parent + " and the complete immutable approved request snapshot. Distinct "
                    "applications from the same business remain independent.",
                    "At approval compute snapshot_sha256 over a versioned canonical snapshot. "
                    "Include provider, method, versioned target, material query and header "
                    "values, and all material nested request fields approved for dispatch. "
                    "Include dates, format, references, options and amounts where sent. "
                    "Distinguish omitted fields, nulls and types. Normalize dates and numbers per "
                    "contract, sort object keys and preserve meaningful array order.",
                    "Replace document bytes with stable document IDs, verified content digests and "
                    "material file metadata including filenames. Sort unordered document sets "
                    "canonically. Exclude secrets, passwords, tokens, credentials, transient "
                    "attempt IDs and transport timestamps. Retain an access-controlled immutable "
                    "snapshot or versioned references. Recheck before sending. Block any drift.",
                    "Reordering a set or rotating secrets preserves the key. A material "
                    "change needs approval and a new fingerprint. Never bypass an unknown "
                    "outcome by changing the snapshot.",
                )
            )
        else:
            actions.append(action)
    paths = [
        line.partition(" (")[0]
        for line in section.actions
        if re.fullmatch(r"[a-zA-Z_][\w.\[\]]* \(.*\)", line)
        and not re.search(r"secret|password|token|credential|api_?key", line, re.I)
    ]
    if paths:
        actions.append(
            "Review metadata for the snapshot · include only approved fields sent "
            "on the wire. Keep disputed and out-of-scope fields out. "
            + ", ".join(dict.fromkeys(paths[:64]))
        )
    return replace(
        section,
        actions=(*actions, *MANUAL),
        checks=(
            *section.checks,
            "Keep documents fixed and change approved metadata. Require a different fingerprint. "
            "Verify reordering and credential rotation preserve it. Reject input drift.",
            "Simulate unknown outcomes and conflicting manual decisions. Missing evidence or "
            "permission sends zero requests. Race two authorized retries and assert one winner.",
        ),
    )


def add_claim_components(
    design: LaravelDesign, cap: CapabilityMap, files: set[str], composer: str
) -> LaravelDesign:
    writes = [
        s for s in design.sections if any(a.startswith("Local idempotency ·") for a in s.actions)
    ]
    if not writes:
        return design
    sections = tuple(_snapshot(s) if s in writes else s for s in design.sections)
    blocked = replace(
        design,
        sections=sections,
        questions=(
            *design.questions,
            "Storage blocker · verify a collision-free migration and Eloquent model location "
            "and resolve existing claim storage before implementation.",
        ),
    )
    roles = {p.role: p for p in design.proposals if isinstance(p, MappedProposal)}
    service = roles.get("service")
    client = roles.get("client")
    if not service or not client or not cap.repository_index:
        return blocked
    root = composer.removesuffix("composer.json")
    models = {
        f.path.removeprefix(root).rsplit("/", 1)[0]
        for f in cap.repository_index.files
        if f.role == "model"
        and f.state == "parsed"
        and f.path.startswith(root + service.root_folder)
    }
    if len(models) > 1:
        return blocked
    folder = next(iter(models), service.root_folder + "Models")
    model = (
        client.symbol.partition("::")[0].rsplit("\\", 1)[-1].removesuffix("Client")
        + "SubmissionAttempt"
    )
    table = re.sub(r"(?<!^)(?=[A-Z])", "_", model).lower() + "s"
    slug = f"create_{table}_table"
    migration = f"database/migrations/{slug}.php"
    path = f"{folder}/{model}.php"
    klass = service.namespace_root + path[len(service.root_folder) : -4].replace("/", "\\")
    used = files | {f.path for f in cap.repository_index.files}
    if (
        not _available(root + migration, used)
        or not _available(root + path, used)
        or any(p.casefold().endswith("_" + slug + ".php") for p in used)
        or any(m.table_or_collection == table for m in cap.persistence_models)
        or any(s.name.casefold() == klass.casefold() for s in cap.repository_index.symbols)
    ):
        return blocked
    ids = tuple(r for s in writes for r in s.requirements)
    db = MappedProposal(
        "migration",
        migration,
        slug + "::up",
        f"Propose additive claim storage in {table} and durable audit history.",
        "Laravel migration template. The basename is a review identifier, not a PSR-4 class. "
        "Assign a valid chronological prefix only at implementation. Verify the deployed schema.",
        "A shared uniqueness constraint must arbitrate concurrent writers.",
        (),
        ("Verify foreign keys, required columns, state checks and cross-worker uniqueness.",),
        ids,
        "database/migrations/",
        "",
    )
    record = MappedProposal(
        "model",
        path,
        klass + "::claim",
        "Propose state transitions, atomic claims and audited reconciliation.",
        f"Proposed Eloquent location under the verified {service.root_folder} Composer root.",
        "Serialize decisions durably and keep provider I/O outside transactions.",
        (slug,),
        ("Test stale revisions, restart recovery and concurrent claim conflicts.",),
        ids,
        service.root_folder,
        service.namespace_root,
    )
    proposals: list[ComponentProposal] = []
    for proposal in design.proposals:
        if proposal is service:
            proposals.extend([db, record])
            proposal = replace(service, dependencies=(*service.dependencies, klass))
        proposals.append(proposal)
    storage = DesignSection(
        STORAGE,
        (
            f"Proposed order · {migration} → {klass}::claim → {service.symbol}. "
            "Confirm the schema and reviewer identity before enabling any submission.",
            *SCHEMA,
        ),
        (*db.checks, *record.checks),
        (),
        (sections[0].title,),
    )
    ordered = [sections[0], storage]
    for section in sections[1:]:
        if any(section.title == s.title for s in writes):
            section = replace(section, after=(*section.after, STORAGE))
        ordered.append(section)
    return replace(design, proposals=tuple(proposals), sections=tuple(ordered))
