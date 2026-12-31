"""Structured critique claims and deterministic verification against a pinned plan projection."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.ai import IntegrationPlanDraft
from app.services.ai.context_builder import _scrub_untrusted_text
from app.services.planning.error_contracts import asks_for_schema, error_contract, runtime_question
from app.services.planning.plan_review import PlanFacts, needs_investigation, validation_assertions

FindingKind = Literal[
    "missing_disposition",
    "unsupported_scope",
    "dependency",
    "unnecessary_change",
    "behavior_check",
    "blocked_implementation",
    "proposed_deferral",
    "unsupported_deferral",
    "investigation",
    "unbound_blocking_question",
    "unsupported_symbol",
    "known_error_schema",
    "runner_mismatch",
    "missing_reference",
]


class FindingClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: FindingKind
    requirement_id: str
    step_id: str | None = None
    file_path: str | None = None

    def identity(self) -> tuple[str, str, str | None, str | None]:
        return self.kind, self.requirement_id, self.step_id, self.file_path


class CriticReply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    findings: list[FindingClaim] = Field(max_length=100)


class VerifiedFinding(FindingClaim):
    severity: Literal["blocking", "suggestion"]
    resolution: Literal["refine", "human", "compiler_resolved", "reported"]


class ReviewPacket(BaseModel):
    """Only structured, pinned identifiers and plan signals are sent to the critic."""

    model_config = ConfigDict(extra="forbid")

    scope: dict[str, list[str]]
    dispositions: dict[str, str]
    steps: dict[str, list[str]]
    files: dict[str, list[str]]
    dependencies: dict[str, list[str]]
    order: dict[str, int]
    specific_checks: dict[str, bool]
    prerequisites: list[tuple[str, str]]
    questions: list[str]
    blocked_steps: dict[str, str]
    unbound_blocking_question: bool
    pinned_symbols: dict[str, list[tuple[str, str, str]]]
    compiled_symbols: list[tuple[str, str, str, str, str]]
    unresolved_operations: list[str] = Field(default_factory=list)
    operation_call_sites: dict[str, list[str]] = Field(default_factory=dict)
    operation_ids: dict[str, str] = Field(default_factory=dict)
    implementation_context: dict[str, list[str]] = Field(default_factory=dict)
    lifecycle_violations: list[str] = Field(default_factory=list, exclude_if=lambda x: not x)
    unsupported_guidance: dict[str, str] = Field(default_factory=dict)
    proposed_decision_keys: dict[str, str | None] = Field(default_factory=dict)
    pinned_human_decisions: dict[str, dict[str, str]] = Field(default_factory=dict)
    compiled_deferral_reasons: dict[str, str] = Field(default_factory=dict)
    error_contracts: dict[str, str] = Field(default_factory=dict)
    draft_questions: dict[str, list[str]] = Field(default_factory=dict)
    final_questions: dict[str, list[str]] = Field(default_factory=dict)
    declared_runner: str | None = None
    plan_runner: str = ""
    existing_targets: dict[str, list[str]] = Field(default_factory=dict)
    referenced_targets: list[str] = Field(default_factory=list)


def project_review(
    candidate: IntegrationPlanDraft, compiled: IntegrationPlanDraft, facts: PlanFacts
) -> ReviewPacket:
    review = compiled.plan_review
    if review is None:
        raise ValueError("Cannot project a plan without its review record.")
    implementation_ids = {
        row.requirement_id: row.step_id
        for row in review.dispositions
        if row.kind == "implementation" and row.step_id is not None
    }
    records = {step.step_id: step for step in review.steps}
    contracts = {
        r.requirement_id: _scrub_untrusted_text(contract, max_len=580)
        for r in review.dispositions if r.kind == "investigation"
        and (contract := error_contract(facts, r.requirement_id))
    }

    def questions(plan: IntegrationPlanDraft) -> dict[str, list[str]]:
        result: dict[str, list[str]] = {}
        for q in plan.open_questions:
            if q.related_requirement_id in contracts and q.related_requirement_id:
                result.setdefault(q.related_requirement_id, []).append(
                    _scrub_untrusted_text(q.question, max_len=600)
                )
        return result

    def verified_create(rid: str) -> bool:
        target = facts.endpoint_targets.get(rid)
        saved = records.get(implementation_ids.get(rid, ""))
        return bool(
            target and saved and not facts.operation_evidence[rid].calls
            and saved.scope == [target.scope] and saved.supporting_tests == [target.test]
            and target.proposal in compiled.proposed_file_changes
        )

    return ReviewPacket(
        lifecycle_violations=[
            rid for rid, item in facts.actionable.items()
            if item.matching_rule_id in {"RULE-FLOW-DIAGNOSTIC", "RULE-FLOW-SUCCESS"}
            and rid in implementation_ids
            and not any(
                check.requirement_id == rid
                and item.recommended_next_action in check.expected_result
                and any(scope.requirement_id == rid and scope.symbol == anchor.symbol
                        and scope.file_path == anchor.file_path for scope in record.scope
                        for anchor in facts.scope_by_requirement.get(rid, ()))
                for sid, record in records.items() if sid == implementation_ids[rid]
                for check in record.checks
            )
        ],
        error_contracts=contracts,
        draft_questions=questions(candidate),
        final_questions=questions(compiled),
        declared_runner=facts.declared_runner,
        plan_runner=_scrub_untrusted_text(compiled.testing_strategy.framework_test_runner),
        existing_targets={
            rid: sorted({s.file_path for s in records[sid].scope
                         if s.requirement_id == rid and s.file_path in facts.repository_files})
            for rid, sid in implementation_ids.items() if sid in records
        },
        referenced_targets=[r.file_path for r in compiled.existing_files_to_reference],
        unsupported_guidance={
            rid: sid for rid, sid in implementation_ids.items()
            if rid in facts.guidance and (
                sid not in records or records[sid].guidance.get(rid) != facts.guidance[rid]
                or not facts.guidance[rid].testing
                or not facts.guidance[rid].instructions
                or not facts.guidance[rid].related
                or facts.guidance[rid].operation != facts.operation_evidence[rid].operation
            )
        },
        implementation_context={
            rid: [_scrub_untrusted_text(note) for note in (
                guide.operation, guide.authentication, *guide.current[:4], *guide.related[:3],
                *guide.responses[:3], *guide.testing[:3], *guide.instructions[:2],
                *guide.examples[:2],
                *(note for note in guide.testing[3:12] if any(
                    flag in note for flag in ("calls retry", "calls save", "calls validated",
                                              "Job caller", "Existing test candidate")
                )),
            )]
            for rid, guide in facts.guidance.items() if rid in implementation_ids
        },
        operation_ids={
            rid: evidence.operation_id for rid, evidence in facts.operation_evidence.items()
            if evidence.operation_id is not None
        },
        proposed_decision_keys={
            row.requirement_id: row.decision_key for row in candidate.deferral_proposals
        },
        pinned_human_decisions=facts.human_decisions,
        compiled_deferral_reasons={
            row.requirement_id: row.reason for row in review.dispositions
            if row.kind == "deferral_proposed"
        },
        unresolved_operations=sorted(
            rid for rid in facts.operation_evidence
            if rid in facts.actionable and (
                needs_investigation(rid, facts) or (
                    len(facts.scope_by_requirement.get(rid, ())) != 1
                    and not verified_create(rid)
                )
            )
        ),
        operation_call_sites={
            rid: [call.call_site_id for call in evidence.calls if call.mapping == "verified"]
            for rid, evidence in facts.operation_evidence.items() if rid in facts.actionable
        },
        scope={
            rid: sorted(
                {
                    *(anchor.file_path for anchor in facts.scope_by_requirement.get(rid, ())),
                    *(
                        scope.file_path
                        for step in review.steps
                        for scope in step.scope
                        if scope.requirement_id == rid
                    ),
                }
            )
            for rid in facts.actionable
        },
        dispositions={row.requirement_id: row.kind for row in review.dispositions},
        steps={
            step.step_id: step.target_requirement_ids for step in candidate.api_integration_steps
        },
        files={step.step_id: step.affected_files for step in candidate.api_integration_steps},
        dependencies={step.step_id: step.depends_on for step in candidate.api_integration_steps},
        order={step.step_id: step.step_order for step in candidate.api_integration_steps},
        specific_checks={
            step.step_id: all(
                any(
                    not criterion.startswith("Verify the documented requirement:")
                    and all(
                        value.split(":", 1)[1].casefold() in criterion.casefold()
                        for value in assertions
                    )
                    for criterion in step.acceptance_criteria
                )
                for rid in step.target_requirement_ids
                if rid in implementation_ids
                for assertions in (
                    validation_assertions(facts.actionable[rid], facts.operation_keys[rid]),
                )
            )
            for step in candidate.api_integration_steps
        },
        prerequisites=[(edge.requirement_id, edge.prerequisite_id) for edge in facts.prerequisites],
        questions=sorted(
            {
                q.related_requirement_id
                for q in candidate.open_questions
                if q.related_requirement_id is not None
            }
        ),
        blocked_steps={
            q.related_requirement_id: implementation_ids[q.related_requirement_id]
            for q in compiled.open_questions
            if q.blocking and q.related_requirement_id in implementation_ids
        },
        unbound_blocking_question=any(
            q.blocking and q.related_requirement_id is None for q in compiled.open_questions
        ),
        pinned_symbols={
            rid: [(anchor.file_path, anchor.symbol, anchor.evidence_id) for anchor in anchors]
            for rid, anchors in facts.scope_by_requirement.items()
        },
        compiled_symbols=[
            (scope.requirement_id, step.step_id, scope.file_path, scope.symbol, scope.evidence_id)
            for step in review.steps
            for scope in step.scope
            if scope.action == "modify"
        ],
    )


def inspect_packet(packet: ReviewPacket) -> list[VerifiedFinding]:
    """Identify factual issues. Severity and resolution are assigned by the server."""
    findings: dict[tuple[str, str, str | None, str | None], VerifiedFinding] = {}

    def add(
        kind: FindingKind,
        rid: str,
        sid: str | None = None,
        path: str | None = None,
        *,
        resolution: Literal[
            "refine", "human", "compiler_resolved", "reported"
        ] = "compiler_resolved",
    ) -> None:
        row = VerifiedFinding(
            kind=kind,
            requirement_id=rid,
            step_id=sid,
            file_path=path,
            resolution=resolution,
            severity="blocking" if resolution in {"refine", "human"} else "suggestion",
        )
        findings[row.identity()] = row

    for rid in packet.lifecycle_violations:
        add("unsupported_scope", rid, resolution="human")
    for rid, contract in packet.error_contracts.items():
        final = packet.final_questions.get(rid, [])
        if not final or any(q != runtime_question(contract, q) for q in final):
            add("known_error_schema", rid, resolution="refine")
        elif any(asks_for_schema(q) for q in packet.draft_questions.get(rid, [])):
            add("known_error_schema", rid)
    for rid, paths in packet.existing_targets.items():
        if (packet.declared_runner
                and packet.declared_runner.lower() not in packet.plan_runner.lower()):
            add("runner_mismatch", rid, resolution="refine")
        for missing in sorted(set(paths) - set(packet.referenced_targets)):
            add("missing_reference", rid, path=missing, resolution="reported")
    targeted = {rid for ids in packet.steps.values() for rid in ids}
    valid_deferrals = {
        rid: decision for rid, key in packet.proposed_decision_keys.items()
        if key is not None
        and (decision := packet.pinned_human_decisions.get(rid, {}).get(key)) is not None
    }
    for rid in sorted(packet.proposed_decision_keys.keys() - valid_deferrals.keys()):
        add("unsupported_deferral", rid)
    unresolved = set(packet.unresolved_operations)
    for rid, disposition in packet.dispositions.items():
        if rid in unresolved and disposition == "implementation":
            add("unsupported_scope", rid, resolution="human")
        if disposition == "investigation":
            add("investigation", rid, resolution="reported")
        elif disposition == "deferral_proposed":
            if (
                rid in valid_deferrals
                and packet.compiled_deferral_reasons.get(rid) == valid_deferrals[rid]
            ):
                add("proposed_deferral", rid, resolution="human")
            else:
                add("unsupported_deferral", rid, resolution="human")
        if (
            disposition in {"implementation", "investigation"}
            and rid not in targeted
            and rid not in packet.questions
        ):
            add("missing_disposition", rid)
    for sid, ids in packet.steps.items():
        actionable = [rid for rid in ids if rid in packet.dispositions]
        for rid in ids:
            if rid not in packet.dispositions:
                add("unnecessary_change", rid, sid)
        if not actionable:
            continue
        scope = {path for rid in actionable for path in packet.scope[rid]}
        for rid in actionable:
            if rid in unresolved:
                add("unsupported_scope", rid, sid)
            if packet.dispositions[rid] == "implementation" and not set(packet.files[sid]) & set(
                packet.scope[rid]
            ):
                add("unsupported_scope", rid, sid)
        for path in sorted(set(packet.files[sid]) - scope):
            add("unsupported_scope", actionable[0], sid, path)
        if not packet.specific_checks[sid]:
            for rid in actionable:
                if packet.dispositions[rid] == "implementation":
                    add("behavior_check", rid, sid)
        for dep in packet.dependencies[sid]:
            if dep not in packet.order or packet.order[dep] >= packet.order[sid]:
                add("dependency", actionable[0], sid)
        ancestors: set[str] = set()
        pending = list(packet.dependencies[sid])
        while pending:
            dep = pending.pop()
            if dep in packet.dependencies and dep not in ancestors:
                ancestors.add(dep)
                pending.extend(packet.dependencies[dep])
        for rid, prerequisite in packet.prerequisites:
            if (
                rid in ids
                and prerequisite not in ids
                and not any(
                    prerequisite in packet.steps[dep] and packet.order[dep] < packet.order[sid]
                    for dep in ancestors
                )
            ):
                add("dependency", rid, sid)
    for rid, sid in packet.blocked_steps.items():
        add("blocked_implementation", rid, sid, resolution="refine")
    for rid, sid in packet.unsupported_guidance.items():
        add("unsupported_scope", rid, sid, resolution="refine")
    if packet.unbound_blocking_question:
        add("unbound_blocking_question", "", resolution="human")
    for rid, sid, path, symbol, evidence in packet.compiled_symbols:
        if (path, symbol, evidence) not in packet.pinned_symbols.get(rid, []):
            add("unsupported_symbol", rid, sid, path, resolution="human")
    return list(findings.values())


def verify_critique(packet: ReviewPacket, reply: CriticReply) -> tuple[list[VerifiedFinding], int]:
    """Provider findings are accepted only when independently reproduced."""
    verified = {row.identity(): row for row in inspect_packet(packet)}
    claims = {row.identity() for row in reply.findings}
    accepted = [
        row for key, row in verified.items()
        if key in claims or row.severity == "blocking"
        or row.kind in {"known_error_schema", "missing_reference"}
    ]
    return accepted, len(claims - verified.keys())
