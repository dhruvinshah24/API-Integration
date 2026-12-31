"""Compile evidence-backed, executable scope for any structured planning provider."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath

from app.core.logging import redact_string
from app.schemas.ai import (
    ApprovedPlanDeferral,
    IntegrationPlanDraft,
    PlanFileScope,
    PlanReviewRecord,
    PlanStepDraft,
    PlanStepReview,
    ProposedFileChangeDraft,
    RequirementDisposition,
    SupportingTestScope,
)
from app.services.ai.base import AIProvenanceError
from app.services.execution_patch import safe_php_path
from app.services.planning import curl_repairs
from app.services.planning.error_contracts import error_contract, runtime_question
from app.services.planning.plan_review import (
    PlanFacts,
    implementation_summary,
    needs_investigation,
    operation_label,
    planned_behavior_check,
    validate_plan_review,
)


@dataclass(frozen=True, slots=True)
class GroundedChange:
    scope: PlanFileScope
    proposal: ProposedFileChangeDraft | None = None


def _mapping_check(label: str, details: dict[str, object]) -> str:
    paths = details.get("postman_input_paths")
    groups: dict[str, list[str]] = {}
    if isinstance(paths, dict):
        for key, item in paths.items():
            if not isinstance(item, dict) or not re.fullmatch(r"[\w.\[\]-]{1,64}", key):
                continue
            rule = item.get("x-postman-requirement")
            kind = {"yes": "Required", "optional": "Optional", "conditional": "Conditional"}.get(
                str(rule), "Unconfirmed"
            )
            if isinstance(rule, str) and re.fullmatch(r"either \w+ or \w+", rule):
                kind = "Alternative"
                key = f"{key} ({rule})"
            elif kind == "Conditional":
                guard = item.get("x-postman-condition")
                if isinstance(guard, str) and re.fullmatch(r"mandatory if \w+ = \w+", guard):
                    key += f" ({guard})"
            groups.setdefault(kind, []).append(key)
    fields = details.get("all_fields")
    if not groups and isinstance(fields, list):
        groups["Inputs to verify"] = [s for s in fields if isinstance(s, str)
                                      and re.fullmatch(r"\w{1,64}", s)]
    checks = ". ".join(f"{key} · {', '.join(values)}" for key, values in groups.items() if values)
    if len(checks) > 560:
        checks = "Review the full field inventory in Gap Analysis"
    return redact_string(
        f"{label}: {checks + '. ' if checks else ''}Trace each value to an authorized source. "
        "Check encoding and guards before dispatch. Omit unconfirmed fields and test missing "
        "inputs and conditional branches offline. Never log the payload."
    )[:1000]


def _investigation_reason(rid: str, reason: str, facts: PlanFacts) -> str:
    item = facts.actionable[rid]
    fact = item.service_spec_fact
    operation = facts.operation_keys.get(rid)
    label = operation_label(rid, facts)
    if facts.endpoint_targets:
        if fact.spec_section == "auth_schemes":
            return "Confirm credential source and which operations need each scheme before use."
        if fact.spec_section == "base_urls":
            return "Confirm the server origin and deployment configuration before binding URLs."
        if fact.spec_section == "endpoints.request" and label:
            return _mapping_check(label, fact.details_json)
        if fact.spec_section == "endpoints.responses.schemas":
            return (
                f"{label}: Check the documented error schema against actual parsing and "
                "failure propagation. No production handler was established."
            )
        if fact.spec_section == "endpoints.auth" and item.status == "missing":
            return f"{label}: Verify token sourcing and header placement before enabling dispatch."
    if item.matching_rule_id == "RULE-REQUEST-TRACE":
        return redact_string(f"{label or fact.fact_key} · {item.recommended_next_action}")[:1000]
    if item.matching_rule_id in {
        "RULE-PROVIDER-CONDITIONAL", "RULE-REQUEST-OBSERVATION"
    }:
        return redact_string(item.recommended_next_action)[:1000]
    if not label or operation is None:
        return reason
    endpoint = facts.documented_endpoints.get(operation)
    if item.matching_rule_id == "RULE-RESP-VERIFY-GUARD":
        return redact_string(f"{label} · {item.recommended_next_action}")[:1000]
    if fact.spec_section == "required_headers":
        header = fact.details_json.get("header_name", "required header")
        handoff = facts.operation_evidence.get(rid)
        if handoff and not any(call.mapping == "verified" for call in handoff.calls):
            return (
                f"{label}: Confirm the entry point, consuming request and destination, "
                f"then verify the source and outbound propagation of {header}."
            )
        if str(header).casefold() == "idempotency-key":
            return (
                f"{label}: Verify Idempotency-Key sourcing, reuse for retries of the same "
                "request, and documented conflict behavior."
            )
        return f"{label}: Verify the source and outbound propagation of {header}."
    if fact.spec_section == "endpoints.responses" and endpoint and "success path" not in reason:
        outcomes = "; ".join(
            f"HTTP {r.status_code} {r.description or 'documented response'}"
            for r in endpoint.responses
        )
        if outcomes:
            guide = facts.guidance.get(rid)
            if guide and any("Response handling ·" in line for line in guide.related):
                return redact_string(
                    f"{label}: A caller already checks the response. Use HTTP fakes to verify "
                    f"each branch before proposing edits. Check {outcomes.rstrip('.')}."
                )[:1000]
            message = f"{label}: Verify distinct handling for {outcomes.rstrip('.')}."
            return redact_string(message)[:1000]
    return reason


def _choose_scope(rid: str, draft: IntegrationPlanDraft, facts: PlanFacts) -> GroundedChange | None:
    if target := facts.endpoint_targets.get(rid):
        return GroundedChange(target.scope.model_copy(), target.proposal.model_copy(deep=True))
    anchors = facts.scope_by_requirement.get(rid, ())
    distinct_scopes = {
        (a.file_path, a.symbol, a.evidence_id if rid in facts.operation_evidence else None)
        for a in anchors
    }
    if len(distinct_scopes) == 1:
        anchor = anchors[0]
        return GroundedChange(
            PlanFileScope(
                requirement_id=rid,
                file_path=anchor.file_path,
                action="modify",
                symbol=anchor.symbol,
                evidence_id=anchor.evidence_id,
            )
        )
    if (
        anchors or rid in facts.operation_evidence
        or facts.actionable[rid].service_spec_fact.spec_section != "endpoints"
    ):
        return None
    proposals = [
        change
        for change in draft.proposed_file_changes
        if change.action == "create"
        and change.requirement_ids == [rid]
        and safe_php_path(change.file_path)
        and change.file_path.casefold() not in {p.casefold() for p in facts.repository_files}
    ]
    if len(proposals) != 1:
        return None
    (proposal,) = proposals
    path = PurePosixPath(proposal.file_path)
    matching = []
    for anchor in facts.provider_client_anchors:
        namespace = anchor.symbol.split("::", 1)[0].rpartition("\\")[0]
        if namespace and PurePosixPath(anchor.file_path).parent == path.parent:
            matching.append((namespace, anchor))
    if len({namespace for namespace, _ in matching}) != 1:
        return None
    namespace, anchor = matching[0]
    return GroundedChange(
        PlanFileScope(
            requirement_id=rid,
            file_path=proposal.file_path,
            action="create",
            symbol=f"{namespace}\\{path.stem}",
            evidence_id=anchor.evidence_id,
        ),
        proposal,
    )


def compile_reviewed_plan(
    draft: IntegrationPlanDraft,
    facts: PlanFacts,
    *,
    trusted_deferrals: tuple[ApprovedPlanDeferral, ...] = (),
    implementation_targets: frozenset[str] = frozenset(),
    supporting_tests: tuple[SupportingTestScope, ...] = (),
    discovered_tests: tuple[SupportingTestScope, ...] = (),
) -> IntegrationPlanDraft:
    """Derive executable steps from pinned facts, then verify the serialized plan contract."""
    deferred = {row.requirement_id: row for row in trusted_deferrals}
    proposals = {row.requirement_id: row for row in draft.deferral_proposals}
    if (
        len(proposals) != len(draft.deferral_proposals)
        or proposals.keys() - facts.actionable.keys()
    ):
        raise AIProvenanceError(
            "Deferral proposals must uniquely reference actionable requirements."
        )
    supported_deferrals = {
        rid: decision for rid, proposal in proposals.items()
        if proposal.decision_key is not None
        and (decision := facts.human_decisions.get(rid, {}).get(proposal.decision_key)) is not None
    }
    changes: dict[str, GroundedChange] = {}
    reasons: dict[str, str] = {}
    if implementation_targets - facts.actionable.keys():
        raise AIProvenanceError("Implementation selection must reference current actionable gaps.")
    for rid, item in facts.actionable.items():
        if rid in deferred or rid in supported_deferrals:
            continue
        if needs_investigation(rid, facts):
            if item.matching_rule_id == "RULE-EP-EXTEND-HEADERS":
                header_ids = sorted(
                    other
                    for other, header in facts.actionable.items()
                    if header.service_spec_fact.spec_section == "required_headers"
                    and facts.operation_keys.get(other) == facts.operation_keys.get(rid)
                )
                reasons[rid] = (
                    "The outbound call exists. Review its header dispositions individually"
                    + (f" ({', '.join(header_ids)})." if header_ids else ".")
                )
            elif rid in facts.unbound_success_continuations:
                reasons[rid] = (
                    "Identify the downstream operation before enabling this success path."
                )
            else:
                reasons[rid] = redact_string(item.recommended_next_action)
            continue
        if implementation_targets and rid not in implementation_targets:
            reasons[rid] = (
                f"{operation_label(rid, facts)} is outside the requested implementation scope. "
                "Review this requirement separately."
            )
            continue
        if (change := _choose_scope(rid, draft, facts)) is not None:
            changes[rid] = change
        else:
            label = operation_label(rid, facts)
            reasons[rid] = (
                f"Trace {label} to its outbound call. Verify the receiver, effective HTTP method, "
                "target, and source file, location and PHP method or helper."
                if label else "Identify an eligible PHP file and symbol in the pinned repository."
            )

    parents: dict[str, set[str]] = defaultdict(set)
    for edge in facts.prerequisites:
        parents[edge.requirement_id].add(edge.prerequisite_id)
    while blocked := {rid for rid in changes if parents[rid] - changes.keys()}:
        for rid in sorted(blocked):
            missing = ", ".join(sorted(parents[rid] - changes.keys()))
            continuation_blocked = any(
                edge.requirement_id == rid
                and edge.basis == "success_continuation"
                and edge.prerequisite_id not in changes
                for edge in facts.prerequisites
            )
            reasons[rid] = (
                "Resolve the downstream operation contract before enabling this success path: "
                f"{missing}."
                if continuation_blocked
                else f"Resolve the prerequisite requirements before implementation: {missing}."
            )
            if continuation_blocked:
                owners = ", ".join(
                    sorted({f"{a.file_path}::{a.symbol}" for a in facts.scope_by_requirement[rid]})
                )
                next_operations = sorted(
                    {
                        label
                        for edge in facts.prerequisites
                        if edge.requirement_id == rid
                        and edge.basis == "success_continuation"
                        and (label := operation_label(edge.prerequisite_id, facts)) is not None
                    }
                )
                reasons[rid] = (
                    f"{operation_label(rid, facts)}: Status handling is owned by {owners}. "
                    f"Resolve {', '.join(next_operations)} before enabling this success path. "
                    f"Unresolved prerequisites: {missing}."
                )[:1000]
            del changes[rid]

    resolved_tests = supporting_tests or tuple(
        scope for scope in discovered_tests if scope.requirement_id in changes
    )
    resolved_tests += tuple(
        target.test.model_copy(deep=True) for rid, target in facts.endpoint_targets.items()
        if rid in changes
    )
    steps: list[PlanStepDraft] = []
    reviews: list[PlanStepReview] = []
    step_for: dict[str, str] = {}
    pending = dict(changes)
    while pending:
        ready = [rid for rid in pending if parents[rid] <= step_for.keys()]
        if not ready:
            raise AIProvenanceError("Documented prerequisites do not permit an execution order.")
        for rid in ready:
            if rid not in pending:
                continue
            item = facts.actionable[rid]
            members = [rid]
            if rid in facts.correctable_method_conflicts:
                root_scope = pending[rid].scope
                members.extend(
                    other
                    for other, change in pending.items()
                    if facts.actionable[other].matching_rule_id == "RULE-EPAUTH-WRONG-METHOD"
                    and facts.operation_keys[other] == facts.operation_keys[rid]
                    and parents[other] == {rid}
                    and (change.scope.file_path, change.scope.symbol, change.scope.evidence_id)
                    == (root_scope.file_path, root_scope.symbol, root_scope.evidence_id)
                )
            if item.service_spec_fact.spec_section == "required_headers":
                members += [
                    other
                    for other in ready
                    if other != rid
                    and other in pending
                    and facts.actionable[other].service_spec_fact.spec_section == "required_headers"
                    and facts.operation_keys[other] == facts.operation_keys[rid]
                    and pending[other].scope.model_dump(exclude={"requirement_id"})
                    == pending[rid].scope.model_dump(exclude={"requirement_id"})
                ]
            if item.matching_rule_id in curl_repairs.RULES:
                members.extend(
                    other for other in ready if other != rid and other in pending
                    and facts.actionable[other].matching_rule_id in curl_repairs.RULES
                    and facts.operation_keys[other] == facts.operation_keys[rid]
                    and pending[other].scope.model_dump(exclude={"requirement_id"})
                    == pending[rid].scope.model_dump(exclude={"requirement_id"})
                )
                members.sort(key=lambda k: facts.actionable[k].matching_rule_id
                             == curl_repairs.RESPONSE)
            if item.matching_rule_id == "RULE-FLOW-DIAGNOSTIC":
                members.extend(
                    other for other in ready if other != rid and other in pending
                    and facts.actionable[other].matching_rule_id == item.matching_rule_id
                    and facts.operation_keys[other] == facts.operation_keys[rid]
                    and pending[other].scope.model_dump(exclude={"requirement_id"})
                    == pending[rid].scope.model_dump(exclude={"requirement_id"})
                )
            sid = f"STEP-{len(steps) + 1:02d}"
            scopes = [pending.pop(member).scope for member in members]
            checks = [planned_behavior_check(member, facts) for member in members]
            tests = [test for test in resolved_tests if test.requirement_id in members]
            title = (
                redact_string(item.recommended_next_action).strip()
                or "Implement documented behavior"
            )
            if item.matching_rule_id in curl_repairs.RULES:
                action = " and ".join(
                    "encode the query" if facts.actionable[m].matching_rule_id
                    == curl_repairs.ENCODING else "guard the response" for m in members
                )
                title = f"{operation_label(rid, facts)} · {action}."
            elif item.matching_rule_id == "RULE-RESP-TYPED-GUARDS":
                title = f"Verify the success body before saving for {operation_label(rid, facts)}."
            elif rid in facts.wrong_methods:
                title = (
                    f"Change existing {facts.wrong_methods[rid]} to {operation_label(rid, facts)}."
                )
            elif (evidence := facts.operation_evidence.get(rid)) and (
                evidence.missing_payload_fields
            ):
                title = f"Map missing request fields: {', '.join(evidence.missing_payload_fields)}."
            steps.append(
                PlanStepDraft(
                    step_id=sid,
                    step_order=len(steps) + 1,
                    title=title[:200],
                    description=" ".join(dict.fromkeys(
                        (f"{facts.guidance[member].operation} · {scope.symbol}. "
                         + " ".join(facts.guidance[member].instructions))
                        if member in facts.guidance else
                        redact_string(facts.actionable[member].requirement_description)
                        for member, scope in zip(members, scopes, strict=True)
                    ))[:1200],
                    depends_on=sorted(
                        {
                            step_for[parent]
                            for member in members
                            for parent in parents[member]
                            if parent not in members
                        }
                    ),
                    target_requirement_ids=members,
                    affected_files=sorted({scope.file_path for scope in scopes}),
                    acceptance_criteria=[
                        *(check.expected_result for check in checks),
                        *(line for key in members if key in facts.guidance
                          for line in facts.guidance[key].testing
                          if line.startswith(("Assert ", "HTTP "))),
                        *(
                            test.acceptance_by_method[method]
                            for test in tests for method in test.test_methods
                        ),
                    ],
                    doc_source_ids=sorted(
                        {
                            evidence.source_id
                            for member in members
                            for evidence in facts.actionable[member].doc_evidence
                        }
                    ),
                )
            )
            if target := facts.endpoint_targets.get(rid):
                steps[-1].title = target.title
                steps[-1].description = target.description
            reviews.append(PlanStepReview(
                step_id=sid, scope=scopes, checks=checks,
                supporting_tests=tests,
                guidance={
                    key: facts.guidance[key].model_copy(deep=True)
                    for key in members if key in facts.guidance
                },
            ))
            step_for.update(dict.fromkeys(members, sid))

    dispositions: list[RequirementDisposition] = []
    for rid in facts.actionable:
        if rid in deferred:
            row = RequirementDisposition(
                requirement_id=rid, kind="deferred", reason=deferred[rid].reason
            )
        elif rid in supported_deferrals:
            row = RequirementDisposition(
                requirement_id=rid,
                kind="deferral_proposed",
                reason=supported_deferrals[rid],
            )
        elif rid in step_for:
            row = RequirementDisposition(
                requirement_id=rid,
                kind="implementation",
                step_id=step_for[rid],
                reason=(facts.endpoint_targets[rid].proposal.summary
                        if rid in facts.endpoint_targets else
                        "The pinned repository has an evidence-backed PHP scope for this change."),
            )
        else:
            row = RequirementDisposition(
                requirement_id=rid,
                kind="investigation",
                reason=_investigation_reason(rid, reasons[rid], facts),
            )
        dispositions.append(row)

    scoped_paths = {scope.file_path for step in reviews for scope in step.scope}
    plan = draft.model_copy(
        update={
            "open_questions": [q.model_copy(deep=True) for q in draft.open_questions],
            "api_integration_steps": steps,
            "existing_files_to_reference": [
                reference
                for reference in draft.existing_files_to_reference
                if reference.file_path in scoped_paths
            ],
            "architecture_changes": [
                change
                for change in draft.architecture_changes
                if all(rid in step_for for rid in change.requirement_ids)
                and all(path in scoped_paths for path in change.code_files)
            ],
            "proposed_file_changes": [
                change.proposal for change in changes.values() if change.proposal is not None
            ],
            "deferral_proposals": [],
            "plan_review": PlanReviewRecord(
                analysis_notes=list(facts.analysis_notes),
                dispositions=dispositions,
                steps=reviews,
                prerequisites=list(facts.prerequisites),
                approved_deferrals=list(trusted_deferrals),
                operation_evidence={
                    rid: evidence.model_copy(deep=True)
                    for rid, evidence in facts.operation_evidence.items()
                },
            ),
        }
    )
    if facts.operation_evidence:
        plan.current_capabilities_summary = (
            "Operation evidence is static. The plan records verified call mapping, "
            "payload fields and validation guards separately. Runtime behavior remains unverified."
        )
        investigations = sum(row.kind == "investigation" for row in dispositions)
        plan.executive_summary = implementation_summary(len(steps), investigations)
        # Call-specific records supersede unverified provider descriptions of existing mappings.
        plan.request_response_mappings = []
    if facts.endpoint_targets:
        plan.current_capabilities_summary = (
            "Only offline request targets are scoped. There is no verified provider dispatch. "
            "Existing simulations are not provider support. Do not wire these classes to callers."
        )
        plan.testing_strategy = draft.testing_strategy.model_copy(deep=True)
        plan.testing_strategy.unit_tests = [s.description for s in steps]
        plan.testing_strategy.mock_integration_tests = [
            "No network in this slice. Test dispatch separately after resolving the contract."
        ]
        plan.testing_strategy.regression_scope = [
            f"{t.file_path} · {t.test_class}::{m}" for t in resolved_tests for m in t.test_methods
        ]
    if facts.guidance:
        plan.testing_strategy = draft.testing_strategy.model_copy(deep=True)
        plan.testing_strategy.unit_tests = [
            check.scenario for review in reviews for check in review.checks
        ]
        plan.testing_strategy.mock_integration_tests = list(dict.fromkeys(
            note for review in reviews for advice in review.guidance.values()
            for note in advice.testing
        ))
        plan.testing_strategy.regression_scope = [
            f"{test.file_path} · {test.test_class}::{method}"
            for review in reviews for test in review.supporting_tests
            for method in test.test_methods
        ]
    investigation_ids = {r.requirement_id for r in dispositions if r.kind == "investigation"}
    for question in plan.open_questions:
        key = question.related_requirement_id
        if key and key in investigation_ids and (contract := error_contract(facts, key)):
            question.question = runtime_question(contract, question.question)
            question.why_needed = (
                "The schema is documented. Verify actual parsing, failure propagation "
                "and state changes separately before proposing edits."
            )
    # Consolidate the question, never the original requirement dispositions.
    shared: dict[str, list[str]] = {}
    for rid in sorted(investigation_ids):
        gap = facts.actionable[rid]
        if gap.matching_rule_id != "RULE-PROVIDER-CONDITIONAL":
            continue
        for note in gap.uncertainty_notes:
            if note.startswith("Shared failure path "):
                shared.setdefault(note, []).append(rid)
    for note, group in shared.items():
        questions = [q for q in plan.open_questions if q.related_requirement_id in group]
        if len(questions) < 2 or len(note) + len(", ".join(group)) > 380:
            continue
        first = questions[0]
        first.question = (
            f"{note} Check {', '.join(group)} together. Does the caller need error.code "
            "alongside error.message? Test 4XX and 5XX with missing keys and non-JSON bodies."
        )
        first.why_needed = "Preserve existing exception mapping until caller needs are verified."
        first.blocking = any(q.blocking for q in questions)
        plan.open_questions = [q for q in plan.open_questions if q not in questions[1:]]
    if implementation_targets and step_for.keys() != implementation_targets:
        raise AIProvenanceError(
            "Requested implementation scope is ungrounded or has unresolved prerequisites."
        )
    validate_plan_review(
        plan, facts, trusted_deferrals=trusted_deferrals, supporting_tests=resolved_tests
    )
    return plan
