"""Independent, fail-closed verdicts. Passing partial tests cannot override a blocker."""

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class Checks:
    integrity: bool | None = None
    lint: bool | None = None
    static: bool | None = None
    security: bool | None = None
    reproduction: dict[str, bool] = field(default_factory=dict)
    behaviour: dict[str, bool] = field(default_factory=dict)
    regression: dict[str, bool] | None = None
    contract: dict[str, bool] = field(default_factory=dict)
    limitations: tuple[str, ...] = ()
    rollback: bool | None = None

    @property
    def verdict(self) -> str:
        if self.integrity is False or self.security is False:
            return "REJECTED"
        groups = [self.behaviour, self.contract, self.regression or {}]
        if False in [self.lint, self.static, self.rollback] or any(
            False in group.values() for group in groups
        ):
            return "FAILED"
        if (
            None in [self.integrity, self.lint, self.security, self.rollback]
            or not self.behaviour
            or not self.contract
            or not self.reproduction
            or not all(self.reproduction.values())
            or not self.reproduction.keys() <= self.behaviour.keys()
            or any(any(v is not True for v in group.values()) for group in groups)
        ):
            return "INCONCLUSIVE"
        if self.limitations or self.static is None or not self.regression:
            return "VALIDATED WITH LIMITATIONS"
        return "VALIDATED"

    def report(self) -> dict[str, Any]:
        return {**asdict(self), "verdict": self.verdict, "approval": False, "deployment": False}


def measures(tp: int, fp: int, fn: int, tn: int) -> dict[str, int | float | None]:
    def ratio(n: int, d: int) -> float | None:
        return n / d if d else None

    if min(tp, fp, fn, tn) < 0:
        raise ValueError("Negative count")
    return dict(
        tp=tp,
        fp=fp,
        fn=fn,
        tn=tn,
        precision=ratio(tp, tp + fp),
        recall=ratio(tp, tp + fn),
        f1=ratio(2 * tp, 2 * tp + fp + fn),
        accuracy=ratio(tp + tn, tp + fp + fn + tn),
    )


def score(
    labels: dict[str, bool | None], predictions: dict[str, bool]
) -> dict[str, int | float | None]:
    if labels.keys() != predictions.keys():
        raise ValueError("Evaluation inventory mismatch")

    def count(a: bool, b: bool) -> int:
        return sum(value is a and predictions[k] is b for k, value in labels.items())

    return {
        **measures(count(True, True), count(False, True), count(True, False), count(False, False)),
        "unknown": sum(t is None for t in labels.values()),
    }
