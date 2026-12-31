"""Build a data-only review candidate against independently pinned planning inputs."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import cast

from app.schemas.ai import IntegrationPlanDraft, PlanStepDraft
from app.schemas.capability_map import CapabilityMap
from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapMatrix
from app.schemas.structured_patch import ModifyFile, PatchHunk, StructuredPatchRequest
from app.services.ai.validator import validate_plan_draft_structure_and_provenance
from app.services.analysis.curl_proof import _verified_client
from app.services.execution_git import ExecutionGit
from app.services.execution_patch import validate_patches
from app.services.planning.curl_repairs import ENCODING, RESPONSE, RULES
from app.services.planning.developer_guide import with_developer_guidance
from app.services.planning.first_pass import planning_notes
from app.services.planning.plan_review import build_plan_facts, validate_plan_review
from app.services.planning.provenance_validator import validate_gap_matrix_provenance
from app.services.planning.report_quality import check_draft
from app.services.repair.generate import render, require
from app.services.repair.security import audit


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


@dataclass(frozen=True)
class Bundle:
    spec: ServiceSpec
    cap: CapabilityMap
    matrix: GapMatrix
    plan: IntegrationPlanDraft
    manifest: dict[str, str]

    def binding(self) -> str:
        return digest(
            canonical(
                [o.model_dump(mode="json") for o in (self.spec, self.cap, self.matrix, self.plan)]
                + [self.manifest]
            )
        )


@dataclass(frozen=True)
class Candidate:
    binding: str
    step_id: str
    symbol: str
    request: bytes
    proof: bytes
    after_hash: str

    def fingerprint(self) -> str:
        return digest(
            canonical(
                [
                    self.binding,
                    self.step_id,
                    self.symbol,
                    digest(self.request),
                    digest(self.proof),
                    self.after_hash,
                ]
            )
        )


class _ReadOnlyBlobs:
    def __init__(self, files: dict[str, bytes]):
        self.files = {digest(v): v for v in files.values()}

    def blob(self, oid: str) -> bytes:
        return self.files[oid]


def _verify(bundle: Bundle, files: dict[str, bytes]) -> PlanStepDraft:
    spec, cap, matrix, plan = bundle.spec, bundle.cap, bundle.matrix, bundle.plan
    require(bundle.manifest == {k: digest(v) for k, v in files.items()}, "Reanalyse changed files")
    require(
        cap.repository_index
        and matrix.rules_version == "gap-rules-1.26"
        and not cap.coverage.truncated
        and not spec.conflicts,
        "Incomplete evidence",
    )
    docs = {r.source_id for ep in spec.endpoints for r in ep.evidence}
    docs.update(r.source_id for url in spec.base_urls for r in url.evidence)
    paths = set(files)
    validate_gap_matrix_provenance(
        matrix=matrix,
        expected_service_spec_id=matrix.service_spec_id,
        expected_doc_bundle_hash=spec.doc_bundle_hash,
        expected_capability_map_id=matrix.capability_map_id,
        expected_snapshot_hash=cap.snapshot_hash,
        expected_repo_source_id=cap.repo_source_id,
        valid_doc_source_ids=docs,
        capability_map=cap,
        allowed_repo_files=paths,
    )
    validate_plan_draft_structure_and_provenance(
        draft=plan,
        valid_requirement_ids={i.requirement_id for i in matrix.items},
        expected_gap_statuses={i.requirement_id: i.status for i in matrix.items},
        valid_doc_source_ids=docs,
        valid_repo_files=paths,
    )
    facts = build_plan_facts(spec, matrix, cap, paths)
    sources = {k: v.decode() for k, v in files.items() if k.endswith(".php")}
    facts = planning_notes(with_developer_guidance(facts, cap, spec, sources, ()), spec, cap)
    validate_plan_review(plan, facts)
    check_draft(matrix, plan)
    require(
        plan.ai_review
        and plan.ai_review.status == "passed"
        and not plan.ai_review.blocking_findings,
        "Incomplete critique",
    )
    require(
        len(plan.api_integration_steps) == 1 and not plan.proposed_file_changes,
        "Only independent existing-method repairs supported",
    )
    step = plan.api_integration_steps[0]
    require(len(step.affected_files) == 1 and not step.depends_on, "Unmet dependencies")
    return step


def generate(
    bundle: Bundle, files: dict[str, bytes], *, pin: str, observed: frozenset[str], probe_hash: str
) -> Candidate:
    """Requires an independent baseline pin. Does not authorize execution or approval."""
    require(bundle.binding() == pin and len(probe_hash) == 64, "Evidence pin mismatch")
    step = _verify(bundle, files)
    cap = bundle.cap
    review = bundle.plan.plan_review
    idx = cap.repository_index
    if not idx or not review:
        raise ValueError("No reviewed source evidence")
    (rec,) = review.steps
    require(not rec.supporting_tests and not review.approved_deferrals, "Additional review needed")
    path = step.affected_files[0]
    (scope,) = {(r.file_path, r.symbol, r.evidence_id, r.action) for r in rec.scope}
    require(scope[0] == path and scope[3] == "modify", "Unexpected edit scope")
    symbol = scope[1]
    rows = [i for i in bundle.matrix.items if i.requirement_id in step.target_requirement_ids]
    rules = {i.matching_rule_id for i in rows}
    require(bool(rows) and len(rows) == len(rules) and rules <= RULES, "No closed recipe")
    (call_id,) = {op.call_site_id for i in rows for op in i.outbound_operations}
    (client,) = [v for v in cap.external_http_clients if v.call_site_id == call_id]
    (site,) = [
        s
        for s in idx.observations
        if s.evidence[0].file_path == path
        and s.evidence[0].line_start == client.evidence[0].line_start
    ]
    require(
        client.caller_symbol == symbol and _verified_client(cap, site, files) == client,
        "Reanalyse stale transport evidence",
    )
    (method,) = [
        m for m in idx.symbols if m.path == path and m.name == symbol and m.kind == "method"
    ]
    (ep,) = [
        e for e in bundle.spec.endpoints if e.method.upper() == "GET" and e.path == site.path_shape
    ]
    require(not ep.auth_scheme_names and not ep.request_body, "Manual authentication/body review")
    member = None
    schema = {}
    if RESPONSE in rules:
        require(client.curl_defect and client.curl_defect.unchecked_property, "Missing consumer")
        member = client.curl_defect.unchecked_property if client.curl_defect else None
        (ok,) = [r for r in ep.responses if r.status_code == "200"]
        schema = ok.schemas_by_content_type["application/json"]
    hunks = render(
        files[path],
        method.start,
        method.end,
        site,
        member,
        schema,
        encode=ENCODING in rules,
        observed=observed,
    )
    references = []
    if "class_case" in observed:
        require(RESPONSE in rules, "Only repair referenced model reads on the response path")
        lined = files[path].decode().splitlines(keepends=True)
        for line in lined[method.start - 1 : method.end]:
            m = re.fullmatch(
                r"\s*[\w$]+\s*=\s*\\([A-Za-z_][\w\\]+)::(?:where|paginate)\([^\n;]+\)(?:->first\(\))?;\s*",
                line,
            )
            if not m:
                continue
            matches = [
                c for c in idx.symbols if c.kind == "class" and c.name.casefold() == m[1].casefold()
            ]
            if len(matches) != 1 or m[1] == matches[0].name:
                continue
            cls = matches[0]
            require(
                cls.path in files
                and "extends Illuminate\\Database\\Eloquent\\Model" in cls.links
                and any(
                    x.kind == "import" and x.path == path and x.name == cls.name
                    for x in idx.symbols
                )
                and any(
                    x.path == cls.path and x.sha256 == bundle.manifest[cls.path] for x in idx.files
                ),
                "Model declaration unverified",
            )
            require(
                all(line not in h.replace_block or line in h.search_block for h in hunks),
                "Case edit depends on generated code",
            )
            hunks.append(
                PatchHunk(search_block=line, replace_block=line.replace(m[1], cls.name, 1))
            )
            references.append(cls.model_dump(mode="json"))
        require(references, "No verified model reference to repair")
    request = StructuredPatchRequest(
        patches=[
            ModifyFile(
                operation="modify",
                file_path=path,
                expected_before_sha256=bundle.manifest[path],
                hunks=hunks,
            )
        ]
    )
    # The existing validator needs only blob(oid). This adapter never calls Git.
    changes = validate_patches(
        cast(ExecutionGit, _ReadOnlyBlobs(files)), bundle.manifest, step, [], request, []
    )
    after = changes[path]
    require(
        set(changes) == {path} and not audit(files[path], after),
        "Unexpected file, new destination, credential or sink",
    )
    proof = canonical(
        dict(
            version="repair-1.29",
            review="isolated proposal only",
            snapshot=cap.snapshot_hash,
            contract=bundle.spec.doc_bundle_hash,
            reason=step.description,
            operation=client.target_url_or_expr,
            method=client.http_method,
            requirements=step.target_requirement_ids,
            dependencies=step.depends_on,
            evidence={
                i.requirement_id: [e.model_dump(mode="json") for e in i.code_evidence] for i in rows
            },
            tests=[c.model_dump(mode="json") for c in rec.checks],
            expected=step.acceptance_criteria,
            risk="Review exception propagation and record boundaries. No retries.",
            rollback="Use an independently verified pristine copy. Never overwrite a changed tree.",
            references=references,
            observed=sorted(observed),
            probe_sha256=probe_hash,
            symbol=symbol,
            lines=[method.start, method.end],
            files=[path],
        )
    )
    return Candidate(
        pin, step.step_id, symbol, request.model_dump_json().encode(), proof, digest(after)
    )
