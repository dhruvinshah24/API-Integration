"""Review proposals must never create approved edits or proof of provider support."""

from __future__ import annotations

import hashlib
from dataclasses import replace

import pytest

from app.core.errors import ValidationDomainError
from app.schemas.capability_map import CapabilityMap, IndexedFile, IndexedSymbol, SourceEdge
from app.schemas.documentation import ParameterSpec
from app.services.analysis.job_review import review_paths
from app.services.planning.design_package import design_view
from app.services.planning.design_scope import ENGINE, design_scope
from app.services.planning.first_pass import first_pass
from app.services.planning.gap_matcher import GapMatcher
from app.services.planning.pair_quality import audit_artifacts, bundle
from app.services.planning.reports import ReportContext
from tests.unit.test_laravel_layout import COMPOSER, project


@pytest.mark.parametrize(
    "name,required,description,confidence,optional",
    [
        ("Accept", False, "example=application/json", "documented", True),
        ("Content-Type", False, "", "documented", True),
        ("X-Locale", True, "", "documented", False),
        ("X-Region", False, "Required for regional access", "documented", False),
        ("X-Locale", False, "", "inferred", False),
        ("Authorization", False, "", "documented", False),
        ("X-Api-Key", False, "", "documented", False),
        ("Idempotency-Key", False, "", "documented", False),
    ],
)
def test_header_scope(
    name: str, required: bool, description: str, confidence: str, optional: bool
) -> None:
    _, spec, cap, _, _ = project()
    ep = spec.endpoints[0]
    ep.parameters.append(
        ParameterSpec.model_validate(
            dict(
                name=name,
                location="header",
                required=required,
                description=description,
                confidence=confidence,
                evidence=ep.evidence,
            )
        )
    )
    gap = GapMatcher(engine_version=ENGINE, rules_version="gap-rules-1.26").build_gap_matrix(
        spec=spec,
        capability_map=cap,
        service_spec_id="spec",
        service_spec_version=1,
        doc_bundle_hash=spec.doc_bundle_hash,
        capability_map_id="cap",
        capability_map_version=1,
        snapshot_hash=cap.snapshot_hash,
    )
    (row,) = [r for r in gap.items if r.service_spec_fact.details_json.get("header_name") == name]
    assert (row.status == "optional_unselected") is optional
    assert row.actionable is not optional
    assert gap.summary.optional_unselected == int(optional)


def test_design_is_actionable_but_never_grants_scope() -> None:
    _, spec, cap, gap, files = project()
    gap.engine_version = ENGINE
    result = first_pass(gap, spec, cap, files, "Review", "composer.json", COMPOSER)
    view = design_view(gap, result)
    assert "steps" not in view and "approved_files" not in view
    assert len(view["trace"]) == gap.summary.total_requirements
    assert any(r["disposition"] == "proposed work" for r in view["trace"])
    assert any(r["disposition"] == "investigation" for r in view["trace"])
    assert not design_scope(
        gap, replace(result, proposals=tuple(p for p in result.proposals if p.role != "test"))
    )
    context = ReportContext("Review", "Audit", spec.title, "app.zip")
    files_out = bundle(context, gap, result, 1, "audit")
    files_out.pop("package.zip")
    files_out["report.md"] = files_out["report.md"].replace(b"proposed work", b"approved edits")
    with pytest.raises(ValidationDomainError):
        audit_artifacts(gap, result, files_out, "audit")


def _project(before: str = "") -> tuple[CapabilityMap, dict[str, str]]:
    _, _, cap, _, _ = project()
    idx = cap.repository_index
    assert idx
    a, b, c = "app/Desk.php", "app/Jobs/Notify.php", "app/Delivery.php"
    sources = {
        a: "<?php class Desk { public function save(){ Send::dispatchSync(); } }",
        b: "<?php class Notify { public function handle(Delivery $carrier){ "
        + before
        + " $carrier->perform(); } }",
        c: "<?php class Delivery { public function perform(){} }",
    }
    idx.snapshot_hash = cap.snapshot_hash
    idx.files = [
        IndexedFile(
            path=k,
            role="php",
            module="app",
            state="parsed",
            sha256=hashlib.sha256(v.encode()).hexdigest(),
        )
        for k, v in sources.items()
    ]
    idx.symbols = [
        IndexedSymbol(path=a, kind="import", name="Notify", links=["Send"], start=1, end=1),
        IndexedSymbol(path=a, kind="class", name="Desk", start=1, end=1),
        IndexedSymbol(path=a, kind="method", name="Desk::save", start=1, end=1),
        IndexedSymbol(
            path=b,
            kind="class",
            name="Notify",
            start=1,
            end=1,
            links=[r"uses Illuminate\Foundation\Bus\Dispatchable"],
        ),
        IndexedSymbol(
            path=b,
            kind="method",
            name="Notify::handle",
            start=1,
            end=1,
            parameters=["carrier"],
            types=["Delivery"],
        ),
        IndexedSymbol(path=c, kind="class", name="Delivery", start=1, end=1),
        IndexedSymbol(path=c, kind="method", name="Delivery::perform", start=1, end=1),
    ]
    idx.edges = [
        SourceEdge(
            source="Desk::save",
            target="dispatchSync",
            kind="observed",
            path=a,
            line=1,
            confidence="documented",
        ),
        SourceEdge(
            source="Notify::handle",
            target="Delivery::perform",
            kind="typed_call",
            path=b,
            line=1,
            confidence="inferred",
        ),
    ]
    return cap, sources


def test_static_job_calls_do_not_prove_network_activity() -> None:
    cap, sources = _project()
    baseline = cap.model_dump()
    paths = review_paths(cap, sources)
    assert len(paths) == 2 and "dispatchSync" in paths[0] and "typed parameter" in paths[1]
    assert cap.model_dump() == baseline
    sources["app/Jobs/Notify.php"] += " "
    assert not review_paths(cap, sources)


@pytest.mark.parametrize("issue", ["duplicate", "mock", "truncated", "custom", "shadow"])
def test_unreliable_job_edges_are_omitted(issue: str) -> None:
    cap, sources = _project()
    idx = cap.repository_index
    assert idx
    if issue == "duplicate":
        idx.symbols.append(idx.symbols[3].model_copy())
    if issue == "mock":
        idx.files[1].role = "test"
    if issue == "truncated":
        cap.coverage.truncated = True
    if issue == "custom":
        idx.symbols[3].links = []
    if issue == "shadow":
        idx.symbols.append(idx.symbols[0].model_copy(update={"name": "Other"}))
    assert not any("dispatchSync" in x for x in review_paths(cap, sources))


def test_reassignment_invalidates_injected_receiver() -> None:
    cap, sources = _project("$carrier=new Other();")
    assert not any("Delivery::perform" in x for x in review_paths(cap, sources))


def test_new_map_records_review_links_separately() -> None:
    from app.services.analysis.request_lineage import analyze_requests

    cap, sources = _project()
    assert cap.repository_index
    before = cap.relationships.copy()
    analyze_requests(cap, {k: v.encode() for k, v in sources.items()})
    paths = cap.repository_index.scheduling_sites
    assert sum(p.startswith("Static job path") for p in paths) == 2
    assert cap.relationships == before
