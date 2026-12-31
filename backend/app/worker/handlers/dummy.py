"""Harmless deterministic dummy_noop job handler for Milestone 1.6."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.worker.registry import JobExecutionContext, PermanentJobError, TransientJobError


class DummyNoopPayload(BaseModel):
    """Validated payload schema for dummy_noop jobs.

    Does not permit shell commands, filesystem paths, or arbitrary code.
    """

    model_config = ConfigDict(extra="ignore")

    steps: int = Field(default=3, ge=1, le=20)
    step_delay_seconds: float = Field(default=0.0, ge=0.0, le=5.0)
    note: str | None = Field(default=None, max_length=500)
    simulate_failure: Literal["none", "transient", "permanent"] = "none"
    fail_until_attempt: int | None = Field(default=None, ge=1, le=10)


class DummyNoopHandler:
    """Deterministic test handler simulating progress without side effects."""

    def execute(self, payload: dict[str, Any], ctx: JobExecutionContext) -> dict[str, Any]:
        """Validate payload, step through progress updates, and return structured result."""
        try:
            parsed = DummyNoopPayload.model_validate(payload)
        except ValidationError as exc:
            raise PermanentJobError(
                f"Invalid dummy_noop payload: {exc.error_count()} errors."
            ) from exc

        for step_idx in range(1, parsed.steps + 1):
            ctx.check_abort()
            if parsed.step_delay_seconds > 0:
                ctx.sleep_or_abort(parsed.step_delay_seconds)

            pct = int((step_idx / parsed.steps) * 90)
            ctx.update_progress(pct, f"dummy_step_{step_idx}_of_{parsed.steps}")

            if step_idx == 1:
                if parsed.simulate_failure == "permanent":
                    raise PermanentJobError("Simulated permanent dummy_noop failure.")
                if parsed.simulate_failure == "transient" and (
                    parsed.fail_until_attempt is None
                    or ctx.attempt <= parsed.fail_until_attempt
                ):
                    raise TransientJobError(
                        f"Simulated transient failure on attempt {ctx.attempt}."
                    )

        return {
            "ok": True,
            "handler": "dummy_noop",
            "steps_completed": parsed.steps,
            "attempt": ctx.attempt,
            "worker_id": ctx.worker_id,
            "note": parsed.note,
        }
