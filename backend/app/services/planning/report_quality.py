"""Validate the deterministic report projection separately from provider critique."""
import re
from collections import Counter
from typing import Any

from app.core.errors import ValidationDomainError
from app.schemas.ai import IntegrationPlanDraft
from app.schemas.planning import GapItem, GapMatrix
from app.services.planning.plan_review import implementation_summary


def operations(matrix: GapMatrix) -> dict[str, list[GapItem]]:
    groups: dict[str, list[GapItem]] = {
        i.service_spec_fact.fact_key: [] for i in matrix.items
        if i.service_spec_fact.spec_section == "endpoints"
    }
    for item in matrix.items:
        key = item.service_spec_fact.fact_key
        op = max((k for k in groups if key == k or key.startswith(k + " ")),
                 key=len, default="")
        if op:
            groups[op].append(item)
    return groups


def require(ok: object, message: str) -> None:
    if not ok:
        raise ValidationDomainError("Plan report check failed. " + message)


def check_draft(matrix: GapMatrix, draft: IntegrationPlanDraft) -> None:
    review = draft.plan_review
    if not review:
        return  # Historical plans predate the disposition contract.
    items = {i.requirement_id: i for i in matrix.items}
    counts: Counter[str] = Counter(i.status for i in matrix.items)
    require(len(items) == len(matrix.items) == matrix.summary.total_requirements,
            "Duplicate or missing requirement IDs.")
    for status, count in matrix.summary.model_dump(exclude={"total_requirements"}).items():
        require(counts[status] == count, f"Recount {status}.")
    rows = {d.requirement_id: d for d in review.dispositions}
    expected = {rid for rid,i in items.items() if i.actionable}
    require(len(rows) == len(review.dispositions) and set(rows) == expected,
            f"Reconcile disposition IDs {sorted(expected ^ rows.keys())} and remove duplicates.")
    steps = {step.step_id: step for step in draft.api_integration_steps}
    require(len(steps) == len(draft.api_integration_steps) == len(review.steps)
            and set(steps) == {r.step_id for r in review.steps},
            "Step count disagrees with review.")
    order = {sid: step.step_order for sid, step in steps.items()}
    require(len(set(order.values())) == len(order), "Duplicate step order.")
    ancestors: dict[str, set[str]] = {}
    for step in sorted(steps.values(), key=lambda s: s.step_order):
        require(all(dep in ancestors for dep in step.depends_on),
                f"{step.step_id} references a missing or reversed dependency.")
        ancestors[step.step_id] = set(step.depends_on).union(
            *(ancestors[dep] for dep in step.depends_on)
        )
    for edge in review.prerequisites:
        require(edge.requirement_id in rows and edge.prerequisite_id in rows,
                "Unknown prerequisite requirement.")
        child = rows[edge.requirement_id].step_id
        parent = rows[edge.prerequisite_id].step_id
        if child:
            require(parent == child or parent in ancestors.get(child, set()),
                    f"{child} lacks its prerequisite.")
    targets = Counter(rid for step in steps.values() for rid in step.target_requirement_ids)
    for rid, row in rows.items():
        linked = row.kind == "implementation"
        require(targets[rid] == int(linked) and (
            (row.step_id in steps and rid in steps[row.step_id].target_requirement_ids)
            if linked else bool(row.reason and row.reason.strip()) and not row.step_id
        ), f"{rid} needs one step or a documented review decision.")
    require(set(targets) <= expected, "A step targets an unrelated requirement.")
    groups = operations(matrix)
    by_id = {i.requirement_id: op for op,group in groups.items() for i in group}
    for record in review.steps:
        step = steps[record.step_id]
        if not step or not step.acceptance_criteria or not record.checks:
            raise ValidationDomainError(f"Verify acceptance checks for {record.step_id}.")
        require(Counter(c.requirement_id for c in record.checks)
                == Counter(step.target_requirement_ids),
                f"{step.step_id} lacks a requirement-specific test.")
        require(all(any(c.expected_result in criterion for criterion in step.acceptance_criteria)
                    for c in record.checks), f"{step.step_id} acceptance differs from its checks.")
        require({s.file_path for s in record.scope} == set(step.affected_files)
                and Counter(s.requirement_id for s in record.scope)
                == Counter(step.target_requirement_ids), f"{step.step_id} scope differs.")
        for scope in record.scope:
            require(scope.file_path in step.affected_files and scope.symbol
                    and scope.requirement_id in step.target_requirement_ids,
                    f"{step.step_id} scope does not match step evidence.")
        for rid, guide in record.guidance.items():
            require(rid in step.target_requirement_ids, f"{rid} is unrelated to this step.")
            op = by_id.get(rid)
            if not op:
                continue
            require(guide.operation == op and rid in step.target_requirement_ids,
                    f"{rid} uses guidance from another operation.")
            codes = {str(code) for i in groups[op]
                     if i.service_spec_fact.spec_section == "endpoints.responses"
                     for code in i.service_spec_fact.details_json.get("status_codes", [])}
            for example in guide.examples:
                for nested in re.findall(r"'(\w+)'\s*=>\s*\[", example):
                    for original in guide.source_lines:
                        if re.match(rf"'{nested}'\s*=>\s*\[", original):
                            for field, variable in re.findall(r"'(\w+)'\s*=>\s*(\$\w+)", original):
                                require(re.search(rf"'{field}'\s*=>\s*"
                                                  + re.escape(variable) + r"\b", example),
                                        f"{rid} loses existing {nested}.{field}.")
            lines = [*guide.responses, *guide.instructions, *guide.testing]
            if len({by_id.get(k) for k in step.target_requirement_ids}) == 1:
                lines.extend([step.description, *step.acceptance_criteria])
            for line in lines:
                for token in re.findall(r"\bHTTP\s+(\d{3}(?:,\s*\d{3})*)", line):
                    require(not codes or set(re.split(r",\s*", token)) <= codes,
                            f"{rid} cites HTTP {token} outside {op}.")
    if review.operation_evidence:
        investigations = sum(d.kind == "investigation" for d in rows.values())
        require(draft.executive_summary == implementation_summary(len(steps), investigations),
                "Executive summary disagrees with step and investigation counts.")


def check_export(matrix: GapMatrix, plan: Any) -> None:
    check_draft(matrix, plan.plan_json)
    require(plan.snapshot_hash == matrix.snapshot_hash, "Repository snapshots differ.")
    if plan.status == "approved" and not plan.is_stale:
        require(getattr(plan, "latest_decision", None) == "approved",
                "Approval is absent from the decision ledger.")
    if plan.status == "ready_for_review":
        require(getattr(plan, "latest_decision", None) != "approved",
                "Review status contradicts the approval ledger.")
    saved = {s.step_id: s for s in plan.steps}
    require(len(saved) == len(plan.steps) == len(plan.plan_json.api_integration_steps),
            "Persisted step count differs from the draft.")
    for step in plan.plan_json.api_integration_steps:
        row = saved.get(step.step_id)
        require(row and row.title == step.title and row.description == step.description
                and row.target_requirement_ids_json == step.target_requirement_ids
                and row.acceptance_criteria_json == step.acceptance_criteria
                and row.affected_files_json == step.affected_files
                and row.depends_on_json == step.depends_on,
                f"Stored step {step.step_id} differs from reviewed content.")
