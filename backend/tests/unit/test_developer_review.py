import io
from typing import Any

import pytest
from docx import Document
from pydantic import ValidationError

from app.core.errors import ConflictError, ValidationDomainError
from app.services.planning.developer_review import ReviewRequest, compile_revision, prompts
from app.services.planning.laravel_layout import propose_layout
from app.services.planning.reports import ReportContext, reviewed_design_report
from tests.unit.test_laravel_layout import COMPOSER, project


def sample() -> tuple[dict[str, Any], Any]:
    old, spec, cap, gap, files = project("bundle/")
    d = propose_layout(old, spec, cap, files, "bundle/composer.json", COMPOSER)
    payload = {
        "digest": d.digest(),
        "revision": 0,
        "action": "generate",
        "components": [
            {
                "role": p.role,
                "path": p.path,
                "responsibility": p.purpose,
                "decision": "confirmed",
                "comment": "",
            }
            for p in d.proposals
        ],
        "questions": [
            {"key": p["key"], "answer": "", "decision": "unresolved", "comment": ""}
            for p in prompts(d)
        ],
    }

    def run(previous: list[Any] | None = None) -> Any:
        return compile_revision(
            d, gap, cap, files, ReviewRequest.model_validate(payload), previous or []
        )

    return payload, run


def test_relocated_architecture_has_consistent_trace_and_immutable_versions() -> None:
    data, run = sample()
    data["action"] = "save"
    data["components"][0]["decision"] = "pending"
    draft = run()
    assert "plan" not in draft
    data["action"] = "generate"
    data["revision"] = 1
    data["components"][0].update(
        path="app/Gateways/CopperlineClient.php",
        decision="confirmed",
        responsibility="Bounded transport",
    )
    data["questions"][0].update(
        decision="answered", answer="Use a separate review.", comment="Design meeting."
    )
    record = run([draft])
    assert record["plan"]["version"] == 1
    assert not record["plan"]["approved"] and not record["plan"]["executable"]
    assert record["plan"]["open"] and "Q1" not in record["plan"]["open"]
    assert record["components"][2]["dependencies"] == [r"App\Gateways\CopperlineClient"]
    assert {r["disposition"] for r in record["plan"]["trace"]} == {"investigation"}
    data["revision"] = 2
    data["components"][0]["decision"] = "rejected"
    other = run([draft, record])
    assert other["plan"]["version"] == 2
    assert other["plan"]["order"] == ["request"]
    assert other["components"][-1]["blocked_by"] == ["controller"]
    assert all("client" not in r["components"] for r in other["plan"]["trace"])
    assert record["components"][0]["decision"] == "confirmed"
    assert draft["components"][0]["decision"] == "pending"
    for row in (record, draft):
        row.update(
            created="2026-01-01T10:00:00+00:00",
            developer="developer",
            job="job",
            case="case",
            sha256="digest",
        )
    ctx = ReportContext("Example", "Review", "Spec", "app.zip")
    for md in (True, False):
        content = reviewed_design_report(ctx, record, [draft, record, other], md)
        text = (
            content.decode()
            if md
            else "\n".join(p.text for p in Document(io.BytesIO(content)).paragraphs)
        )
        assert "Bounded transport" in text and "Design meeting." in text
        assert "Unapproved" in text and "Revision 3" not in text


@pytest.mark.parametrize(
    "path",
    [
        "../app/CopperlineClient.php",
        "tests/CopperlineClient.php",
        "app/../CopperlineClient.php",
        "app/Clients/Other.php",
        "app/vendor/CopperlineClient.php",
        "app/CON/CopperlineClient.php",
        "app//CopperlineClient.php",
        r"app\Bad\CopperlineClient.php",
    ],
)
def test_untrusted_paths(path: str) -> None:
    data, run = sample()
    data["components"][0]["path"] = path
    with pytest.raises(ValidationDomainError):
        run()


@pytest.mark.parametrize(
    "change",
    [
        "pending",
        "missing",
        "duplicate",
        "question",
        "evidence",
        "secret",
        "approved",
        "stale",
        "digest",
    ],
)
def test_invalid_input(change: str) -> None:
    d, run = sample()
    if change == "pending":
        d["components"][0]["decision"] = "pending"
    if change == "missing":
        d["components"].pop()
    if change == "duplicate":
        d["components"][-1] = d["components"][0]
    if change == "question":
        d["questions"].pop()
    if change == "evidence":
        d["questions"][0].update(decision="answered", answer="Yes")
    if change == "secret":
        d["components"][1]["comment"] = "Bearer secret-example"
    if change == "approved":
        d["approved"] = True
    if change == "stale":
        d["revision"] = 1
    if change == "digest":
        d["digest"] = "1" * 64
    with pytest.raises((ValidationError, ValidationDomainError, ConflictError)):
        run()
