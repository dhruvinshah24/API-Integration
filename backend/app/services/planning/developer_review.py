"""Immutable developer design revisions. Nothing here creates executable plan records."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, ValidationDomainError
from app.core.logging import redact_dict, redact_string
from app.db.models.audit import AuditEvent
from app.schemas.capability_map import CapabilityMap
from app.schemas.planning import GapMatrix
from app.services.audit.service import AuditService
from app.services.planning.design_package import trace
from app.services.planning.first_pass import (
    LEGACY_VERSION,
    PREVIOUS_VERSION,
    V6,
    V7,
    V8,
    V9,
    MappedProposal,
)
from app.services.planning.first_pass import VERSION as FIRST_PASS_VERSION
from app.services.planning.laravel_design import LaravelDesign, SuggestedComponent
from app.services.planning.laravel_layout import VERSION, _available

EVENT = "planning.developer_review_recorded"
Record = dict[str, Any]


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    comment: str = Field(max_length=1600)


class ComponentChoice(Choice):
    role: str = Field(max_length=32)
    decision: Literal["pending", "confirmed", "rejected"]
    path: str = Field(min_length=1, max_length=220)
    responsibility: str = Field(min_length=1, max_length=1200)


class QuestionChoice(Choice):
    key: str = Field(max_length=64)
    decision: Literal["unresolved", "answered"]
    answer: str = Field(max_length=1000)


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    revision: int = Field(ge=0)
    action: Literal["save", "generate"]
    components: list[ComponentChoice] = Field(max_length=12)
    questions: list[QuestionChoice] = Field(max_length=256)


def _hash(data: Record) -> str:
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def prompts(design: LaravelDesign) -> list[Record]:
    """Explain questions using only pinned design evidence, never fill an answer."""
    result = []
    for n, question in enumerate(design.questions):
        lower = question.lower()
        sections = list(design.sections[1:])
        match = [s for s in sections if s.title.split(" · ")[-1] in question]
        if "source tree" in lower:
            reason = (
                "A namespace or a simulated call cannot establish ownership, access or test setup."
            )
            evidence = list(design.evidence)
        else:
            terms: tuple[str, ...] = ("required", "example", "success")
            reason = "Examples alone cannot establish the required fields or the success contract."
            if "spelling" in lower:
                reason = "Conflicting field names can cause silent data loss. Do not send both."
                terms = ("spelling", "related", "table")
            elif "invalid credentials" in lower:
                reason = "A credential failure and a server failure can require different handling."
                terms = ("401", "500", "credential")
            elif "discriminator" in lower:
                reason = "Confirm the controlling value before applying conditional validation."
                terms = ("conditional", "discriminator", "one of")
            evidence = []
            for section in match or sections:
                facts = [a for a in section.actions if any(t in a.lower() for t in terms)]
                if match or facts:
                    evidence.append(section.title)
                    evidence.extend(a for a in section.actions if a.startswith("Contract source"))
                    evidence.extend(facts[:3])
            if not evidence:
                evidence = [
                    f"Pinned documentation bundle {design.bundle}. No further facts verified."
                ]
        result.append(
            {
                "key": f"Q{n + 1}",
                "original": question,
                "why": reason,
                "evidence": list(dict.fromkeys(evidence)),
            }
        )
    return result


def _validate_text(value: str) -> None:
    if (
        redact_string(value) != value
        or re.search(r"[\x00-\x08\x0b-\x1f\x7f]", value)
        or any(not char.isprintable() and char != "\n" for char in value)
    ):
        raise ValidationDomainError(
            "Remove secrets or unsupported control characters before saving."
        )


def compile_revision(
    design: LaravelDesign,
    matrix: GapMatrix,
    cap: CapabilityMap,
    files: set[str],
    request: ReviewRequest,
    previous: list[Record],
) -> Record:
    if request.digest != design.digest() or request.revision != len(previous):
        raise ConflictError("The design or review has changed. Reopen it before saving.")
    if (design.version not in (
            VERSION, FIRST_PASS_VERSION, LEGACY_VERSION, PREVIOUS_VERSION, V6, V7, V8, V9
        )
            or not design.proposals or not cap.repository_index):
        raise ValidationDomainError("A verified component design is required.")
    idx = cap.repository_index
    if (
        design.snapshot != cap.snapshot_hash
        or idx.snapshot_hash != design.snapshot
        or matrix.input_fingerprint != design.fingerprint
    ):
        raise ConflictError("The source inputs changed.")
    questions = prompts(design)
    if [c.role for c in request.components] != [p.role for p in design.proposals] or [
        q.key for q in request.questions
    ] != [q["key"] for q in questions]:
        raise ValidationDomainError("Review each original component and question exactly once.")
    for choice in [*request.components, *request.questions]:
        for value in choice.model_dump().values():
            _validate_text(value)
    answers = []
    for q, answer in zip(questions, request.questions, strict=True):
        if answer.decision == "answered" and not (answer.answer and answer.comment):
            raise ValidationDomainError(f"{answer.key} needs a decision and supporting evidence.")
        if answer.decision == "unresolved" and answer.answer:
            raise ValidationDomainError(
                f"{answer.key} is unresolved. Put tentative notes in evidence."
            )
        answers.append({**q, **answer.model_dump()})

    roots = [p.removesuffix("composer.json") for p in files if p.split("/")[-1] == "composer.json"]
    if len(roots) != 1:
        raise ValidationDomainError("Ambiguous application root.")
    used = files | {f.path for f in idx.files}
    names = {s.name.split("::")[0].casefold() for s in idx.symbols}
    mapped: dict[str, Record] = {}
    components = []
    for p, edit in zip(design.proposals, request.components, strict=True):
        if not isinstance(p, SuggestedComponent):
            raise ValidationDomainError("Unsupported component design.")
        if request.action == "generate" and edit.decision == "pending":
            raise ValidationDomainError("Confirm or reject every component before generation.")
        prefix = "tests/" if p.role == "test" else "app/"
        if isinstance(p, MappedProposal):
            prefix = p.root_folder
        path = edit.path
        target = roots[0] + path
        if (
            (p.role == "migration" and path != p.path)
            or not path.startswith(prefix)
            or not re.fullmatch(r"(?:[A-Za-z_]\w*/)+[A-Za-z_]\w*\.php", path, re.ASCII)
            or path.split("/")[-1] != p.path.split("/")[-1]
            or not _available(target, used)
        ):
            raise ValidationDomainError(
                f"Unsafe or conflicting {p.role} location. Keep the original filename and root."
            )
        klass = path[0].upper() + path[1:-4].replace("/", "\\")
        if isinstance(p, MappedProposal):
            klass = p.namespace_root + path[len(prefix):-4].replace("/", "\\")
        if klass.casefold() in names:
            raise ValidationDomainError("This class name already exists in the snapshot.")
        names.add(klass.casefold())
        used.add(target)
        deps = [mapped[key] for key in p.dependencies]
        blocked = [d["role"] for d in deps if d["decision"] != "confirmed" or d["blocked_by"]]
        component = {
            **edit.model_dump(),
            "original_path": p.path,
            "original_responsibility": p.purpose,
            "symbol": klass + "::" + p.symbol.split("::")[1],
            "dependencies": [d["symbol"].split("::")[0] for d in deps],
            "blocked_by": blocked,
            "checks": list(p.checks),
            "requirements": list(p.requirements),
            "basis": p.basis
            if path == p.path
            else "Developer-proposed relocation. Verify autoloading and ownership.",
        }
        mapped[p.symbol.split("::")[0]] = component
        components.append(component)
    result: Record = {
        "design_digest": design.digest(),
        "revision": len(previous) + 1,
        "components": components,
        "questions": answers,
        "action": request.action,
        "fingerprint": design.fingerprint,
        "snapshot": design.snapshot,
        "bundle": design.bundle,
    }
    if request.action == "generate":
        confirmed = [c for c in components if c["decision"] == "confirmed"]
        if not confirmed:
            raise ValidationDomainError(
                "Confirm at least one component before generating a design plan."
            )
        version = 1 + sum(r["action"] == "generate" for r in previous)
        result["plan"] = {
            "version": version,
            "status": "review_only",
            "approved": False,
            "executable": False,
            "order": [c["role"] for c in confirmed if not c["blocked_by"]],
            "objective": design.objective,
            "open": [q["key"] for q in answers if q["decision"] == "unresolved"],
            "sequence": [
                {
                    "title": s.title,
                    "after": list(s.after),
                    "actions": list(s.actions),
                    "checks": list(s.checks),
                }
                for s in design.sections
            ],
            "trace": [
                {
                    "id": r["id"],
                    "operation": r["operation"],
                    "description": r["description"],
                    "classification": r["classification"],
                    "disposition": r["disposition"],
                    "components": [c["role"] for c in confirmed if r["id"] in c["requirements"]],
                }
                for r in trace(matrix, design)
            ],
        }
    return result


def history(db: Session, case_id: uuid.UUID, job_id: uuid.UUID, digest: str) -> list[Record]:
    events = db.scalars(
        select(AuditEvent).where(
            AuditEvent.case_id == case_id,
            AuditEvent.event_type == EVENT,
            AuditEvent.resource_type == "plan_design",
            AuditEvent.resource_id == str(job_id),
        )
    )
    rows = []
    for event in events:
        data = event.details_json
        if (
            data["design_digest"] != digest
            or data["case"] != str(case_id)
            or data["job"] != str(job_id)
            or data["developer"] != str(event.actor_id)
            or data["sha256"] != _hash({k: v for k, v in data.items() if k != "sha256"})
        ):
            raise ConflictError("Cannot verify the saved developer review.")
        rows.append({**data, "created": event.created_at.isoformat()})
    rows.sort(key=lambda r: r["revision"])
    for n, row in enumerate(rows):
        if row["revision"] != n + 1 or row["previous"] != (rows[n - 1]["sha256"] if n else None):
            raise ConflictError("The review history is incomplete.")
    return rows


def append_revision(
    db: Session,
    case_id: uuid.UUID,
    job_id: uuid.UUID,
    actor: uuid.UUID,
    previous: list[Record],
    revision: Record,
) -> Record:
    data = redact_dict(
        {
            **revision,
            "case": str(case_id),
            "job": str(job_id),
            "developer": str(actor),
            "previous": previous[-1]["sha256"] if previous else None,
        }
    )
    data["sha256"] = _hash(data)
    event = AuditService(db).record_event(
        actor_type="user",
        actor_id=actor,
        case_id=case_id,
        event_type=EVENT,
        resource_type="plan_design",
        resource_id=job_id,
        details=data,
    )
    if event.details_json != data:
        raise ValidationDomainError("Review contains sensitive content.")
    saved = {**data, "created": event.created_at.isoformat()}
    db.commit()
    return saved
