"""Shared, offline regression cases for the reliability audit."""
from __future__ import annotations

import hashlib
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zipfile import ZipFile

import pytest

from app.core.config import Settings
from app.schemas.capability_map import (
    CapabilityMap,
    CodeEvidenceRef,
    PhpAstScannerResult,
    RequestObservation,
)
from app.schemas.documentation import EndpointSpec, ServiceSpec
from app.schemas.planning import GapItem, GapMatrix
from app.services.ai.base import AIProvenanceError
from app.services.execution_git import ExecutionGit
from app.services.planning.developer_guide import read_planning_sources
from app.services.planning.plan_review import PlanFacts
from tests.fixtures_typed import sparse


def _archive(
    tmp_path: Path, names: list[str], path: str, digest: str | None = None
) -> dict[str, str]:
    raw = BytesIO()
    body = b"<?php class Transport {}"
    with ZipFile(raw, "w") as archive:
        for name in names:
            archive.writestr(name, body)
    (tmp_path / "source.zip").write_bytes(raw.getvalue())
    cap = sparse(CapabilityMap,
        external_http_clients=[],
        coverage=SimpleNamespace(unresolved_dynamic_constructs=[]),
        repository_index=None,
        http_fake_tests=[],
        snapshot_hash=hashlib.sha256(raw.getvalue()).hexdigest(),
    )
    settings = Settings(_env_file=None, app_env="test", storage_root=tmp_path)
    return read_planning_sources(
        settings, "source.zip", cap, {path: digest or hashlib.sha256(body).hexdigest()}, only={path}
    )


@pytest.mark.parametrize("keep", [True, False])
def test_physical_archive_member(tmp_path: Path, keep: bool) -> None:
    path = "app/Transport.php"
    member = "market-" + ("a" * 40) + "/" + path
    wanted = member if keep else path
    assert _archive(tmp_path, [member], wanted) == {wanted: "<?php class Transport {}"}


@pytest.mark.parametrize(
    "names", [["../app/Transport.php"], ["app/Transport.php", "app/transport.php"]]
)
def test_invalid_paths_supply_no_context(tmp_path: Path, names: list[str]) -> None:
    assert not _archive(tmp_path, names, "app/Transport.php")


def test_zip_never_guesses_or_ignores_hash(tmp_path: Path) -> None:
    with pytest.raises(AIProvenanceError):
        _archive(tmp_path, ["nested/app/Transport.php"], "app/Transport.php")
    with pytest.raises(AIProvenanceError):
        _archive(tmp_path, ["app/Transport.php"], "app/Transport.php", "0" * 64)


def test_parser_setup_uses_default() -> None:
    readme = Path(__file__).resolve().parents[3] / "README.md"
    image = Settings.model_fields["php_ast_image"].default
    assert f"docker build -t {image} docker/php-ast-parser" in readme.read_text(encoding="utf8")


def _sites(body: str, path: str="app/Bus.php") -> list[RequestObservation]:
    from app.services.analysis.site_evidence import collect_sites

    data = ("<?php\nuse Illuminate\\Support\\Facades\\Http;\n" + body).encode()
    return collect_sites({path: data}, {path: hashlib.sha256(data).hexdigest()}, "fixture")


def test_receiver_origin_and_verb_are_separate() -> None:
    from app.services.planning.observation_review import aligns

    call = _sites(
        'function submit($id){Http::retry(2,10)->post("https://orders.example.org/orders/{$id}",["qty"=>2]);}'
    )[0]
    assert call.body_keys == ["qty"]
    ep = sparse(EndpointSpec,
        method="POST", path="/orders/{number}", server_urls=["https://orders.example.org"]
    )
    assert aligns(call, ep, sparse(ServiceSpec))
    ep.method = "GET"
    assert not aligns(call, ep, sparse(ServiceSpec))
    ep.method = "POST"
    ep.server_urls = ["https://other.example.org"]
    assert not aligns(call, ep, sparse(ServiceSpec))


def test_client_factory_and_formatted_url() -> None:
    found = _sites("""class Inventory {
      function transport(){return Http::withHeaders($this->headers)->timeout(20);}
      function load($sku){$url=sprintf('https://supply.example.org/items/%s?details=1',urlencode($sku));
        return $this->transport()->get($url);}
    }""")
    assert len(found) == 1 and found[0].path_shape == "/items/{}"
    assert [(r.line_start, r.line_end) for r in found[0].evidence] == [(6, 6), (4, 4), (5, 5)]
    assert found[0].query_keys == ["details"]


def test_conditional_auth_and_url_resolver_are_local_review_leads() -> None:
    hit = _sites("""class Journal {
      function transport($key){$headers=[]; if($key){$headers['Authorization']=$key;}
        return Http::withHeaders($headers);}
      function load($key){
        $url=sprintf('https://news.example.org/items/%s',urlencode($this->currentIssue()));
        return $this->transport($key)->get($url);}
    }""")[0]
    hints = " ".join(hit.review_context)
    assert "conditionally sets Authorization" in hints and "currentIssue()" in hints
    assert "$key" not in hints


def test_separate_headers_and_unrelated_writes_are_not_attributed() -> None:
    hit = _sites("""class Journal {
      function transport($key){$headers=[]; if($key){$unrelated['Authorization']=$key;}
        return Http::withHeaders($headers);}
      function load($key){$this->transport($key)->get('https://news.example.org/items'); return;}
    }""")[0]
    assert not hit.review_context


def test_conditional_queue_write_is_a_check_not_a_persistence_claim() -> None:
    hit = _sites("""function sendOrder($active, $model) {
       if ($active) {
          Http::post('https://orders.example.org/orders');
          $model->update(['submitted'=>true]);
       }
    }""")[0]
    assert "enclosing condition" in hit.review_context[0]
    assert "following update" in hit.review_context[1]
    assert [r.line_start for r in hit.evidence] == [5, 4, 6]


def test_forwarder_is_only_a_review_site() -> None:
    found = _sites("""function dispatchOrder($path,$verb='get',$data=null){
        $http=Http::baseUrl(config('endpoint')); return $http->$verb($path,$data);
    }
    function place($n){dispatchOrder("orders/{$n}",'post',['price'=>5]);}
    function load($n){dispatchOrder("orders/{$n}");}
    """)
    assert [x.method for x in found] == ["POST", "GET"]
    assert found[0].origin is None and found[0].body_keys == ["price"]


@pytest.mark.parametrize(
    "alter", ["curl_setopt($a,CURLOPT_POST,1);", "$a=curl_init('https://x.io');", "curl_reset($a);"]
)
def test_handle_must_not_change(alter: str) -> None:
    code = (
        "function submit(){ $a=curl_init('https://items.example.org/status');"
        + alter
        + "curl_exec($a);}"
    )
    assert not _sites(code)


def test_curl_without_overrides() -> None:
    obs = _sites("""function readFeed($q){
      $url='https://items.example.org/search?q='.$q;
      $h=curl_init($url);
      $out=curl_exec($h);
    }""")
    assert len(obs) == 1 and obs[0].query_keys == ["q"]


def test_simulated_or_unrelated_calls_do_not_count() -> None:
    body = 'function f(){Http::get("https://orders.example.org/orders");}'
    assert not _sites(body, "module/tests/Feature/Case.php")
    assert not _sites(body.replace("Http::get", "Http::fake(); Http::get"))
    assert not _sites(body.replace("Http::get", "$collection->get"))
    assert not _sites("// " + body)


def test_verification_index_uses_hash_of_real_bytes() -> None:
    from app.schemas.capability_map import PhpAstScannerResult
    from app.services.execution_verification import _scan

    data = b"<?php function show(){return 1;}"
    git = sparse(ExecutionGit, tree=lambda _: {"Foo.php": "a" * 40}, blob=lambda _: data)
    ast = PhpAstScannerResult(
        ast_schema_version="1.0",
        php_runtime_version="8.4",
        nikic_version="5.10.0",
        target_php_version="8.4",
        scanned_files_count=1,
        total_records_count=0,
        files=[{"relative_path": "Foo.php", "line_count": 1}],
    )
    cap, _ = _scan(
        git,
        "b" * 40,
        Settings(_env_file=None, app_env="test"),
        SimpleNamespace(run_scan=lambda **kw: ast),
    )
    assert cap.repository_index is not None
    assert cap.repository_index.files[0].sha256 == hashlib.sha256(data).hexdigest()
    assert ast._snapshot == {"Foo.php": data}


@pytest.mark.parametrize(
    "text",
    [
        "A pro account needs this credential to access history.",
        "This option is necessary for group reservations.",
        "Group reservations require this value.",
        "Not necessary unless you choose a partner account.",
    ],
)
def test_description_never_silently_omits_a_condition(text: str) -> None:
    from app.services.planning.request_evidence import condition

    assert condition(text)
    assert not condition("Optional group size.")


@pytest.mark.parametrize(
    "values,schema,accepted",
    [
        (["long"], {"type": "string", "maxLength": 3}, False),
        (["ok"], {"type": "string", "minLength": 2, "maxLength": 2}, True),
        (["A"], {"type": "array", "items": {"type": "string"}, "minItems": 2}, False),
        (["a", "b"], {"type": "array", "items": {"type": "string"}, "maxItems": 2}, True),
        (["a", "a"], {"type": "array", "items": {"type": "string"}, "uniqueItems": True}, False),
        (["large"], {"type": "array", "items": {"type": "string", "maxLength": 2}}, False),
    ],
)
def test_constraints_in_binding(values: list[str], schema: dict[str, Any], accepted: bool) -> None:
    from app.schemas.capability_map import RequestSlot
    from app.schemas.documentation import ParameterSpec
    from app.services.planning.request_evidence import mapped

    transform = "comma-joined list" if schema["type"] == "array" else "string cast"
    slot = RequestSlot.model_construct(
        name="mode",
        location="query",
        config_key="s.mode",
        values=values,
        transform=transform,
        evidence=[sparse(CodeEvidenceRef)],
    )
    param = ParameterSpec(name="mode", location="query", form_csv=True, schema_def=schema)
    assert mapped(slot, param) is accepted


def test_optional_does_not_imply_regression_or_resolution() -> None:
    from app.services.execution_verification import _status

    opt = sparse(GapItem, status="optional_unselected")
    required = sparse(GapItem, status="missing")
    assert _status(opt, opt) == "unchanged"
    assert _status(opt, required) == "indeterminate"
    assert _status(required, opt) == "indeterminate"


def test_no_scope_from_observation_or_incomplete_work() -> None:
    from app.services.planning.plan_review import needs_investigation

    for rule in ("RULE-REQUEST-OBSERVATION", "RULE-PROVIDER-INCOMPLETE"):
        item = SimpleNamespace(matching_rule_id=rule, status="requires_investigation")
        facts = sparse(PlanFacts, actionable={"item": item}, correctable_method_conflicts={"item"})
        assert needs_investigation("item", facts)


def test_partial_scan_is_never_a_bound_snapshot(tmp_path: Path) -> None:
    import uuid

    from app.schemas.capability_map import PhpAstScannerResult
    from app.services.analysis.batches import scan_repository

    ast = PhpAstScannerResult(
        ast_schema_version="1.0",
        php_runtime_version="8.4",
        nikic_version="5.10.0",
        target_php_version="8.4",
        scanned_files_count=1,
        total_records_count=0,
        truncated=True,
        files=[{"relative_path": "Foo.php", "line_count": 1}],
    )
    data = b"<?php function show(){return 1;}"
    (tmp_path / "Foo.php").write_bytes(data)

    def run(digest: str) -> PhpAstScannerResult:
        return scan_repository(
            SimpleNamespace(run_scan=lambda **kw: ast),
            Settings(_env_file=None, app_env="test"),
            case_id=uuid.uuid4(),
            root=tmp_path,
            manifest={"Foo.php": digest},
            target="8.4",
            job_id=uuid.uuid4(),
            attempt=1,
            check=lambda: None,
            progress=lambda *_: None,
        )

    result = run(hashlib.sha256(data).hexdigest())
    assert not result._snapshot and result._review_snapshot == {"Foo.php": data}
    assert "function show" not in result.model_dump_json()
    assert not run("0" * 64)._review_snapshot


def test_forwarder_uses_named_method_or_no_evidence() -> None:
    body = """function routeTask($path,$method='post'){
        $sender=Http::baseUrl(config('origin')); return $sender->$method($path);
    }
    function check(){routeTask("tasks/42",method:'get');}
    """
    assert _sites(body)[0].method == "GET"
    assert not _sites(body.replace("method:'get'", "method:$unresolved"))


def test_missing_provider_work_keeps_local_evidence_but_blocks_edits() -> None:
    from app.services.planning.observation_review import localize

    obs = _sites('function readStock($sku){Http::get("https://stock.example.org/items/{$sku}");}')
    ep = sparse(EndpointSpec,
        method="GET", path="/items/{sku}", server_urls=["https://stock.example.org"]
    )

    def item(key: str) -> GapItem:
        return sparse(GapItem,
            service_spec_fact=SimpleNamespace(fact_key=key),
            category="endpoint",
            status="missing",
            matching_rule_id="RULE-MISSING",
            uncertainty_notes=[],
            matched_capabilities=[],
            outbound_operations=[],
        )

    observed = item("GET /items/{sku}")
    unknown = item("GET /other")
    bound = item("GET /known")
    bound.matching_rule_id = "RULE-REQUEST-TRACE"
    bound.status = "already_implemented"
    localize(
        sparse(ServiceSpec, endpoints=[ep]),
        sparse(CapabilityMap, repository_index=SimpleNamespace(observations=obs)),
        [observed, unknown, bound],
        ["Unrelated incomplete job"],
    )
    assert observed.status == "requires_investigation"
    assert observed.code_evidence[0].file_path == "app/Bus.php"
    assert unknown.status == "undetermined"
    assert bound.status == "already_implemented"
    assert not any("Unrelated" in x for x in observed.uncertainty_notes)


def test_never_save_request_values_or_token_paths() -> None:
    code = 'function f(){Http::get("https://svc.example.org/orders?q=private");}'
    assert "private" not in _sites(code)[0].model_dump_json()
    assert not _sites(code.replace("orders", "ghp_" + "a" * 33))


def test_repeated_provider_diagnostic_appears_once() -> None:
    from app.services.planning.reports import _limits

    limits = [
        "Mail: 2 calls inspected, 2/4096 units. Incomplete flow at Mail.php:40. "
        "Verify affected operations manually.",
        "Mail.php:40 · dynamic target · flow_budget_exhausted",
    ]
    matrix = sparse(
        GapMatrix, rules_version="gap-rules-1.22", coverage_limitations=limits, items=[]
    )
    assert str(_limits(matrix)).count("Mail.php:40") == 1


def test_duplicate_helpers_and_hash_mismatch_can_never_ground_a_request() -> None:
    from app.services.analysis.site_evidence import collect_sites

    caller = b'<?php function submit(){sendRequest("work/items");}'
    helper = (
        b"<?php use Illuminate\\Support\\Facades\\Http; "
        b"function sendRequest($url,$verb='post'){$c=Http::baseUrl($base);return $c->$verb($url);}"
    )
    data = {"Job.php": caller, "Delivery.php": helper, "Conflicting.php": helper}
    hashes = {k: hashlib.sha256(v).hexdigest() for k, v in data.items()}
    assert not collect_sites(data, hashes, "repo")
    del data["Conflicting.php"]
    assert collect_sites(data, hashes, "repo")
    hashes["Job.php"] = "0" * 64
    assert not collect_sites(data, hashes, "repo")
