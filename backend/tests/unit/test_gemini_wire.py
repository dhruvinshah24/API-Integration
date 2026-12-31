"""Invalid Gemini proposals must not reach the compiler as actionable work."""

import json

import pytest

from app.services.ai.base import AIResponse
from app.services.ai.gemini_planning import GeminiPlanning, RejectedError


@pytest.mark.parametrize(
    "change,code",
    [
        ({"kind": "unknown"}, "unsupported_kind"),
        ({"depends_on": ["STEP-01"]}, "unsupported_depends_on"),
        ({"depends_on": ["STEP-03"]}, "unsupported_depends_on"),
        ({"operation": "POST /v1/releases"}, "unsupported_operation"),
        ({"files": ["BookingDesk.php"]}, "unsupported_extra_field"),
        ({"reason": "Change BookingDesk.php handling."}, "unbound_scope"),
        ({"reason": "Add bearer authentication."}, "unbound_scope"),
        ({"requirement_id": "already-covered"}, "unsupported_requirement_id"),
        ({"test": "Check request is sent."}, "missing_test_focus"),
        ({"test": ""}, "invalid_test"),
        ({"evidence_ref": "E2"}, "unsupported_evidence_ref"),
        ({"reason": "Use Bearer ABCDEFGHIJKLMNOPQRSTUVWXYZ"}, "sensitive_content"),
    ],
)
def test_untrusted_row(change: dict[str, object], code: str) -> None:
    protocol = object.__new__(GeminiPlanning)
    binding = dict(
        requirement_id="hold",
        kind="implementation",
        step_id="STEP-01",
        operation="POST /v1/holds",
        depends_on=[],
        evidence_ref="E1",
    )
    protocol.bindings = {"hold": binding}
    protocol.evidence = {"E1": {"focus": ["pickup.shift"]}}
    protocol.originals = []
    protocol.locked = {}
    row = dict(
        **binding,
        reason="Preserve the studio and supply the shift.",
        test="Assert pickup.shift equals the rental shift.",
        question="",
        acceptance="The request contains the selected shift.",
    )
    entry = {f: row[f] for f in protocol.fields("implementation")}
    raw = json.dumps(dict(implementation_E1=entry | change, complexity="medium"))
    with pytest.raises(RejectedError) as exc:
        protocol.decode(AIResponse(raw, None, "gemini", "test", 0))
    assert protocol.originals[0].raw_text == raw
    assert code in {e["code"] for e in exc.value.issues}
    assert "ABCDEFGHIJKLMNOP" not in str(exc.value.issues)
    assert not protocol.locked


def test_critic_findings_still_bounded_locally() -> None:
    from pydantic import ValidationError

    from app.services.ai.review_findings import CriticReply

    claim = {"kind": "investigation", "requirement_id": "hold"}
    with pytest.raises(ValidationError, match="at most 100"):
        CriticReply.model_validate({"findings": [claim] * 101})


def test_prompt_keeps_distinct_callers_and_http_paths() -> None:
    from app.services.ai.gemini_planning import _reference_view

    content = "GET /lookup.php app/A.php:3 A::hold tests/A.php app/A.php:9"
    assert (
        _reference_view(content) == "GET /lookup.php source_1:3 A method hold source_2 source_1:9"
    )


def test_citations_use_only_the_bound_production_and_test_scope() -> None:
    from app.services.ai.gemini_planning import _unbound_reference

    evidence = {
        "targets": [
            {
                "file_path": "app/Clients/CounterClient.php",
                "symbol": r"App\Clients\CounterClient::hold",
            }
        ],
        "tests": ["tests/Feature/CounterTest.php"],
    }
    test = "Verify CounterClient::hold in tests/Feature/CounterTest.php."
    assert not _unbound_reference(test, evidence, "test")
    assert _unbound_reference(test, evidence, "reason")
    for text in (
        "CounterClient::release",
        "other/CounterTest.php",
        "../tests/Feature/CounterTest.php",
        "app/Services/BookingDesk.php",
    ):
        assert _unbound_reference(text, evidence, "test")
