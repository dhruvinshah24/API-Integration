"""Phase 5.2 data-only patch contract."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

PatchPath = Annotated[str, StringConstraints(min_length=1, max_length=500)]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
GitCommitId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
MAX_PATCH_BYTES = 262_144


class PatchModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class PatchHunk(PatchModel):
    search_block: str = Field(min_length=1, max_length=32_768)
    replace_block: str = Field(max_length=32_768)


class CreateFile(PatchModel):
    operation: Literal["create"]
    file_path: PatchPath
    content: str = Field(min_length=1, max_length=65_536)


class ModifyFile(PatchModel):
    operation: Literal["modify"]
    file_path: PatchPath
    expected_before_sha256: Sha256
    hunks: list[PatchHunk] = Field(min_length=1, max_length=20)


class StructuredPatchRequest(PatchModel):
    patches: list[Annotated[CreateFile | ModifyFile, Field(discriminator="operation")]] = Field(
        min_length=1, max_length=20
    )
    repair_of: GitCommitId | None = None


class ReuseFinding(PatchModel):
    action: Literal["extend_existing", "reuse_utility"]
    file_path: str
    symbol: str
    requirement_id: str


class PatchResult(PatchModel):
    step_id: str
    baseline_commit: str
    step_commit: str
    changed_files: list[str]
    reuse: list[ReuseFinding]
    replayed: bool = False
    repair_attempt: int = Field(default=0, ge=0, le=2)
