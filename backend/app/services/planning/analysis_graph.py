"""Seal a non-executable report pair against the source models, after AI critique."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, replace

from pydantic import BaseModel

from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapMatrix
from app.services.planning.evidence_review import reviewed_matrix
from app.services.planning.integration_boundary import circular_token
from app.services.planning.laravel_design import LaravelDesign, SuggestedComponent, _clean
from app.services.planning.report_quality import operations, require
from app.services.planning.submission_design import provider_label
from app.services.planning.workflow_guidance import _candidates, _leaves

V9 = "evidence-design-v9"
VERSION = "evidence-design-v10"
ACCESS = (
    "Security blocker · verify trusted server-side identity, tenant and record ownership, "
    "permission and applicable consent before any claim or network call. A role selector "
    "or local approval proves neither authorization nor remote success. Deny by default."
)
HOLD = (
    "No payload mappings approved. Exclude unresolved, conditional pending confirmation, "
    "disputed and out-of-scope fields from dispatch and fingerprint. Resolve required inputs "
    "before sending. Bind each approved mapping to a source, type, units and transformation."
)
RECOVERY = (
    "Never automatically retry an uncertain write. Block dispatch until an authorized "
    "reviewer records evidence of non-creation and confirms no outstanding attempt."
)


@dataclass(frozen=True)
class Decision:
    id: str
    operation: str
    classification: str
    disposition: str
    documentation: str
    php: str
    basis: str
    components: tuple[str, ...]
    section: str

    def line(self) -> str:
        return " · ".join(
            (
                self.id,
                self.operation,
                self.classification,
                self.disposition,
                self.basis,
                ", ".join(self.components) or "No proposed component",
                self.documentation,
                self.php,
            )
        )


@dataclass(frozen=True)
class Candidate:
    operation: str
    source: str
    target: str
    contract_type: str
    nullable: str
    requiredness: str
    condition: str
    transformation: str
    status: str = "unresolved"
    source_type: str = "verify source type and business meaning"


def _candidate(
    op: str, source: str, target: str, action: str, schemas: list[dict[str, object]]
) -> Candidate:
    # Do not merge constraints across mutually exclusive media types.
    matches = []
    for schema in schemas:
        node = schema
        required = "unspecified"
        for key in target.split("."):
            props = node.get("properties")
            if not isinstance(props, dict):
                break
            child = props.get(key.removesuffix("[]"))
            if not isinstance(child, dict):
                break
            keys = node.get("required")
            required = (
                "required"
                if isinstance(keys, list) and key.removesuffix("[]") in keys
                else str(child.get("x-postman-requirement", "not marked required"))
            )
            node = child.get("items", {}) if key.endswith("[]") else child
            if not isinstance(node, dict):
                break
        else:
            matches.append((node, required))
    require(matches, "Mapping target missing from the operation contract.")
    node, required = matches[0]
    if any(m != matches[0] for m in matches):
        node, required = {}, "conflicting content types"
    return Candidate(
        op,
        source,
        target,
        _clean(str(node.get("type", "unverified"))),
        _clean(str(node.get("nullable", "unverified"))),
        _clean(required),
        _clean(str(node.get("x-postman-condition", "unverified"))),
        action.rsplit(" · ", 1)[-1],
    )


@dataclass(frozen=True)
class Graph:
    matrix: str
    specification: str
    repository: str
    provider: str
    operations: tuple[str, ...]
    decisions: tuple[Decision, ...]
    # Proposed source -> target associations are never dispatch authority.
    candidates: tuple[Candidate, ...]
    corrections: tuple[str, ...]
    body: str
    seal: str = ""


@dataclass(frozen=True)
class CertifiedDesign(LaravelDesign):
    graph: Graph | None = None


def _seal(graph: Graph) -> str:
    value = json.dumps(asdict(replace(graph, seal="")), sort_keys=True)
    return hashlib.sha256(value.encode()).hexdigest()


def digest(model: BaseModel) -> str:
    return hashlib.sha256(
        json.dumps(model.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def checked_graph(matrix: GapMatrix, design: LaravelDesign) -> Graph:
    if not isinstance(design, CertifiedDesign) or design.graph is None:
        raise ValueError("Missing analysis graph")
    graph = design.graph
    require(
        graph.seal == _seal(graph)
        and graph.matrix == digest(matrix)
        and graph.body == replace(design, graph=None).digest(),
        "Report inputs changed after verification.",
    )
    require(
        graph.decisions == decisions(matrix, design)
        and graph.operations == tuple(operations(matrix))
        and "Provider · " + graph.provider in design.evidence,
        "Graph disagrees with source decisions.",
    )
    require(
        all(c.status == "unresolved" for c in graph.candidates),
        "No reviewed mapping authorizations.",
    )
    return graph


def decisions(matrix: GapMatrix, design: LaravelDesign) -> tuple[Decision, ...]:
    from app.services.planning.design_scope import design_scope

    op_by_id = {i.requirement_id: op for op, group in operations(matrix).items() for i in group}

    scope = design_scope(matrix, design)
    sections = {rid: s.title for s in design.sections for rid in s.requirements}
    result = []
    for i in reviewed_matrix(matrix).items:
        rid = i.requirement_id
        op = op_by_id.get(rid, i.service_spec_fact.fact_key)
        section = sections.get(rid, "")
        if section and rid in op_by_id:
            require(section.endswith(" · " + op), "Wrong operation for " + rid)
        refs = tuple(
            p.path
            for p in design.proposals
            if isinstance(p, SuggestedComponent) and rid in p.requirements
        )
        source = ", ".join(
            dict.fromkeys(
                f"{e.filename} · {e.schema_path or e.heading or i.service_spec_fact.fact_key}"
                for e in i.doc_evidence
            )
        )
        php = ", ".join(f"{e.file_path}:{e.line_start}" for e in i.code_evidence)
        basis = (
            "contradicted"
            if i.matching_rule_id in {"RULE-SOURCE-DISAGREEMENT", "RULE-TOKEN-BOOTSTRAP"}
            else "unresolved"
            if i.status in {"requires_investigation", "undetermined"}
            else "production evidence"
            if php and i.status == "already_implemented"
            else "snapshot only"
        )
        if design.version == VERSION and i.status == "missing":
            from app.services.planning.review_facts import ABSENCE
            basis = ABSENCE
        result.append(
            Decision(
                rid,
                op,
                i.status,
                scope.get(rid, "investigation" if section else "preserve"),
                source or "Check ServiceSpec",
                php or "No matching evidence in this snapshot",
                basis,
                refs,
                section,
            )
        )
    return tuple(result)


def _repair(design: LaravelDesign) -> tuple[LaravelDesign, tuple[str, ...]]:
    """One deterministic pass. Never change a classification, approve a field or add scope."""
    sections = list(design.sections)
    changes = []
    for n, s in enumerate(sections):
        actions = tuple(
            a for a in s.actions if not a.startswith("Review metadata for the snapshot ·")
        )
        if actions != s.actions:
            changes.append("Removed unapproved fingerprint candidates from " + s.title)
        if n == 0 and ACCESS not in actions:
            actions = (
                *actions,
                ACCESS,
                HOLD,
                "Restrict destinations to approved HTTPS origins. Reject redirects, set timeouts, "
                "check file types and sizes. Redact personal data, documents and credentials.",
            )
            s = replace(
                s,
                checks=(
                    *s.checks,
                    "Forged session, cross-tenant and unauthorized direct requests send nothing.",
                ),
            )
            changes.append("Added explicit access and mapping preconditions")
        if re.match(r"Implement · (POST|PATCH|PUT|DELETE) ", s.title) and not any(
            a.startswith("Never automatically retry an uncertain write") for a in actions
        ):
            actions = (*actions, RECOVERY)
            changes.append("Blocked ambiguous replay for " + s.title)
        sections[n] = replace(s, actions=actions)
    return replace(design, sections=tuple(sections)), tuple(changes)


def _storage(design: LaravelDesign, writes: list[str]) -> None:
    from app.services.planning.claim_design import STORAGE

    parts = {p.role: p for p in design.proposals if isinstance(p, SuggestedComponent)}
    if any(q.startswith("Storage blocker") for q in design.questions):
        require("model" not in parts and "migration" not in parts, "Contradictory storage scope.")
        return
    require({"model", "migration", "service"} <= parts.keys(), "Missing durable components.")
    for parent, child in (("migration", "model"), ("model", "service")):
        require(
            parts[parent].symbol.partition("::")[0] in parts[child].dependencies,
            "Missing durable dependency.",
        )
    storage = " ".join(a for s in design.sections if s.title == STORAGE for a in s.actions)
    for term in (
        "UNIQUE (provider_id, operation, application_id, snapshot_sha256)",
        "append-only attempt and decision history",
        "non-null claim FK",
        "revision",
        "pending, succeeded, rejected, unknown or retry_authorized",
        "before HTTP",
    ):
        require(term in storage, "Missing durable invariant: " + term)
    for s in design.sections:
        if s.title in writes:
            require(STORAGE in s.after, "Storage must precede dispatch.")
            require(
                all(
                    set(s.requirements) <= set(parts[r].requirements)
                    for r in ("model", "migration")
                ),
                "Storage trace incomplete.",
            )


def critique(
    design: LaravelDesign,
    matrix: GapMatrix,
    spec: ServiceSpec,
    cap: CapabilityMap,
    files: set[str],
    composer: str,
    sources: dict[str, str],
) -> tuple[Candidate, ...]:
    """Check the actual final proposal independently of the provider critique."""
    from app.services.planning.first_pass import verify_design
    from app.services.planning.gap_matcher import _reserved_host

    verify_design(design, matrix, files, composer.removesuffix("composer.json"))
    require(
        design.snapshot == matrix.snapshot_hash == cap.snapshot_hash
        and design.bundle == matrix.doc_bundle_hash == spec.doc_bundle_hash
        and design.fingerprint == matrix.input_fingerprint,
        "Stale evidence.",
    )
    require(
        ACCESS in design.sections[0].actions and HOLD in design.sections[0].actions,
        "Missing authorization or mapping blocker.",
    )
    expected = provider_label(spec)
    require(
        [e for e in design.evidence if e.startswith("Provider · ")] == ["Provider · " + expected],
        "Provider identity differs from contract.",
    )
    indexed = {f.path: f.role for f in cap.repository_index.files} if cap.repository_index else {}
    for i in matrix.items:
        if i.matching_rule_id == "RULE-TOKEN-BOOTSTRAP":
            require(i.status == "requires_investigation", "Unsupported bootstrap classification.")
        if i.status in {"already_implemented", "partially_implemented"}:
            require(
                i.code_evidence
                and all(
                    e.file_path in files
                    and indexed.get(e.file_path) != "test"
                    and not re.search(r"(^|/)(tests?|mocks?|fixtures?)/", e.file_path, re.I)
                    for e in i.code_evidence
                )
                and not any(_reserved_host(o.target) for o in i.outbound_operations),
                "Missing production evidence for " + i.requirement_id,
            )
        require(not design.proposals or i.doc_evidence, "Missing documentation evidence.")
    groups = operations(matrix)
    endpoints = {f"{ep.method.upper()} {ep.path}": ep for ep in spec.endpoints}
    require(not design.proposals or set(groups) == set(endpoints), "Operation inventory differs.")
    candidates = _candidates(cap, sources)
    mappings = []
    writes = []
    issuers = [
        s.title for s in design.sections if s.title.startswith("Authentication prerequisite · ")
    ]
    for s in design.sections:
        op = s.title.partition(" · ")[2]
        ep = endpoints.get(op)
        body = " ".join(s.actions)
        require(
            not any(
                a.startswith(
                    (
                        "Confirmed mapping",
                        "Approved payload",
                        "Approved fingerprint",
                        "Review metadata for the snapshot",
                    )
                )
                for a in s.actions
            ),
            "Advisory input used as an approved field.",
        )
        require(
            not re.search(
                r"\b(?:automatically (?:retry|replay)|retry automatically|blindly retry)\b",
                body.replace("Never automatically retry an uncertain write.", ""),
                re.I,
            ),
            "Unsafe automatic replay.",
        )
        require(
            not re.search(
                r"(?:session role|role selector|selectable role) (?:is|proves|establishes) "
                r"(?:an? )?(?:trusted|authenticated|sufficient)|"
                r"(?:include|send) (?:the )?(?:unresolved|disputed|unapproved) field|"
                r"(?:block|deduplicate|prevent) .{0,60}(?:same business|business identity)",
                body,
                re.I,
            ),
            "Unverified access, field or business scope.",
        )
        if not ep:
            continue
        if s.title.startswith("Authentication prerequisite") or (
            circular_token(ep, spec) and s.title.startswith("Implement · ")
        ):
            require(
                "Bootstrap authentication is unresolved" in body
                and "Apply the operation's security contract" not in body
                and "returned token in the Authorization" not in body
                and "Send no inherited" not in body
                and not re.search(
                    r"(?:use|require) (?:the )?(?:issued|returned) token (?:to|for) "
                    r"(?:log|auth)|login is unauthenticated",
                    body,
                    re.I,
                ),
                "Circular or assumed bootstrap.",
            )
        if s.title.startswith("Implement · "):
            if len(issuers) == 1 and any(
                ep.auth_scheme_names == [a.name] and a.scheme == "bearer" for a in spec.auth_schemes
            ):
                require(issuers[0] in s.after, "Missing authentication dependency.")
            require(design.sections[0].title in s.after, "Authorization must precede dispatch.")
            if ep.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
                require("Never automatically retry an uncertain write." in body, "Unsafe recovery.")
        has_claim = any(a.startswith("Local idempotency ·") for a in s.actions)
        if "Proposed submission record ·" in body:
            require(has_claim, "Missing logical claim.")
        if has_claim:
            writes.append(s.title)
            for term in (
                "complete immutable approved request snapshot",
                "all material nested request fields",
                "content digests",
                "Exclude secrets",
                "transient attempt IDs",
                "Distinct applications",
                "confirmed non-creation",
                "no outstanding dispatch",
                "manual reconciliation",
                "Atomically consume retry_authorized once",
            ):
                require(term in body, "Incomplete claim: " + term)
            require(
                "business identity" not in body.partition("Local idempotency ·")[2].split(".")[0],
                "Claim must distinguish applications.",
            )
        schemas = ep.request_body.schemas_by_content_type.values() if ep.request_body else ()
        leaves = {k: v for schema in schemas for k, v in _leaves(schema).items()}
        for a in s.actions:
            if a.startswith("Proposed mapping · "):
                source, _, dest = a.removeprefix("Proposed mapping · ").partition(" → ")
                field = dest.partition(" · ")[0]
                key = source.partition(" (")[0].split(".")[-1]
                require(
                    field in leaves and source in candidates.get(key, set()),
                    "Unsubstantiated source or destination mapping.",
                )
                mappings.append(_candidate(op, source, field, a, list(schemas)))
    if any(p.role in {"model", "migration"} for p in design.proposals):
        require(writes, "Durable claims have no associated operation.")
    if writes:
        _storage(design, writes)
    for p in design.proposals:
        if p.role == "client":
            words = re.findall(r"[A-Za-z][A-Za-z0-9]*", expected)
            brand = next(
                (w for w in words if w.lower() not in {"the", "api", "service"}), "External"
            )
            require(
                p.symbol.split("::")[0].split(chr(92))[-1].casefold()
                == (brand[:32] + "Client").casefold(),
                "Provider component identity mismatch.",
            )
    return tuple(mappings)


def certify(
    design: LaravelDesign,
    matrix: GapMatrix,
    spec: ServiceSpec,
    cap: CapabilityMap,
    files: set[str],
    composer: str,
    sources: dict[str, str],
) -> CertifiedDesign:
    if not any(a.startswith("Provider · ") for a in design.evidence):
        design = replace(design, evidence=(*design.evidence, "Provider · " + provider_label(spec)))
    if cap.repository_index:
        selected = {
            f.path
            for f in cap.repository_index.files
            if f.state == "parsed"
            and f.role
            in {"model", "controller", "service", "request", "test", "migration", "frontend"}
        }
        omitted = selected - sources.keys()
        if omitted:
            design = replace(
                design,
                questions=(
                    *design.questions,
                    f"Source limit · {len(omitted)} of {len(selected)} relevant files unavailable "
                    "for detailed mapping. Confirm missing source before implementing.",
                ),
            )
    if design.version == VERSION and matrix.engine_version in {"gap-engine-1.2", "gap-engine-1.3"}:
        from app.services.analysis.job_review import review_paths

        design = replace(design, evidence=(*design.evidence, *review_paths(cap, sources)))
    corrected, changes = _repair(design)
    mappings = critique(corrected, matrix, spec, cap, files, composer, sources)
    if design.version == VERSION:
        from app.services.planning.review_facts import attach

        corrected = attach(corrected, spec, cap, matrix)
    sealed = CertifiedDesign(
        **{k: getattr(corrected, k) for k in LaravelDesign.__dataclass_fields__}
    )
    graph = Graph(
        digest(matrix),
        digest(spec),
        digest(cap),
        provider_label(spec),
        tuple(operations(matrix)),
        decisions(matrix, corrected),
        mappings,
        changes,
        sealed.digest(),
    )
    result = replace(sealed, graph=replace(graph, seal=_seal(graph)))
    if design.version == VERSION:
        from app.services.planning.review_facts import verify_bound_review
        verify_bound_review(result, matrix, cap, spec, graph)
    return result
