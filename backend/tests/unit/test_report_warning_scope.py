from __future__ import annotations

from types import SimpleNamespace as Stub

import pytest

from app.schemas.capability_map import CapabilityMap
from app.schemas.planning import GapItem, GapMatrix
from app.services.planning.gap_matcher import _scope_warnings
from app.services.planning.reports import _limits
from tests.fixtures_typed import sparse


@pytest.mark.parametrize(
    "status,path,start,end,linked",
    [
        ("optional_unselected", "app/Sender.php", 4, 4, False),
        ("requires_investigation", "app/Other.php", 4, 4, False),
        ("requires_investigation", "app/Sender.php", 1, 20, False),
        ("requires_investigation", "app/Sender.php", 5, 5, False),
        ("requires_investigation", "app/Sender.php", 4, 4, True),
    ],
)
def test_scope_warnings(status: str, path: str, start: int, end: int, linked: bool) -> None:
    count = "1 unresolved dynamic construct(s) detected."
    issue = Stub(file_path="app/Sender.php", line=4, kind="dynamic_call")
    cap = sparse(CapabilityMap, coverage=Stub(unresolved_dynamic_constructs=[issue]))
    item = sparse(GapItem,
        status=status,
        matching_rule_id="query",
        uncertainty_notes=[count, "Check timezone"],
        code_evidence=[Stub(file_path=path, line_start=start, line_end=end)],
    )
    _scope_warnings(item, cap, (count,))
    assert item.status == status
    assert item.uncertainty_notes[0] == "Check timezone"
    assert len(item.uncertainty_notes) == 1 + int(linked)
    if linked:
        assert "Sender.php:4" in item.uncertainty_notes[-1]


def test_limits_are_unique_and_separate_from_deployment() -> None:
    matrix = sparse(GapMatrix,
        rules_version="gap-rules-1.21",
        coverage_limitations=["unrelated site", "unrelated site"],
        items=[
            Stub(
                service_spec_fact=Stub(fact_key="POST /orders"),
                uncertainty_notes=["Declared servers for this operation: https://store.example"],
            )
        ],
    )
    static, deployment = _limits(matrix)
    assert static == ("Analysis limits", ["unrelated site"])
    assert deployment[0] == "Deployment uncertainty"
    assert "POST /orders" in deployment[1][0]
