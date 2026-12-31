"""Delivery metadata and explicit decisions bound to the reviewed diff."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.execution_validation import ExecutionValidationResult

Decision = Literal["accepted", "rejected"]
Digest = r"^[a-f0-9]{64}$"


class DeliveryArtifact(BaseModel):
    filename: str
    sha256: str
    byte_size: int
    media_type: str


class DeliveryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    run_id: UUID
    execution_binding_digest: str
    baseline_commit: str
    head_commit: str
    diff_sha256: str
    artifacts: dict[str, DeliveryArtifact]
    created_at: datetime


class LocalFileReplacement(BaseModel):
    path: str
    before_sha256: str = Field(pattern=Digest)
    after_sha256: str = Field(pattern=Digest)
    content_base64: str


class LocalUpdateResponse(BaseModel):
    head_commit: str = Field(pattern=r"^[a-f0-9]{40}$")
    diff_sha256: str = Field(pattern=Digest)
    composer_sha256: str = Field(pattern=Digest)
    files: list[LocalFileReplacement]


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    execution_binding_digest: str = Field(pattern=Digest)
    reason: str | None = Field(default=None, min_length=1, max_length=1000)

    @field_validator("reason")
    @classmethod
    def reject_control_characters(cls, value: str | None) -> str | None:
        if value is not None and any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("Reason must be plain, single-line text.")
        return value


class ExecutionDecisionRequest(ReviewRequest):
    decision: Decision
    expected_diff_sha256: str = Field(pattern=Digest)


class ExecutionCloseoutRequest(ReviewRequest):
    reason: str = Field(min_length=1, max_length=1000)


class ExecutionCloseoutEvidence(BaseModel):
    blocker_code: str
    baseline_commit: str | None
    head_commit: str | None
    validation_receipts: list[ExecutionValidationResult]


class ExecutionDecisionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    run_id: UUID
    decision: Literal["accepted", "rejected", "closed"]
    execution_binding_digest: str
    expected_diff_sha256: str | None
    closeout_evidence: ExecutionCloseoutEvidence | None
    actor_id: UUID
    actor_role: str
    reason: str | None
    decided_at: datetime
