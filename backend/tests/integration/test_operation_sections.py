"""Multi-operation guarded routing, planning sections and checkpoint isolation."""
from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.schemas.ai import IntegrationPlanResponse
from app.services.ai.operation_packets import SectionStore, package_operations, synthesize
from app.services.analysis import (
    DockerPhpAstRunner,
    inspect_composer_manifest,
    select_framework_adapter,
)
from app.services.ingestion.openapi_parser import extract_openapi_document
from app.services.planning.plan_review import build_plan_facts
from app.services.spec.normalizer import build_service_spec_bundle
from tests.fixtures_typed import required, sparse
from tests.unit.test_gap_matcher_audit_regressions import _match


def test_section_restart_and_local_failure(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, storage_root=tmp_path)
    case = uuid4()
    rows = [
        {"operation": f"GET /parts/{i // 20}", "requirement_id": f"R{i}",
         "contract_evidence": [{"pointer": "schema" * 120}],
         "outbound_operations": [{"caller": f"call{i // 20}"}]}
        for i in range(60)
    ]
    assert len(json.dumps(rows)) > 32000
    first = SectionStore(settings, case, "snapshot")
    projected = [row.copy() for row in rows]
    brief = package_operations(projected, 4500, first)
    sections = brief["operation_sections"]
    assert len(sections) > 3
    assert all(size <= 4500 for _, _, size, _ in sections)
    assert len(brief["evidence_by_ref"]) == 4
    for row, original in zip(projected, rows, strict=True):
        for key in ("contract_evidence", "outbound_operations"):
            assert brief["evidence_by_ref"][row[key + "_ref"]] == original[key]
    first.path(sections[0][3]).write_bytes(b"interrupted")
    retry = SectionStore(settings, case, "snapshot")
    assert package_operations([r.copy() for r in rows], 4500, retry) == brief
    assert retry.hits == len(sections) - 1
    assert SectionStore(settings, case, "other").load(sections[1][3], 4500) is None
    brief.update(gap_items=projected, context_coverage={}, operation_contracts={})
    synthesize(brief)
    assert [r["requirement_id"] for r in brief["gap_items"]] == [r["requirement_id"] for r in rows]
    with pytest.raises(ValueError, match="Duplicate"):
        package_operations(rows + rows, 4500)


def test_guarded_service_and_shared_transport(tmp_path: Path) -> None:
    tmp_path.chmod(0o755)  # Non-root Docker reads only this synthetic fixture.
    files = {
        "routes/web.php": r"""<?php
use Illuminate\Support\Facades\Route;
use App\Desk;
Route::post('/make', [Desk::class,'create']);
Route::post('/check', [Desk::class,'read']);
Route::post('/stop', [Desk::class,'stop']);
""",
        "app/Desk.php": r"""<?php
namespace App;
use Illuminate\Support\Facades\Http;
final class Desk {
    public function __construct(private Writer $writer, private Reader $reader) {}
    public function create() { try { $this->writer->book(); } catch (\Exception $e) { return; } }
    public function read() { try { $this->reader->check(); } catch (\Exception $e) { return; } }
    public function stop() { try { $this->writer->cancel(); } catch (\Exception $e) { return; } }
}
final class Writer {
    public function __construct(private Client $http) {}
    public function book() {
        $r=$this->http->book();
        if ($r->status()===422) throw new \Exception();
        if ($r->status()!==201) throw new \Exception();
    }
    public function cancel() {
        $r=$this->http->cancel('x');
        if ($r->status()!==204) throw new \Exception();
    }
}
final class Reader {
    public function __construct(private Client $http) {}
    public function check() { $this->http->lookup('x'); }
}
final class Client {
    public function book() {
        return Http::withToken('demo')->withHeaders(['X-Branch'=>'east'])
          ->post('https://remote.test/jobs',['site'=>['floor'=>2]]);
    }
    public function lookup(string $id) {
        return Http::withToken('demo')->get('https://remote.test/jobs/'.$id);
    }
    public function cancel(string $id) {
        return Http::withToken('demo')->post('https://remote.test/jobs/'.$id.'/stop');
    }
}
""",
        "app/Jobs/Check.php": r"""<?php
namespace App\Jobs;
final class Check implements \Illuminate\Contracts\Queue\ShouldQueue {
    public function handle(\App\Reader $reader) { if (ready()) $reader->check(); }
}
""",
    }
    for name, source in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf8")
    ast = DockerPhpAstRunner(Settings(_env_file=None)).run_scan(
        snapshot_dir=tmp_path, allowed_relative_paths=set(files), target_php_version="8.3",
        job_id=uuid4(), attempt=1,
    )
    composer = inspect_composer_manifest(tmp_path, repo_source_id="guard")
    adapter = select_framework_adapter(ast_result=ast, composer=composer, config_result=None)
    cap = adapter.build_capability_map(
        repo_source_id="guard", snapshot_hash=sha256(json.dumps(files).encode()).hexdigest(),
        total_files_in_archive=3, excluded_files_count=0, ast_result=ast, composer=composer,
        config_result=None,
    )
    assert len(cap.external_http_clients) == 3
    assert all(c.invocation_evidence and c.bearer_token for c in cap.external_http_clients)
    paths = {}
    for verb, suffix, headers, statuses in (
        ("post", "", ["X-Branch", "Idempotency-Key"], ["201", "409", "422"]),
        ("get", "/{id}", ["X-Branch"], ["200"]),
        ("post", "/{id}/stop", [], ["204", "409"]),
    ):
        paths["/jobs" + suffix] = {verb: {
            "parameters": [{"name": h, "in": "header", "required": True,
                            "schema": {"type": "string"}} for h in headers],
            "responses": {s: {"description": "Result"} for s in statuses},
        }}
    paths["/jobs"]["post"]["requestBody"] = {"content": {"application/json": {"schema": {
        "type": "object", "required": ["site"], "properties": {"site": {
            "type": "object", "required": ["floor", "unit"],
            "properties": {"floor": {"type": "integer"}, "unit": {"type": "string"}},
        }},
    }}}}
    data = json.dumps({"openapi": "3.0.3", "info": {"title": "Jobs", "version": "1"},
                       "servers": [{"url": "https://remote.test"}], "paths": paths}).encode()
    _, parsed = extract_openapi_document(data, source_id="api", filename="api.json")
    spec = build_service_spec_bundle(
        parsed_results=[parsed], doc_bundle_hash=sha256(data).hexdigest()
    )
    matrix = _match(spec, cap, rules_version="gap-rules-1.13")
    facts = build_plan_facts(spec, matrix, cap, set(files))
    rows = {r.service_spec_fact.fact_key: r for r in matrix.items}
    assert rows["POST /jobs X-Branch"].status == "already_implemented"
    assert rows["GET /jobs/{id} X-Branch"].status == "missing"
    assert rows["POST /jobs Idempotency-Key"].status == "missing"
    assert "site.unit" in rows["POST /jobs request"].explanation
    for suffix, code, method in (("", "201", "book"), ("/{id}/stop", "204", "cancel")):
        row = rows["POST /jobs" + suffix + " responses"]
        assert row.status == "partially_implemented" and code in row.explanation
        assert "409" in row.explanation
        [anchor] = facts.scope_by_requirement[row.requirement_id]
        assert anchor.symbol == "App\\Writer::" + method

    # Compare the same pinned operation with the new classification policy.
    revised = _match(spec, cap, rules_version="gap-rules-1.14")
    current = {r.service_spec_fact.fact_key: r for r in revised.items}
    assert current.keys() == rows.keys()
    assert current["POST /jobs"].status == "already_implemented"
    assert current["POST /jobs Idempotency-Key"].status == "missing"
    assert current["GET /jobs/{id} X-Branch"].status == "missing"
    assert current["POST /jobs X-Branch"].status == "already_implemented"
    assert current["POST /jobs/{id}/stop responses"].status == "requires_investigation"
    assert "204" in current["POST /jobs/{id}/stop responses"].recommended_next_action
    assert "204" not in current["POST /jobs responses"].recommended_next_action
    assert sum(r.status == "requires_investigation" for r in revised.items) == (
        revised.summary.requires_investigation
    )
    from app.services.planning.reports import ReportContext, _findings

    summary = _findings(ReportContext("Desk", "retest", "Jobs", "src"), revised)
    assert "Jobs" in summary and "Idempotency-Key" in summary and "retest" not in summary
    assert "3 operations" in summary

    from types import SimpleNamespace

    from app.services.planning.developer_guide import with_developer_guidance
    from app.services.planning.plan_compiler import compile_reviewed_plan
    from app.services.planning.reports import plan_markdown
    from tests.unit.test_mixed_source_plan_accuracy import _draft

    final = build_plan_facts(spec, revised, cap, set(files))
    final = with_developer_guidance(final, cap, spec, files, ())
    draft = compile_reviewed_plan(_draft(), final)
    plan = sparse(IntegrationPlanResponse,
        plan_json=draft, version=1, is_stale=False, is_current=True,
        status="ready_for_review", primary_framework="laravel", snapshot_hash=cap.snapshot_hash,
        service_spec_version=1, capability_map_version=1, gap_matrix_version=1,
        steps=[SimpleNamespace(**s.model_dump(), **{
            k + "_json": getattr(s, k) for k in (
                "affected_files", "acceptance_criteria", "depends_on", "target_requirement_ids"
            )
        }) for s in draft.api_integration_steps],
    )
    md = plan_markdown(ReportContext("Desk", "retest", "Jobs", "src"), plan, revised).decode()
    for title in (
        "External API integration", "Existing implementation", "Architecture and call flow",
        "Request and response examples", "Authentication and security", "Testing strategy",
        "Requirement traceability",
    ):
        section = md.split("\n## " + title + "\n", 1)[1].split("\n## ", 1)[0]
        for op in ("POST /jobs", "GET /jobs/{id}", "POST /jobs/{id}/stop"):
            assert op in section, (title, op)

    from io import BytesIO

    from docx import Document

    from app.core.errors import ValidationDomainError
    from app.services.planning.report_quality import check_draft, check_export
    from app.services.planning.reports import plan_report, verify_publication

    context = ReportContext("Desk", "retest", "Jobs", "src")
    verify_publication(draft, revised, context)
    plan.generated_at = revised.generated_at
    word = Document(BytesIO(plan_report(context, plan, revised)))
    body = "\n".join(p.text for p in word.paragraphs)
    for phrase in ["transport only", "no JSON decoding", "POST /jobs/{id}/stop"]:
        assert phrase in body and phrase in md
    assert len(word.tables[0].rows) == len(revised.items) + 1
    plan.status = "approved"
    with pytest.raises(ValidationDomainError, match="ledger"):
        check_export(revised, plan)
    plan.status = "ready_for_review"
    broken = draft.model_copy(deep=True)
    required(broken.plan_review).dispositions.pop()
    with pytest.raises(ValidationDomainError, match="disposition"):
        check_draft(revised, broken)
    mixed = draft.model_copy(deep=True)
    target = next(g for step in required(mixed.plan_review).steps for g in step.guidance.values()
                  if g.operation == "POST /jobs")
    target.instructions.append("Expect HTTP 204.")
    with pytest.raises(ValidationDomainError, match="204"):
        check_draft(revised, mixed)
