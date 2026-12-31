"""End-to-end transaction proofs, without executing the analyzed PHP."""
from __future__ import annotations

from itertools import chain
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.schemas.capability_map import AstMethodCall, AstStaticCall, CapabilityMap, PhpParsedFileAst
from app.services.analysis import inspect_composer_manifest
from app.services.analysis.adapters.generic_php import GenericPhpAdapter
from evaluation.enterprise.measure import mounted
from tests.fixtures_typed import required


@pytest.fixture(scope="module")
def example(tmp_path_factory: pytest.TempPathFactory) -> tuple[PhpParsedFileAst, CapabilityMap]:
    root = tmp_path_factory.mktemp("transaction")
    source = r"""<?php
namespace Sample;
use Illuminate\Support\Facades\DB as Database;
use Illuminate\Support\Facades\Http;
use Illuminate\Support\Facades\Route;
use Other\DB;
final class Desk {
    public function __construct(private Gateway $api) {}
    public function send($a,$b) {
        $item=$a;
        $item=$this->make($b);
        return Database::transaction(function() use ($item,&$b) {
            return Database::connection()->transaction(
                fn()=> $this->api->push($item->id,$b['kind']));
        });
    }
    public function sync($x) {
        return $this->wrap(fn()=> $this->api->read($x));
    }
    private function wrap(callable $cb) {
        return Database::transaction(function() use ($cb) {
            $reply=$cb();
            return $reply;
        });
    }
    public function two(){
        return \Illuminate\Support\Facades\DB::transaction(static function(){
            Http::get('https://print.test/a');
            return Http::delete('https://print.test/b');
        });
    }
    public function fail(){
        try { Database::transaction(function(){ throw new \RuntimeException(); }); }
        catch (\Throwable $e) { return false; }
    }
    public function foreign(){return DB::transaction(fn()=> $this->api->bad());}
    public function deferred(){
        Database::transaction(fn()=> $this->api->bad());
        yield 1;
    }
    public function incomplete(){return $this->requiresTwo(fn()=> $this->api->bad());}
    private function requiresTwo(callable $cb, $required){
        return Database::transaction(function() use ($cb){ return $cb(); });
    }
    public function unknown(){return enqueue(fn()=> $this->api->bad());}
    public function dynamic($cb){return Database::transaction($cb);}
    public function invalid(){return Database::transaction(static fn()=> $this->api->bad());}
    public function ignored(){return $this->skip(fn()=> $this->api->bad());}
    private function skip(callable $cb){
        return Database::transaction(function() use ($cb){ $cb=other(); return $cb(); });
    }
    public function later(){return Database::afterCommit(fn()=> $this->api->bad());}
    public function conditional($x){if($x){Database::transaction(fn()=> $this->api->bad());}}
    public function direct(){return Http::get('https://print.test/direct');}
}
final class Gateway {
    public function push($id,$kind){return Http::post('https://print.test/run',['id'=>$id,'kind'=>$kind]);}
    public function read($id){return Http::get('https://print.test/read');}
    public function bad(){return Http::get('https://print.test/bad');}
}
final class Guard {
    public function safe(string $id,string $proof) {
        if(trim($id)==='' || trim($proof)===''){throw new \Exception();}
        return Http::post('https://print.test/r/'.rawurlencode($id), ['proof'=>$proof]);
    }
    public function unsafe(string $id,string $proof) {
        if(trim($id)==='' && trim($proof)===''){throw new \Exception();}
        return Http::post('https://print.test/r/'.rawurlencode($id), ['proof'=>$proof]);
    }
    public function mismatch(string $id,string $other) {
        if(trim($id)===''){throw new \Exception();}
        return Http::get('https://print.test/v/'.rawurlencode($other));
    }
}
"""
    for method in (
        "send",
        "sync",
        "two",
        "fail",
        "foreign",
        "deferred",
        "incomplete",
        "unknown",
        "dynamic",
        "invalid",
        "ignored",
        "later",
        "conditional",
        "direct",
    ):
        source += f"Route::post('/{method}', [Desk::class,'{method}']);\n"
    (root / "Desk.php").write_text(source)
    with mounted(root, Settings(_env_file=None)) as runner:
        ast = runner.run_scan(
            snapshot_dir=root,
            allowed_relative_paths={"Desk.php"},
            target_php_version="8.3",
            job_id=uuid4(),
            attempt=1,
        )
    repo = str(uuid4())
    cap = GenericPhpAdapter().build_capability_map(
        ast_result=ast,
        composer=inspect_composer_manifest(root, repo_source_id=repo, evidence_prefix="."),
        config_result=None,
        repo_source_id=repo,
        snapshot_hash="a" * 64,
        total_files_in_archive=1,
        excluded_files_count=0,
    )
    return ast.files[0], cap


def test_nested_capture_origin_and_reference(
    example: tuple[PhpParsedFileAst, CapabilityMap],
) -> None:
    file, _ = example
    parent, child = [tx for tx in file.transactions if "Desk::send" in tx.source]
    assert parent.kind == "closure" and child.kind == "arrow" and child.connection
    assert child.source == parent.target and child.this_bound and child.returned
    assert [(c.name, c.mode) for c in parent.captures] == [("item", "value"), ("b", "reference")]
    assert child.captures[0].inputs == ["b"] and child.captures[0].origin == "assignment"
    assert [arg.expression for arg in child.arguments] == ["$item->id", "$b['kind']"]


def test_relay_is_site_specific_and_no_unknown_dispatch(
    example: tuple[PhpParsedFileAst, CapabilityMap],
) -> None:
    file, cap = example
    (relay,) = [tx for tx in file.transactions if tx.helper]
    assert relay.parameter == "cb" and required(relay.helper).endswith("::wrap")
    assert relay.definition[0] < relay.transaction[0] < relay.invocation[0]
    assert file.throw_statements and file.catch_blocks
    assert {tx.source.split("::")[-1].split("@")[0] for tx in file.transactions} == {
        "send",
        "sync",
        "wrap",
        "requiresTwo",
        "skip",  # The transaction exists. Its reassigned parameter is not a relay.
        "two",
        "fail",
    }
    edges = [r for r in cap.relationships if r.relation == "transaction_callback"]
    assert len(edges) == len({r.target_symbol for r in edges}) == 5
    assert all(r.confidence == "inferred" and r.callback for r in edges)
    clients = {c.target_url_or_expr: c for c in cap.external_http_clients}
    for url in ("run", "read", "direct", "a", "b"):
        client = clients["https://print.test/" + url]
        assert not client.callable_reachability
        if url != "direct":
            assert any(e.confidence == "inferred" for e in client.invocation_evidence)
    assert clients["https://print.test/bad"].callable_reachability


def test_guard_binding(example: tuple[PhpParsedFileAst, CapabilityMap]) -> None:
    file, _ = example
    calls = {
        c.symbol_name.split("::")[-1]: required(c.outbound.flow)
        for c in chain[AstMethodCall | AstStaticCall](file.method_calls, file.static_calls)
        if c.outbound and c.symbol_name and "Guard::" in c.symbol_name
    }
    assert calls["safe"].segment_guard and calls["safe"].payload_guards
    assert not calls["unsafe"].segment_guard and not calls["unsafe"].payload_guards
    assert calls["mismatch"].encoded_segment and not calls["mismatch"].segment_guard
