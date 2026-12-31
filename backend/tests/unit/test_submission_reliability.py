"""Offline advisory submission reliability checks across unrelated provider layouts."""

from dataclasses import replace

import pytest

from app.services.planning.design_package import render
from app.services.planning.first_pass import first_pass
from app.services.planning.reports import ReportContext
from app.services.planning.submission_design import provider_label, strengthen
from tests.unit.test_laravel_layout import COMPOSER, project


@pytest.mark.parametrize("legacy", ["OldShop", "BackOffice"])
def test_description_and_origin_override_collection_brand(legacy: str) -> None:
    _, spec, cap, gap, files = project()
    spec.title = legacy + "-Accounting"
    spec.source_summary = [{"format": "postman_collection", "filename": legacy + ".json"}]
    spec.description = (
        "Welcome to the Atlas API reference. We generate reports for Cargo risk (CR)."
    )
    spec.base_urls[0].url = "https://api.atlas.test"
    assert provider_label(spec) == "Atlas Cargo Risk"
    result = first_pass(gap, spec, cap, files, "Submit", "composer.json", COMPOSER)
    assert result.proposals and all("Atlas" in p.path for p in result.proposals)
    assert legacy not in str(result.proposals)
    assert legacy + ".json" in str(result.evidence)
    context = ReportContext("Dock Office", "Submit", spec.title, "Dock.zip")
    md = render("report.md", context, gap, result, 4, "offline").decode()
    assert "Atlas Cargo Risk" in md and "Dock.zip" in md and legacy + ".json" in md
    gap_md = render("gap.md", context, gap, result, 4, "offline").decode()
    assert "Dock.zip" in gap_md and "Atlas Cargo Risk" in gap_md and legacy+".json" in gap_md
    assert spec.title == legacy + "-Accounting"
    spec.base_urls[0].url = "https://api.another.test"
    assert provider_label(spec) == "External API (provider unconfirmed)"


def test_new_storage_is_advisory_and_recoverable() -> None:
    design, spec, cap, _, files = project()
    section = replace(design.sections[-1], actions=("Local idempotency · invoice ID and version",))
    fixture = replace(design, sections=(*design.sections[:-1], section))
    revised = strengthen(fixture, spec, cap, files, "Submit invoices")
    output = str(revised.sections[-1])
    for expected in [
        "CopperlineSubmissionAttempt",
        "create_copperline_submission_attempts_table",
        "UNIQUE (operation, application_id, input_set_version)",
        "commit before HTTP",
        "Only the insert winner",
        "conditional update",
        "After restart",
        "confirmed non-creation",
        "Race independent workers",
        "zero automatic replays",
    ]:
        assert expected in output
    assert revised.proposals == design.proposals
    collision = files | {"App/Models/CopperlineSubmissionAttempt.php"}
    assert "Possible storage collision" in str(
        strengthen(fixture, spec, cap, collision, "Submit invoices")
    )
    assert "Security blocker" not in str(revised)


def test_selectable_roles_never_establish_reviewer_authority() -> None:
    design, spec, cap, _, files = project()
    for note in [(), ("Review session mutation at TeamController::choose",)]:
        revised = strengthen(replace(design, evidence=note), spec, cap, files, "Reviewer signoff")
        assert "Security blocker" in str(revised.sections[0].actions)
        assert "forged-role" in str(revised.sections[0].checks)
        assert "record policy" in str(revised.questions)
        assert "auth:sanctum" not in str(revised)
        assert revised.sections[0].requirements == design.sections[0].requirements
