"""Check the projection from operation evidence to review guidance."""
from __future__ import annotations

from app.schemas.capability_map import CapabilityMap, DynamicConstructRecord, IndexedSymbol
from app.services.planning.developer_guide import with_developer_guidance
from app.services.planning.plan_compiler import compile_reviewed_plan
from app.services.planning.plan_review import build_plan_facts
from tests.fixtures_typed import required, sparse
from tests.unit.test_developer_guide import CLIENT, TEST
from tests.unit.test_enterprise_planning import indexed
from tests.unit.test_gap_matcher_audit_regressions import _match
from tests.unit.test_mixed_source_plan_accuracy import _draft


def test_config_reuse_requires_one_matching_key() -> None:
    from app.services.planning.developer_guide import _configured_header

    line = "->withHeaders(['X-Zone'=>config('services.client.zone')])"
    assert _configured_header(line, "X-Zone") == "services.client.zone"
    assert _configured_header(line, "X-Branch") is None
    assert _configured_header(line + "\n" + line.replace("client", "other"), "X-Zone") is None
    assert _configured_header(line.replace(".zone", ".token"), "X-Zone") is None


def test_reference_guidance_requires_a_matching_typed_caller_and_creation_site() -> None:
    from types import SimpleNamespace as Record

    from app.services.planning.developer_guide import _stored_inputs

    symbol = "Provider::book"
    line = "$r=$this->api->book($job->reference,$job->slot);"
    ref = Record(symbol_name="Desk::send", file_path="Desk.php", line_start=1, excerpt=line)
    cap = sparse(
        CapabilityMap,
        external_http_clients=[Record(caller_symbol=symbol, invocation_evidence=[ref])],
    )
    owner = sparse(IndexedSymbol, name=ref.symbol_name, kind="method", start=1, end=1,
                   path="Desk.php", types=["App\\Job"],
               parameters=["job"])
    create = sparse(
        IndexedSymbol, kind="method", name="Input::store", path="Input.php", start=3, end=4
    )
    declarations = {symbol: [owner], ref.symbol_name: [owner], create.name: [create]}
    src = {"Desk.php": line, "Input.php": r"""use App\Job;
use Illuminate\Support\Str;
$data=$request->validate(['slot'=>'required|in:am,pm']);
Job::create($data+['reference'=>(string) Str::uuid()]);"""}
    args = (cap, src, symbol, ["$reference", "$slot"], declarations)
    trace, stable = _stored_inputs(*args)
    assert stable and "$slot from $job->slot" in trace[0] and "required|in:am,pm" in trace[1]
    src["Desk.php"] = line.replace("->reference", "->other")
    assert not _stored_inputs(*args)[1]
    src["Desk.php"] = line
    src["Input.php"] = src["Input.php"].replace("Str::uuid()", "$request->reference")
    assert not _stored_inputs(*args)[1]


def test_nested_mapping_and_located_warnings_reach_review() -> None:
    spec, cap, sources, rid = indexed()
    schema = required(spec.endpoints[0].request_body).schemas_by_content_type["application/json"]
    schema["required"].append("site")
    schema["properties"]["site"] = {
        "type": "object", "required": ["building", "unit"],
        "properties": {"building": {"type": "string"}, "unit": {"type": "string"}},
    }
    client = cap.external_http_clients[0]
    client.payload_fields.append("site")
    flow = client.outbound_flow
    assert flow is not None
    for name in ("site", "site.building"):
        flow.payload_sources[name] = flow.payload_sources["reference"]
    client.evidence[0].line_start = 3
    client.evidence[0].line_end = 6
    sources[CLIENT] = sources[CLIENT].replace(
        "]);", "'site' => ['building' => $building],\n]);"
    )
    required(cap.repository_index).symbols[0].parameters.extend(["building", "unit"])
    cap.coverage.unresolved_dynamic_constructs.append(DynamicConstructRecord(
        file_path="public/index.php", line=10, kind="dynamic_include", reason="Unknown loader"
    ))
    matrix = _match(spec, cap, rules_version="gap-rules-1.14")
    facts = build_plan_facts(spec, matrix, cap, set(sources))
    facts = with_developer_guidance(facts, cap, spec, sources, ())
    guide = facts.guidance[rid]
    assert "'site' => ['building' => $building, 'unit' => $unit]," in guide.examples
    assert "'priority' => $priority," in guide.examples
    assert any("public/index.php:10" in n for n in facts.analysis_notes)
    draft = compile_reviewed_plan(_draft(), facts)
    review = draft.plan_review
    assert review is not None
    assert len(review.dispositions) == len(facts.actionable)
    assert sum(d.kind == "investigation" for d in review.dispositions) == (
        matrix.summary.requires_investigation
    )


def test_test_method_must_be_indexed_before_being_named() -> None:
    spec, cap, sources, rid = indexed()
    cap.http_fake_tests = []
    sources[TEST] = """<?php
    public function test_match() {
        Http::fake();
        Http::assertSent(fn($r)=>$r->method()==='POST' &&
            $r->url()==='https://api.demopay.test/v1/reservations' && $r['ref']==='A');
    }"""
    matrix = _match(spec, cap, rules_version="gap-rules-1.14")
    facts = build_plan_facts(spec, matrix, cap, set(sources))

    def checks() -> str:
        result = with_developer_guidance(facts, cap, spec, sources, ())
        return " ".join(result.guidance[rid].testing)

    assert "test_match" not in checks()
    required(cap.repository_index).symbols.append(IndexedSymbol(
        name="FlowTest::test_match", kind="method", start=2, end=6, path=TEST,
    ))
    assert "test_match" in checks() and "ref" in checks()
