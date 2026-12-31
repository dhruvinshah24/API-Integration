"""Inferred locations must stay review-only, deterministic and distinct from execution."""

import io
import json
from dataclasses import replace

import pytest
from docx import Document

from app.schemas.capability_map import CapabilityMap, IndexedFile
from app.schemas.documentation import ServiceSpec
from app.schemas.planning import GapMatrix
from app.services.planning.design_package import design_view, enrich_design
from app.services.planning.laravel_design import LaravelDesign, build_design
from app.services.planning.laravel_layout import VERSION, propose_layout
from app.services.planning.reports import ReportContext, design_report
from tests.unit.test_laravel_design import sources

COMPOSER = json.dumps(
    {
        "require": {"laravel/framework": "^12.0"},
        "autoload": {"psr-4": {"App\\": "app/"}},
    }
)


def project(
    root: str = "",
) -> tuple[LaravelDesign, ServiceSpec, CapabilityMap, GapMatrix, set[str]]:
    spec, cap, gap = sources()
    idx = cap.repository_index
    assert idx
    idx.symbols[0].name = r"App\Fixture"
    idx.symbols[0].path = root + "app/Fixture.php"
    idx.files = [
        IndexedFile(path=root + p, role="php", state="parsed", module="project")
        for p in ("bootstrap/app.php", "routes/web.php", "app/Fixture.php")
    ]
    idx.warnings = ["4 method sites lack a local target or are dynamic. Check calls."]
    files = {f.path for f in idx.files} | {root + "composer.json"}
    return (
        enrich_design(build_design(gap, spec, cap, files, "Review billing")),
        spec,
        cap,
        gap,
        files,
    )


@pytest.mark.parametrize("root", ["", "Wrapper-Project/"])
def test_scaffold_is_advisory_and_exported(root: str) -> None:
    old, spec, cap, gap, files = project(root)
    digest = old.digest()
    design = propose_layout(old, spec, cap, files, root + "composer.json", COMPOSER)
    assert old.digest() == digest and not old.proposals
    assert design.version == VERSION and design.digest() != digest
    assert design.sections == old.sections and design.questions == old.questions
    view = design_view(gap, design)
    assert {r["disposition"] for r in view["trace"]} == {"investigation"}
    assert len(view["trace"]) == len(gap.items)
    assert len(design.proposals) == 5
    assert "steps" not in view and "approved_files" not in view
    symbols: set[str] = set()
    for p in view["proposals"]:
        assert p["checks"] and p["rationale"] and "Inferred" in p["basis"]
        assert set(p["dependencies"]) <= symbols
        assert set(p["requirements"]) <= {i.requirement_id for i in gap.items}
        symbols.add(p["symbol"].split("::")[0])
    assert "No verified Composer test mapping" in p["basis"]
    assert "test_login_failure" not in str(p["checks"])
    assert replace(design, proposals=design.proposals[:-1]).digest() != design.digest()
    context = ReportContext("Billing", "Review billing", spec.title, "snapshot.zip")
    word = Document(io.BytesIO(design_report(context, gap, design, 1, markdown=False)))
    for text in (
        "\n".join(p.text for p in word.paragraphs),
        design_report(context, gap, design, 1, markdown=True).decode(),
    ):
        assert "tests/Feature/CopperlineIntegrationTest.php" in text
        assert "Inferred directory" in text and "zero executable changes" in text


@pytest.mark.parametrize(
    "bad",
    [
        "{}",
        "[]",
        "{",
        COMPOSER.replace('"app/"', '["app/"]'),
        COMPOSER.replace("app/", "../app/"),
        COMPOSER.replace("laravel/framework", "another/package"),
        COMPOSER.replace('"app/"', '"app/", "App\\\\Clients\\\\":"other/"'),
        COMPOSER.replace('"app/"', '"app/", "App\\\\":"app/"'),
    ],
)
def test_missing_or_ambiguous_mapping(bad: str) -> None:
    old, spec, cap, _, files = project()
    assert not propose_layout(old, spec, cap, files, "composer.json", bad).proposals


def test_incomplete_or_ambiguous_repository() -> None:
    old, spec, cap, _, files = project()
    for changed in (
        files - {"bootstrap/app.php"},
        files | {"extra/composer.json"},
        files | {"app/../outside.php"},
        files - {"app/Fixture.php"},
    ):
        assert not propose_layout(old, spec, cap, changed, "composer.json", COMPOSER).proposals
    assert cap.repository_index
    cap.repository_index.warnings = [
        "Duplicate symbol definitions cannot establish unique call paths."
    ]
    assert not propose_layout(old, spec, cap, files, "composer.json", COMPOSER).proposals


@pytest.mark.parametrize(
    "collision", ["app/Clients", "app/clients/other.txt", "app/Clients/CopperlineClient.php/data"]
)
def test_collisions_block_dependents(collision: str) -> None:
    old, spec, cap, _, files = project()
    design = propose_layout(old, spec, cap, files | {collision}, "composer.json", COMPOSER)
    assert [p.role for p in design.proposals] == ["request"]


def test_app_root_case_conflict_blocks_all_proposals() -> None:
    old, spec, cap, _, files = project()
    files.add("APP/clients/other.txt")
    assert not propose_layout(old, spec, cap, files, "composer.json", COMPOSER).proposals


def test_conflicting_mapping_cannot_fall_back_to_a_peer() -> None:
    old, spec, cap, gap, files = project()
    assert cap.repository_index
    cap.repository_index.files[-1].role = "client"
    peer_design = enrich_design(build_design(gap, spec, cap, files, old.objective))
    assert peer_design.proposals
    result = propose_layout(
        peer_design, spec, cap, files, "composer.json", COMPOSER.replace("app/", "src/")
    )
    assert not result.proposals


def test_observed_wrapped_peer_and_existing_test_are_respected() -> None:
    old, spec, cap, gap, files = project("outer/")
    idx = cap.repository_index
    assert idx
    for role, name in (
        ("client", "App/Gateways/Old"),
        ("test", "Tests/Feature/CopperlineIntegrationTest"),
    ):
        path = "outer/" + name[0].lower() + name[1:] + ".php"
        idx.symbols.append(
            idx.symbols[0].model_copy(update={"name": name.replace("/", "\\"), "path": path})
        )
        idx.files.append(IndexedFile(path=path, role=role, state="parsed", module="project"))
        files.add(path)
    design = propose_layout(old, spec, cap, files, "outer/composer.json", COMPOSER)
    assert design.proposals[0].path == "app/Gateways/CopperlineClient.php"
    assert "Observed client" in design_view(gap, design)["proposals"][0]["basis"]
    assert all(p.role != "test" for p in design.proposals)
