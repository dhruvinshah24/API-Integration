"""Public, content-free results for validation of an isolated Git commit."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Verdict = Literal["passed", "failed", "skipped", "error"]
CheckKind = Literal["scope", "security", "lint", "static", "tests"]


class ValidationCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: CheckKind
    status: Verdict
    code: str
    files: list[str] = Field(default_factory=list)
    tool_version: str | None = None
    exit_code: int | None = Field(default=None, exclude_if=lambda value: value is None)
    peak_memory_mb: float | None = Field(default=None, exclude_if=lambda value: value is None)
    tests_run: int | None = Field(default=None, exclude_if=lambda value: value is None)
    assertions: int | None = Field(default=None, exclude_if=lambda value: value is None)


class ScopedValidationPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: str
    sandbox_image: str
    phpstan_version: str
    php_ini: str
    configuration: str
    bootstrap: str
    analysis_level: int
    php_memory_mib: int
    docker_memory_mib: int


class ExecutionValidationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: str
    step_commit: str
    status: Literal["passed", "failed", "error"]
    repair_attempt: int
    checks: list[ValidationCheck]
    replayed: bool = False
    policy: ScopedValidationPolicy | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
