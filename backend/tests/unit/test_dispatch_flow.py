"""Adversarial and positive controls for static dispatch without edit authority."""
from __future__ import annotations

from hashlib import sha256
from types import SimpleNamespace
from typing import Any

import pytest

from app.schemas.capability_map import (
    CapabilityMap,
    IndexedSymbol,
    RepositoryIndex,
    SourceEdge,
)
from app.schemas.documentation import EvidenceRef, ServiceSpec
from app.schemas.planning import GapItem
from app.services.analysis.dispatch_flow import enrich_dispatch
from app.services.analysis.site_evidence import collect_sites
from app.services.planning.observation_review import localize
from tests.fixtures_typed import sparse


def inspect_case(
    source: str | None = None,
    *,
    caller: bool = True,
    complete: bool = True,
    duplicate: bool = False,
    corrupt: bool = False,
) -> RepositoryIndex:
    source = (
        source
        or """$result = Http::get("https://example.org/books/{$id}");
        return $result->failed() ? null : $result->json();"""
    )
    data = (
        r"""<?php
use Illuminate\Support\Facades\Http;
class Shelf {
public function listBooks($id) { return $this->fetch($id); }
protected function fetch($id) {
"""
        + source
        + "\n}\n}"
    ).encode()
    path = "app/Shelf.php"
    digest = sha256(data).hexdigest()
    sites = collect_sites({path: data}, {path: digest}, "repo")
    fn = IndexedSymbol(path=path, name="Shelf::fetch", kind="method", start=5, end=20)
    edge = SourceEdge(
        source="Shelf::listBooks",
        target=fn.name,
        path=path,
        line=4,
        kind="typed_call",
        confidence="inferred",
    )
    index = sparse(RepositoryIndex,
        observations=sites,
        symbols=[fn] * (2 if duplicate else 1),
        files=[
            SimpleNamespace(
                path=path, role="php", state="parsed", sha256="0" * 64 if corrupt else digest
            )
        ],
        edges=[edge] if caller else [],
        snapshot_hash="snap",
    )
    enrich_dispatch(index, {path: data}, "repo", complete)
    return index


def decide(
    index: RepositoryIndex,
    *,
    incomplete: bool=False,
    method: str="GET",
    host: str="https://example.org",
    legacy: bool=False,
    category: str="endpoint",
    ambiguous: bool=False,
) -> GapItem:
    cap = sparse(CapabilityMap,
        repository_index=index,
        repo_source_id="repo",
        snapshot_hash="snap",
        coverage=SimpleNamespace(truncated=False, syntax_error_files=[], version_mismatch_files=[]),
    )
    endpoint = SimpleNamespace(path="/books/{id}", server_urls=[host], method=method)
    item = sparse(GapItem,
        service_spec_fact=SimpleNamespace(
            fact_key=method + " /books/{id}" + ("" if category == "endpoint" else " responses"),
            details_json={},
        ),
        matching_rule_id="RULE-MISSING",
        status="requires_investigation",
        category=category,
        doc_evidence=["doc"],
        matched_capabilities=[],
        outbound_operations=[],
        uncertainty_notes=[],
    )
    eps = [endpoint]
    if ambiguous:
        eps.append(SimpleNamespace(path="/books/{code}", server_urls=[host], method=method))
    localize(
        sparse(ServiceSpec, endpoints=eps),
        cap,
        [item],
        ["unknown"] if incomplete else [],
        resolve_flow=not legacy,
    )
    return item


def test_bound_endpoint_does_not_claim_response_or_write_support() -> None:
    idx = inspect_case()
    endpoint = decide(idx)
    assert endpoint.status == "already_implemented"
    assert endpoint.matching_rule_id == "RULE-STATIC-DISPATCH"
    assert not endpoint.outbound_operations
    assert {r.line_start for r in endpoint.code_evidence} == {4, 6}
    response = decide(idx, category="response_handling")
    assert response.status == "requires_investigation"
    assert "returns null" in response.explanation
    assert "Reads JSON" in response.explanation
    assert "save()" not in response.explanation


@pytest.mark.parametrize(
    "kwargs",
    [
        {"caller": False},
        {"complete": False},
        {"duplicate": True},
        {"corrupt": True},
        {"source": 'return null; Http::get("https://example.org/books/{$id}");'},
        {"source": 'if(false){Http::get("https://example.org/books/{$id}");}'},
        {"source": 'Http::fake(); Http::get("https://example.org/books/{$id}");'},
        {"source": 'Http::custom()->get("https://example.org/books/{$id}");'},
        {"source": 'Http::get("{$host}/books/{$id}");'},
        {"source": """Http::get('https://example.org/books/$id');"""},
        {
            "source": 'Http::get("https://example.org/books/{$id}");\n Http::get("https://example.org/books/{$id}");'
        },
        {"source": '$url="https://example.org/books/{$id}"; change($url); Http::get($url);'},
        {"source": 'return fn() => Http::get("https://example.org/books/{$id}");'},
    ],
)
def test_weak_transport_cannot_certify_a_route(kwargs: dict[str, Any]) -> None:
    assert decide(inspect_case(**kwargs)).status != "already_implemented"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"incomplete": True},
        {"legacy": True},
        {"method": "POST"},
        {"host": "https://other.example.org"},
        {"ambiguous": True},
    ],
)
def test_policy_contract_and_origin_guards(kwargs: dict[str, Any]) -> None:
    assert decide(inspect_case(), **kwargs).status != "already_implemented"


def test_credential_and_response_are_local_to_request() -> None:
    idx = inspect_case("""$data = Http::withToken($privateValue)->get("https://example.org/books/{$id}");
        $data = Http::get("https://other.example.org/books/{$id}");
        return $data->json();""")
    assert "authorization header" in decide(idx).explanation
    assert "Reads JSON" not in decide(idx, category="response_handling").explanation
    assert "privateValue" not in idx.observations[0].model_dump_json()


@pytest.mark.parametrize(
    ("assignment", "linked"),
    [
        ("$model->title=$rows['title'];", True),
        ("$model->title=$input['title'];", False),
        ("$rows=$input; $model->title=$rows['title'];", False),
    ],
)
def test_write_needs_decoded_data_path(assignment: str, linked: bool) -> None:
    idx = inspect_case(
        """$r=Http::get("https://example.org/books/{$id}");
    $rows=$r->json();
    if(!is_array($rows)){ throw new Exception(); }
    """
        + assignment
        + """
    $model->save();"""
    )
    response = decide(idx, category="response_handling")
    assert ("save()" in response.explanation) == linked
    assert "Checks decoded data shape" in response.explanation
    assert response.status == "requires_investigation"


def test_curl_override_and_reassignment_fail_closed() -> None:
    program = """$curl=curl_init("https://example.org/books/{$id}");
    $res=curl_exec($curl);
    $res=json_decode($res);
    """
    assert decide(inspect_case(program)).status == "already_implemented"
    altered = program.replace("$res=curl_exec", "curl_setopt($curl,CURLOPT_POST,1); $res=curl_exec")
    assert decide(inspect_case(altered)).status != "already_implemented"


def test_helper_credential_branch_and_error_are_not_proof_of_origin() -> None:
    data = rb"""<?php
    use Illuminate\Support\Facades\Http;
    function remote($path,$verb='get'){
      $client=$public ? Http::custom($url) : Http::custom($url, serviceToken());
      $response=$client->$verb($path);
      if(!$response->successful()){throw new Exception();}
      return $response->json();
    }
    function view($id){return remote("books/{$id}");}"""
    path = "app/service.php"
    digest = sha256(data).hexdigest()
    sites = collect_sites({path: data}, {path: digest}, "repo")
    index = sparse(RepositoryIndex,
        snapshot_hash="snap",
        observations=sites,
        symbols=[],
        files=[SimpleNamespace(path=path, sha256=digest)],
        edges=[],
    )
    enrich_dispatch(index, {path: data}, "repo", False)
    assert {v.kind for v in sites[0].flow} == {"auth", "response", "error"}
    assert decide(index).status == "requires_investigation"
    assert "omits it" in decide(index).explanation


@pytest.mark.parametrize("type_name, expected", [("Shelf", True), ("AlternateShelf", False)])
def test_readonly_listener_property_requires_exact_type(type_name: str, expected: bool) -> None:
    contents = rb"""<?php
use Illuminate\Support\Facades\Http;
class Shelf {
public function fetch($id) {
 $r=Http::get("https://example.org/books/{$id}");
 return $r->json();
}
}"""
    listener = rb"""<?php
class AddBook {
 public function __construct(private readonly Shelf $books){}
 public function handle($event){
    $event->rows->each(function ($row) {
       $row->update(['book'=>$this->books->fetch($row->isbn)]);
    });
 }
}"""
    sources = {"app/Shelf.php": contents, "app/Listeners/AddBook.php": listener}
    digests = {p: sha256(data).hexdigest() for p, data in sources.items()}
    syms = [
        IndexedSymbol(
            path="app/Listeners/AddBook.php",
            kind="method",
            start=3,
            end=3,
            name="AddBook::__construct",
            types=[type_name],
            parameters=["books"],
        ),
        IndexedSymbol(
            path="app/Listeners/AddBook.php", kind="method", start=4, end=8, name="AddBook::handle"
        ),
        IndexedSymbol(path="app/Shelf.php", kind="method", start=4, end=7, name="Shelf::fetch"),
    ]
    idx = sparse(RepositoryIndex,
        snapshot_hash="snap",
        observations=collect_sites(sources, digests, "repo"),
        symbols=syms,
        files=[
            SimpleNamespace(path=p, sha256=d, state="parsed", role="php")
            for p, d in digests.items()
        ],
        edges=[],
    )
    enrich_dispatch(idx, sources, "repo", True)
    assert (decide(idx).status == "already_implemented") == expected
    assert ("caller write" in decide(idx, category="response_handling").explanation) == expected


def test_nested_authorization_does_not_leak_across_operations() -> None:
    idx = inspect_case("""Http::post("https://example.org/ship",
       [ "result"=>Http::withToken($key)->get("https://example.org/books/{$id}") ]);""")
    assert len(idx.observations) == 2
    assert all(x.kind != "auth" for x in idx.observations[0].flow)
    assert any(x.kind == "auth" for x in idx.observations[1].flow)


def test_recheck_of_stale_source_clears_old_binding() -> None:
    idx = inspect_case()
    assert decide(idx).status == "already_implemented"
    enrich_dispatch(idx, {"app/Shelf.php": b"<?php // changed"}, "repo", True)
    assert not idx.observations[0].flow
    assert decide(idx).status == "requires_investigation"


def test_response_from_other_branch_does_not_leak() -> None:
    idx = inspect_case("""if ($active) {
       $res=Http::get("https://example.org/books/{$id}");
    } else {
       $res=Http::get("https://other.example.org/books/{$id}");
    }
    return $res->json();""")
    assert "Reads JSON" not in decide(idx, category="response_handling").explanation


def test_controller_requires_exact_legacy_route() -> None:
    contents = rb"""<?php
class BooksController {
public function search($id) {
    $ch=curl_init("https://example.org/books/{$id}");
    $out=curl_exec($ch);
}
}"""
    for member, expected in [("search", True), ("detail", False)]:
        paths = {
            "app/Http/Controllers/BooksController.php": contents,
            "app/Http/routes.php": (
                "<?php Route::get('a','BooksController@" + member + "');"
            ).encode(),
        }
        digests = {k: sha256(v).hexdigest() for k, v in paths.items()}
        idx = sparse(RepositoryIndex,
            snapshot_hash="snap",
            observations=collect_sites(paths, digests, "repo"),
            symbols=[
                IndexedSymbol(
                    path=next(iter(paths)),
                    kind="method",
                    start=3,
                    end=6,
                    name=r"App\Http\Controllers\BooksController::search",
                )
            ],
            files=[
                SimpleNamespace(
                    path=k,
                    sha256=d,
                    state="parsed",
                    role="routes" if k.endswith("routes.php") else "controller",
                )
                for k, d in digests.items()
            ],
            edges=[],
        )
        enrich_dispatch(idx, paths, "repo", True)
        assert (decide(idx).status == "already_implemented") == expected


def test_status_branch_does_not_prove_another_error_schema() -> None:
    from app.services.planning.observation_review import _context

    idx = inspect_case("""$r=Http::get("https://example.org/books/{$id}");
    if($r->status()===403){throw new Exception();}
    return $r->json();""")

    def text(code: int) -> str:
        row = sparse(GapItem,
            category="error_handling",
            service_spec_fact=SimpleNamespace(details_json={"status_code": code}),
        )
        return _context(idx.observations[0], row)[0]

    assert "Explicit HTTP 403" in text(403)
    assert "Explicit HTTP 403" not in text(422)


def test_missing_source_and_doc_provenance_block_static_binding() -> None:
    from app.services.planning.observation_review import _bound

    idx = inspect_case()
    cap = sparse(CapabilityMap,
        repository_index=idx,
        repo_source_id="repo",
        snapshot_hash="snap",
        coverage=SimpleNamespace(truncated=False, syntax_error_files=[], version_mismatch_files=[]),
    )
    endpoint = sparse(GapItem, category="endpoint", doc_evidence=[])
    assert not _bound(idx.observations[0], cap, endpoint)
    endpoint.doc_evidence = [sparse(EvidenceRef)]
    cap.snapshot_hash = "another"
    assert not _bound(idx.observations[0], cap, endpoint)
    cap.snapshot_hash = "snap"
    idx.files[0].state = "partial_scan"
    assert not _bound(idx.observations[0], cap, endpoint)
